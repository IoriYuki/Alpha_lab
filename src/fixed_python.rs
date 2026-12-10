//! Execute only in-binary, fixed Qlib programs using bounded stdin/stdout and a timeout.
use crate::attempt_usage;
use anyhow::{bail, ensure, Context, Result};
use serde_json::Value;
use std::{
    env,
    io::{Read, Write},
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::Instant,
};

const OUTPUT_LIMIT: u64 = 256 * 1024;
pub(crate) const MAX_INPUT_BYTES: usize = 65_536;

fn read_pipe(pipe: impl Read, limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    pipe.take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "worker output exceeds limit");
    Ok(bytes)
}

pub(crate) fn run(worker: &'static str, input: &[u8]) -> Result<Value> {
    run_with_timeout(worker, input, "/usr/bin/timeout")
}

// The binary path is fixed by run(); the separate function allows a launch-error
// regression without changing the process-wide PATH of concurrent tests.
fn run_with_timeout(worker: &'static str, input: &[u8], timeout: &str) -> Result<Value> {
    if input.len() > MAX_INPUT_BYTES {
        attempt_usage::not_started(worker, "input_too_large");
        bail!("input too large");
    }
    let path = match env::var_os("PATH") {
        Some(path) => path,
        None => {
            attempt_usage::not_started(worker, "host_path_unavailable");
            bail!("host Python PATH unavailable");
        }
    };
    let started = Instant::now();
    // PATH is a host setting. The JSON input cannot select an engine or executable.
    let launched = Command::new(timeout)
        .args([
            "--kill-after=2s",
            "20s",
            "python3",
            "-I",
            "-B",
            "-c",
            worker,
        ])
        .current_dir("/")
        .env_clear()
        .env("PATH", path)
        .env("OPENBLAS_NUM_THREADS", "1")
        .env("OMP_NUM_THREADS", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn();
    let mut child = match launched {
        Ok(child) => child,
        Err(error) => {
            attempt_usage::launch_failed(worker);
            return Err(error).context("could not start the fixed Qlib worker using GNU timeout");
        }
    };
    let mut stdin = child.stdin.take().context("worker stdin unavailable")?;
    let stdout = child.stdout.take().context("worker stdout unavailable")?;
    let stderr = child.stderr.take().context("worker stderr unavailable")?;
    let (status, sent, output, errors) = thread::scope(|scope| -> Result<_> {
        let output = scope.spawn(|| read_pipe(stdout, OUTPUT_LIMIT));
        let errors = scope.spawn(|| read_pipe(stderr, 4096));
        let sent = stdin.write_all(input);
        drop(stdin);
        let status = if attempt_usage::active() {
            match wait_measured(&mut child) {
                Ok((status, usage)) => {
                    attempt_usage::reaped(worker, started, status, &usage);
                    status
                }
                Err(error) => {
                    attempt_usage::wait_failed(worker);
                    return Err(error).context("could not reap the fixed Qlib worker");
                }
            }
        } else {
            child.wait()?
        };
        Ok((
            status,
            sent,
            output.join().expect("stdout reader"),
            errors.join().expect("stderr reader"),
        ))
    })?;
    let errors = errors?;
    if !status.success() {
        match status.code() {
            Some(124 | 137) => bail!("Qlib worker exceeded its time limit"),
            Some(126 | 127) => bail!("host python3 could not be started"),
            _ => bail!(
                "Qlib worker failed: {}",
                String::from_utf8_lossy(&errors).trim()
            ),
        }
    }
    sent.context("could not send the synthetic panel to the worker")?;
    serde_json::from_slice(&output?).context("invalid Qlib worker receipt")
}

fn wait_measured(child: &mut Child) -> std::io::Result<(ExitStatus, libc::rusage)> {
    use std::os::unix::process::ExitStatusExt;
    loop {
        let mut status = 0;
        let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
        // A positive PID never consumes an unrelated concurrent child's status.
        let reaped = unsafe {
            libc::wait4(
                child.id() as libc::pid_t,
                &mut status,
                0,
                usage.as_mut_ptr(),
            )
        };
        if reaped > 0 {
            return Ok((ExitStatus::from_raw(status), unsafe { usage.assume_init() }));
        }
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() != Some(libc::EINTR) {
            return Err(error);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::policy;

    const DESCENDANT: &str = r#"
import json, os, time
descendant = os.fork()
if descendant == 0:
    started = time.process_time()
    while time.process_time() - started < 0.06:
        os.stat('/dev/null')
    os._exit(0)
_, status, used = os.wait4(descendant, 0)
assert os.waitstatus_to_exitcode(status) == 0
print(json.dumps({'user': round(used.ru_utime * 1000000),
                  'system': round(used.ru_stime * 1000000)}))
"#;

    #[test]
    fn fixed_worker_counts_its_reaped_descendants_without_reaping_other_children() {
        let mut unrelated = Command::new("/bin/sh")
            .args(["-c", "exit 17"])
            .spawn()
            .unwrap();
        let (result, measured) = attempt_usage::measure(|| run(DESCENDANT, b""));
        let result = result.unwrap();
        let child = &measured["subprocesses"][0];
        assert_eq!(child["sequence"], 1);
        assert_eq!(child["state"], "exited");
        assert_eq!(child["exit_code"], 0);
        assert_eq!(child["worker_sha256"], policy::hash(DESCENDANT.as_bytes()));
        assert!(child["wall_ns"].as_u64().unwrap() > 0);
        let mut total = 0;
        for kind in ["user", "system"] {
            let key = format!("{kind}_cpu_us");
            let observed = child[&key].as_u64().unwrap();
            assert!(observed >= result[kind].as_u64().unwrap());
            total += observed + measured["thread"][&key].as_u64().unwrap();
        }
        assert!(result["user"].as_u64().unwrap() + result["system"].as_u64().unwrap() >= 50_000);
        assert_eq!(measured["total_cpu_us"], total);
        assert!(measured["total_cpu_reason"].is_null());
        assert_eq!(unrelated.wait().unwrap().code(), Some(17));
        // The existing, unmeasured path still returns the exact JSON contract.
        assert_eq!(
            run("print('{\"ok\": true}')", b"").unwrap(),
            serde_json::json!({"ok":true})
        );
    }

    #[test]
    fn preflight_launch_and_exited_failures_preserve_distinct_measurements() {
        let (result, rejected) =
            attempt_usage::measure(|| run("print('{}')", &vec![0; MAX_INPUT_BYTES + 1]));
        assert!(result.is_err());
        assert_eq!(rejected["subprocesses"][0]["state"], "not_started");
        assert_eq!(rejected["subprocesses"][0]["reason"], "input_too_large");
        assert!(rejected["subprocesses"][0]["user_cpu_us"].is_null());
        assert!(rejected["total_cpu_us"].is_u64());

        let (result, failed) = attempt_usage::measure(|| {
            run_with_timeout("print('{}')", b"", "/no-such-alpha-fixed-timeout")
        });
        assert!(result.is_err());
        assert_eq!(failed["subprocesses"][0]["state"], "launch_failed");
        assert_eq!(failed["subprocesses"][0]["reason"], "process_launch_failed");
        assert!(failed["subprocesses"][0]["wall_ns"].is_null());
        assert!(failed["total_cpu_us"].is_null());
        assert_eq!(failed["total_cpu_reason"], "subprocess_cpu_unavailable");

        let (result, exited) = attempt_usage::measure(|| run("raise SystemExit(3)", b""));
        assert!(result.is_err());
        assert_eq!(exited["subprocesses"][0]["state"], "exited");
        assert_eq!(exited["subprocesses"][0]["exit_code"], 3);
        assert!(exited["total_cpu_us"].is_u64());

        let (result, malformed) = attempt_usage::measure(|| run("print('not JSON')", b""));
        assert!(result.is_err());
        assert_eq!(malformed["subprocesses"][0]["state"], "exited");
        assert_eq!(malformed["subprocesses"][0]["exit_code"], 0);
        assert!(malformed["total_cpu_us"].is_u64());
    }

    #[test]
    fn wait4_survives_a_non_restarting_signal_in_an_isolated_test_process() {
        if env::var_os("ALPHA_WAIT4_SIGNAL_CHILD").is_some() {
            extern "C" fn ignore(_: libc::c_int) {}
            let mut handler: libc::sigaction = unsafe { std::mem::zeroed() };
            handler.sa_sigaction = ignore as *const () as usize;
            handler.sa_flags = 0;
            assert_eq!(unsafe { libc::sigemptyset(&mut handler.sa_mask) }, 0);
            assert_eq!(
                unsafe { libc::sigaction(libc::SIGUSR1, &handler, std::ptr::null_mut()) },
                0
            );
            let target = unsafe { libc::pthread_self() };
            let mut child = Command::new("/bin/sh")
                .args(["-c", "sleep 0.2; exit 19"])
                .spawn()
                .unwrap();
            let interrupt = thread::spawn(move || {
                thread::sleep(std::time::Duration::from_millis(30));
                assert_eq!(unsafe { libc::pthread_kill(target, libc::SIGUSR1) }, 0);
            });
            assert_eq!(wait_measured(&mut child).unwrap().0.code(), Some(19));
            interrupt.join().unwrap();
            return;
        }
        let output = Command::new(env::current_exe().unwrap())
            .args(["--exact", "fixed_python::tests::wait4_survives_a_non_restarting_signal_in_an_isolated_test_process"])
            .env("ALPHA_WAIT4_SIGNAL_CHILD", "1").output().unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}
