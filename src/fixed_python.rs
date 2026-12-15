//! Execute only in-binary, fixed programs using bounded stdin/stdout and a timeout.
use crate::attempt_usage;
use anyhow::{bail, ensure, Context, Result};
use serde_json::Value;
use std::{
    env,
    io::{Read, Write},
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

const OUTPUT_LIMIT: u64 = 256 * 1024;
pub(crate) const MAX_INPUT_BYTES: usize = 65_536;
pub(crate) const COMPONENT_CPU_SECONDS: u64 = 5;
pub(crate) const COMPONENT_WALL_SECONDS: u64 = 15;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum ComponentLimit {
    Cpu,
    Wall,
}
impl ComponentLimit {
    pub(crate) fn error_code(self) -> &'static str {
        match self {
            Self::Cpu => "component_cpu_limit",
            Self::Wall => "component_wall_limit",
        }
    }
}
impl std::fmt::Display for ComponentLimit {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.error_code())
    }
}
impl std::error::Error for ComponentLimit {}

#[derive(Clone, Copy)]
struct ComponentBudgets {
    cpu: Duration,
    wall: Duration,
    poll: Duration,
}

/// A direct, Linux-supervised path for fixed numeric components.
/// The trusted programs do not spawn descendants or change their signal/limit
/// settings. This is not an arbitrary-code sandbox or a process-tree CPU quota.
pub(crate) fn run_component(worker: &str, input: &[u8]) -> Result<Value> {
    run_component_with_grant(
        worker,
        input,
        COMPONENT_CPU_SECONDS * 1_000_000,
        COMPONENT_WALL_SECONDS * 1_000_000_000,
    )
}

/// An already approved campaign may grant less than the per-arm ceiling.
/// Only the kernel backstops round up; monitoring and final evidence use the
/// exact immutable microsecond/nanosecond grant supplied by the run ledger.
pub(crate) fn run_component_with_grant(
    worker: &str,
    input: &[u8],
    cpu_us: u64,
    wall_ns: u64,
) -> Result<Value> {
    ensure!(
        (1..=COMPONENT_CPU_SECONDS * 1_000_000).contains(&cpu_us)
            && (1..=COMPONENT_WALL_SECONDS * 1_000_000_000).contains(&wall_ns),
        "invalid component worker grant"
    );
    run_component_with_budgets(
        worker,
        input,
        ComponentBudgets {
            cpu: Duration::from_micros(cpu_us),
            wall: Duration::from_nanos(wall_ns),
            poll: Duration::from_millis(2),
        },
    )
}

fn run_component_with_budgets(
    worker: &str,
    input: &[u8],
    budgets: ComponentBudgets,
) -> Result<Value> {
    supervised("python3".as_ref(), worker, input, budgets)
}

/// Only the opt-in depth replay needs a separate, operator-installed environment.
/// Its executable is fixed relative to this binary, never selected by a tool argument.
pub(crate) fn run_market_depth(worker: &str, input: &[u8]) -> Result<Value> {
    let python = env::current_exe()?.with_file_name("market-depth/bin/python");
    ensure!(python.is_file(), "market-depth environment unavailable");
    supervised(
        &python,
        worker,
        input,
        ComponentBudgets {
            cpu: Duration::from_secs(COMPONENT_CPU_SECONDS),
            wall: Duration::from_secs(COMPONENT_WALL_SECONDS),
            poll: Duration::from_millis(2),
        },
    )
}

fn supervised(
    python: &std::path::Path,
    worker: &str,
    input: &[u8],
    budgets: ComponentBudgets,
) -> Result<Value> {
    use std::os::unix::process::CommandExt;
    if input.len() > MAX_INPUT_BYTES {
        attempt_usage::not_started(worker, "input_too_large");
        bail!("input too large");
    }
    let Some(path) = env::var_os("PATH") else {
        attempt_usage::not_started(worker, "host_path_unavailable");
        bail!("host Python PATH unavailable");
    };
    // The Linux kernel guards accept whole seconds. A smaller campaign grant
    // still uses its exact duration in monitoring and archived-usage checks.
    let cpu_seconds = budgets.cpu.as_secs() + u64::from(budgets.cpu.subsec_nanos() != 0);
    let wall_seconds = budgets.wall.as_secs() + u64::from(budgets.wall.subsec_nanos() != 0);
    ensure!(cpu_seconds > 0 && wall_seconds > 0 && wall_seconds <= u32::MAX as u64);
    let parent = unsafe { libc::getpid() };
    let mut command = Command::new(python);
    command
        .args(["-I", "-B", "-c", worker])
        .current_dir("/")
        .env_clear()
        .env("PATH", path)
        .env("OPENBLAS_NUM_THREADS", "1")
        .env("OMP_NUM_THREADS", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    // Only async-signal-safe Linux operations run between fork and exec.
    // alarm survives exec; setting SIG_DFL also handles an inherited ignored
    // SIGALRM. The parent-death check closes the set-PDEATHSIG race.
    unsafe {
        command.pre_exec(move || {
            if libc::setpgid(0, 0) != 0 || libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL) != 0 {
                return Err(std::io::Error::last_os_error());
            }
            if libc::getppid() != parent {
                return Err(std::io::Error::from_raw_os_error(libc::ECHILD));
            }
            let limit = libc::rlimit {
                rlim_cur: cpu_seconds,
                rlim_max: cpu_seconds,
            };
            if libc::setrlimit(libc::RLIMIT_CPU, &limit) != 0 {
                return Err(std::io::Error::last_os_error());
            }
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = libc::SIG_DFL;
            if libc::sigemptyset(&mut action.sa_mask) != 0
                || libc::sigaction(libc::SIGALRM, &action, std::ptr::null_mut()) != 0
            {
                return Err(std::io::Error::last_os_error());
            }
            let mut unblocked: libc::sigset_t = std::mem::zeroed();
            if libc::sigemptyset(&mut unblocked) != 0
                || libc::sigaddset(&mut unblocked, libc::SIGALRM) != 0
                || libc::sigprocmask(libc::SIG_UNBLOCK, &unblocked, std::ptr::null_mut()) != 0
            {
                return Err(std::io::Error::last_os_error());
            }
            libc::alarm(wall_seconds as u32);
            Ok(())
        });
    }
    let started = Instant::now();
    let mut child = match command.spawn() {
        Ok(child) => child,
        Err(error) => {
            attempt_usage::launch_failed(worker);
            return Err(error).context("could not start the supervised component worker");
        }
    };
    let mut stdin = child.stdin.take().expect("configured worker stdin");
    let stdout = child.stdout.take().expect("configured worker stdout");
    let stderr = child.stderr.take().expect("configured worker stderr");
    let (exit, sent, output, errors) = thread::scope(|scope| {
        let output = scope.spawn(|| read_pipe(stdout, OUTPUT_LIMIT));
        let errors = scope.spawn(|| read_pipe(stderr, 4096));
        // Input cannot block the supervising thread when the worker stops reading.
        let sent = scope.spawn(move || stdin.write_all(input));
        let exit = match wait_component(&mut child, started, budgets) {
            Ok(exit) => {
                attempt_usage::reaped_after(worker, exit.elapsed, exit.status, &exit.usage);
                Ok(exit)
            }
            Err(error) => {
                // No successful wait occurred on this error path. Kill the whole
                // private group and reap our exact PID before joining pipe readers.
                // ECHILD means ownership was lost; signaling that numerical PID
                // could then target a reused process/group. Do not invent usage.
                if error
                    .downcast_ref::<std::io::Error>()
                    .is_some_and(|error| error.raw_os_error() == Some(libc::ECHILD))
                {
                    attempt_usage::wait_failed(worker);
                } else {
                    let _ = kill_component(&child);
                    match wait_measured(&mut child) {
                        Ok((status, usage)) => {
                            attempt_usage::reaped(worker, started, status, &usage)
                        }
                        Err(_) => attempt_usage::wait_failed(worker),
                    }
                }
                Err(error).context("component supervision failed")
            }
        };
        (
            exit,
            sent.join().expect("stdin writer"),
            output.join().expect("stdout reader"),
            errors.join().expect("stderr reader"),
        )
    });
    let exit = exit?;
    check_component_limits(&exit, budgets)?;
    ensure!(exit.status.success(), "fixed component worker failed");
    sent.context("could not send the synthetic component input")?;
    errors?;
    serde_json::from_slice(&output?).context("invalid fixed component receipt")
}

fn check_component_limits(exit: &ComponentExit, budgets: ComponentBudgets) -> Result<()> {
    // Fail closed even if a successful exit was only collected after a limit.
    // A SIGKILL with sub-threshold CPU is not itself CPU-limit evidence: the
    // kernel's coarse RLIMIT accounting (or an external signal) is not inferred.
    let cpu = Duration::from_micros(
        attempt_usage::process_cpu_us(&exit.usage).context("invalid component CPU measurement")?,
    );
    if cpu >= budgets.cpu {
        return Err(ComponentLimit::Cpu.into());
    }
    // The archive stores wait4, not the live process-clock sample. Do not issue
    // a CPU-limit cause that its immutable resource_usage cannot substantiate.
    ensure!(
        exit.observed_limit != Some(ComponentLimit::Cpu),
        "component CPU observations disagree"
    );
    if exit.elapsed >= budgets.wall {
        return Err(ComponentLimit::Wall.into());
    }
    ensure!(
        exit.observed_limit.is_none(),
        "component wall observations disagree"
    );
    Ok(())
}

struct ComponentExit {
    status: ExitStatus,
    usage: libc::rusage,
    elapsed: Duration,
    observed_limit: Option<ComponentLimit>,
}

fn process_clock(clock: libc::clockid_t) -> std::io::Result<Duration> {
    let mut value = std::mem::MaybeUninit::<libc::timespec>::uninit();
    if unsafe { libc::clock_gettime(clock, value.as_mut_ptr()) } != 0 {
        return Err(std::io::Error::last_os_error());
    }
    let value = unsafe { value.assume_init() };
    let invalid = || std::io::Error::from_raw_os_error(libc::EINVAL);
    let seconds = u64::try_from(value.tv_sec).map_err(|_| invalid())?;
    let nanos = u32::try_from(value.tv_nsec)
        .ok()
        .filter(|nanos| *nanos < 1_000_000_000)
        .ok_or_else(invalid)?;
    Ok(Duration::new(seconds, nanos))
}

fn kill_component(child: &Child) -> std::io::Result<()> {
    // setpgid ran before spawn returned. Never signal an unrelated global PID.
    if unsafe { libc::kill(-(child.id() as libc::pid_t), libc::SIGKILL) } == 0 {
        return Ok(());
    }
    let error = std::io::Error::last_os_error();
    if error.raw_os_error() == Some(libc::ESRCH) {
        Ok(())
    } else {
        Err(error)
    }
}

fn wait_component(
    child: &mut Child,
    started: Instant,
    budgets: ComponentBudgets,
) -> Result<ComponentExit> {
    let mut clock = 0;
    // Unlike clock_gettime, clock_getcpuclockid returns the error number itself.
    let code = unsafe { libc::clock_getcpuclockid(child.id() as libc::pid_t, &mut clock) };
    let initial = if code == 0 {
        process_clock(clock)
    } else {
        Err(std::io::Error::from_raw_os_error(code))
    };
    if let Err(error) = initial {
        // The first lookup/sample has the same legitimate fast-exit race as
        // subsequent samples. Resolve it only through our exact child's wait4.
        if let Some((status, usage)) = poll_measured(child)? {
            return Ok(ComponentExit {
                status,
                usage,
                elapsed: started.elapsed(),
                observed_limit: None,
            });
        }
        return Err(error).context("component CPU clock unavailable");
    }
    loop {
        if let Some((status, usage)) = poll_measured(child)? {
            return Ok(ComponentExit {
                status,
                usage,
                elapsed: started.elapsed(),
                observed_limit: None,
            });
        }
        let cpu = match process_clock(clock) {
            Ok(cpu) => cpu,
            Err(error) => {
                // Exit can race the clock read. Only a successful wait4 resolves
                // that race; a still-live worker without a CPU clock is rejected.
                if let Some((status, usage)) = poll_measured(child)? {
                    return Ok(ComponentExit {
                        status,
                        usage,
                        elapsed: started.elapsed(),
                        observed_limit: None,
                    });
                }
                return Err(error).context("component CPU clock lost");
            }
        };
        let elapsed = started.elapsed();
        let limit = if cpu >= budgets.cpu {
            Some(ComponentLimit::Cpu)
        } else if elapsed >= budgets.wall {
            Some(ComponentLimit::Wall)
        } else {
            None
        };
        if let Some(limit) = limit {
            kill_component(child)?;
            let (status, usage) = wait_measured(child)?;
            return Ok(ComponentExit {
                status,
                usage,
                elapsed: started.elapsed(),
                observed_limit: Some(limit),
            });
        }
        thread::sleep(budgets.poll);
    }
}

fn poll_measured(child: &Child) -> std::io::Result<Option<(ExitStatus, libc::rusage)>> {
    wait_measured_options(child, libc::WNOHANG)
}

fn wait_measured_options(
    child: &Child,
    options: libc::c_int,
) -> std::io::Result<Option<(ExitStatus, libc::rusage)>> {
    use std::os::unix::process::ExitStatusExt;
    loop {
        let mut status = 0;
        let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
        let reaped = unsafe {
            libc::wait4(
                child.id() as libc::pid_t,
                &mut status,
                options,
                usage.as_mut_ptr(),
            )
        };
        if reaped > 0 {
            return Ok(Some((ExitStatus::from_raw(status), unsafe {
                usage.assume_init()
            })));
        }
        if reaped == 0 {
            return Ok(None);
        }
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() != Some(libc::EINTR) {
            return Err(error);
        }
    }
}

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
    wait_measured_options(child, 0)?
        .ok_or_else(|| std::io::Error::other("blocking wait4 returned no status"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::policy;

    fn component_budgets(cpu: Duration, wall: Duration) -> ComponentBudgets {
        ComponentBudgets {
            cpu,
            wall,
            poll: Duration::from_millis(2),
        }
    }

    fn observed_child(measured: &Value) -> &Value {
        let children = measured["subprocesses"].as_array().unwrap();
        assert_eq!(children.len(), 1);
        let child = &children[0];
        assert_eq!(child["state"], "exited");
        assert!(child["reason"].is_null());
        assert!(child["wall_ns"].is_u64());
        assert!(child["user_cpu_us"].is_u64());
        assert!(child["system_cpu_us"].is_u64());
        assert!(measured["total_cpu_us"].is_u64());
        child
    }

    #[test]
    fn component_grants_reject_invalid_bounds_and_preserve_integer_precision() {
        for (cpu, wall) in [
            (0, 1),
            (1, 0),
            (5_000_001, 1),
            (1, 15_000_000_001),
            (u64::MAX, u64::MAX),
        ] {
            let (result, usage) = attempt_usage::measure(|| {
                run_component_with_grant("raise AssertionError('must not start')", b"", cpu, wall)
            });
            assert!(result.is_err());
            assert!(usage["subprocesses"].as_array().unwrap().is_empty());
        }
        use std::os::unix::process::ExitStatusExt;
        let budgets = component_budgets(
            Duration::from_micros(120_001),
            Duration::from_nanos(234_000_001),
        );
        let mut exit = ComponentExit {
            status: ExitStatus::from_raw(0),
            usage: unsafe { std::mem::zeroed() },
            elapsed: Duration::from_nanos(234_000_000),
            observed_limit: None,
        };
        exit.usage.ru_utime.tv_usec = 120_000;
        assert!(check_component_limits(&exit, budgets).is_ok());
        exit.usage.ru_utime.tv_usec += 1;
        assert_eq!(
            check_component_limits(&exit, budgets)
                .unwrap_err()
                .downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Cpu)
        );
        exit.usage.ru_utime.tv_usec -= 1;
        exit.elapsed += Duration::from_nanos(1);
        assert_eq!(
            check_component_limits(&exit, budgets)
                .unwrap_err()
                .downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Wall)
        );
    }

    #[test]
    fn component_campaign_grants_stop_workers_before_rounded_kernel_backstops() {
        for (worker, cpu, wall, cause) in [
            (
                "while True: pass",
                60_001,
                2_000_000_000,
                ComponentLimit::Cpu,
            ),
            (
                "import time; time.sleep(10)",
                1_000_000,
                60_000_001,
                ComponentLimit::Wall,
            ),
        ] {
            let (result, usage) =
                attempt_usage::measure(|| run_component_with_grant(worker, b"", cpu, wall));
            assert_eq!(
                result.unwrap_err().downcast_ref::<ComponentLimit>(),
                Some(&cause)
            );
            let child = observed_child(&usage);
            assert_eq!(child["exit_code"], -libc::SIGKILL);
            if cause == ComponentLimit::Cpu {
                let used = child["user_cpu_us"].as_u64().unwrap()
                    + child["system_cpu_us"].as_u64().unwrap();
                assert!((cpu..1_000_000).contains(&used), "{usage}");
            } else {
                assert!(
                    (wall..1_000_000_000).contains(&child["wall_ns"].as_u64().unwrap()),
                    "{usage}"
                );
            }
        }
    }

    #[test]
    fn component_success_uses_exact_kernel_limits_and_retains_json() {
        const WORKER: &str = r#"
import ctypes, json, os, resource, sys
death_signal = ctypes.c_int()
assert ctypes.CDLL(None).prctl(2, ctypes.byref(death_signal), 0, 0, 0) == 0
print(json.dumps({
    'input': json.load(sys.stdin),
    'limits': resource.getrlimit(resource.RLIMIT_CPU),
    'death_signal': death_signal.value,
    'private_group': os.getpgrp() == os.getpid(),
}))
"#;
        let (result, measured) =
            attempt_usage::measure(|| run_component(WORKER, b"{\"fixed\":true}"));
        assert_eq!(
            result.unwrap(),
            serde_json::json!({"input":{"fixed":true},"limits":[5,5],
                "death_signal":libc::SIGKILL,"private_group":true})
        );
        assert_eq!(observed_child(&measured)["exit_code"], 0);
    }

    #[test]
    fn component_cpu_stop_is_observed_measured_and_does_not_reap_other_children() {
        let mut unrelated = Command::new("/bin/sh")
            .args(["-c", "exit 17"])
            .spawn()
            .unwrap();
        let budgets = component_budgets(Duration::from_millis(80), Duration::from_secs(3));
        let (result, measured) =
            attempt_usage::measure(|| run_component_with_budgets("while True: pass", b"", budgets));
        assert_eq!(
            result.unwrap_err().downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Cpu)
        );
        let child = observed_child(&measured);
        assert_eq!(child["exit_code"], -libc::SIGKILL);
        let cpu = child["user_cpu_us"].as_u64().unwrap() + child["system_cpu_us"].as_u64().unwrap();
        assert!(cpu >= 80_000, "{measured}");
        assert!(
            child["wall_ns"].as_u64().unwrap() < 3_000_000_000,
            "{measured}"
        );
        assert_eq!(unrelated.wait().unwrap().code(), Some(17));
        eprintln!("component active CPU guard: {measured}");
    }

    #[test]
    fn component_wall_guard_interrupts_a_worker_that_does_not_read_stdin() {
        let budgets = component_budgets(Duration::from_secs(2), Duration::from_millis(80));
        let (result, measured) = attempt_usage::measure(|| {
            run_component_with_budgets(
                "import time; time.sleep(10)",
                &vec![b'x'; MAX_INPUT_BYTES],
                budgets,
            )
        });
        assert_eq!(
            result.unwrap_err().downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Wall)
        );
        let child = observed_child(&measured);
        assert_eq!(child["exit_code"], -libc::SIGKILL);
        let elapsed = child["wall_ns"].as_u64().unwrap();
        assert!((80_000_000..2_000_000_000).contains(&elapsed), "{measured}");
        eprintln!("component active wall guard: {measured}");
    }

    #[test]
    fn component_exit_codes_and_unconfirmed_signals_are_not_limit_evidence() {
        for worker in [
            "raise SystemExit(3)",
            "raise SystemExit(124)",
            "raise SystemExit(137)",
            "import os,signal; os.kill(os.getpid(), signal.SIGKILL)",
            "print('not JSON')",
        ] {
            let (result, measured) = attempt_usage::measure(|| run_component(worker, b""));
            assert!(result
                .unwrap_err()
                .downcast_ref::<ComponentLimit>()
                .is_none());
            observed_child(&measured);
        }
    }

    #[test]
    fn component_collection_requires_archivable_limit_evidence() {
        use std::os::unix::process::ExitStatusExt;
        let budgets = component_budgets(Duration::from_secs(5), Duration::from_secs(15));
        let mut exit = ComponentExit {
            status: ExitStatus::from_raw(0),
            usage: unsafe { std::mem::zeroed() },
            elapsed: Duration::from_secs(6),
            observed_limit: Some(ComponentLimit::Cpu),
        };
        exit.usage.ru_utime.tv_sec = 4;
        exit.usage.ru_utime.tv_usec = 999_999;
        let error = check_component_limits(&exit, budgets).unwrap_err();
        assert!(error.downcast_ref::<ComponentLimit>().is_none());
        // An exact wait4 threshold is independently verifiable from the archive.
        exit.usage.ru_stime.tv_usec = 1;
        assert_eq!(
            check_component_limits(&exit, budgets)
                .unwrap_err()
                .downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Cpu)
        );
        exit.usage.ru_utime.tv_sec = 0;
        exit.usage.ru_utime.tv_usec = 0;
        exit.observed_limit = None;
        exit.elapsed = Duration::from_secs(15);
        assert_eq!(
            check_component_limits(&exit, budgets)
                .unwrap_err()
                .downcast_ref::<ComponentLimit>(),
            Some(&ComponentLimit::Wall)
        );
        exit.elapsed = Duration::from_secs(1);
        assert!(check_component_limits(&exit, budgets).is_ok());
    }

    #[test]
    fn component_initial_clock_lookup_accepts_an_already_exited_child() {
        let budgets = component_budgets(Duration::from_secs(5), Duration::from_secs(15));
        for code in [0, 3, 124] {
            let started = Instant::now();
            let mut child = Command::new("/bin/sh")
                .args(["-c", &format!("exit {code}")])
                .spawn()
                .unwrap();
            let mut info = std::mem::MaybeUninit::<libc::siginfo_t>::uninit();
            // WNOWAIT establishes the race deterministically without consuming
            // the child's status/rusage that the production wait4 must collect.
            assert_eq!(
                unsafe {
                    libc::waitid(
                        libc::P_PID,
                        child.id(),
                        info.as_mut_ptr(),
                        libc::WEXITED | libc::WNOWAIT,
                    )
                },
                0
            );
            let exit = wait_component(&mut child, started, budgets).unwrap();
            assert_eq!(exit.status.code(), Some(code));
            assert!(check_component_limits(&exit, budgets).is_ok());
        }
        for _ in 0..5 {
            assert_eq!(
                run_component("print('{}')", b"").unwrap(),
                serde_json::json!({})
            );
        }
    }

    #[test]
    fn component_kernel_guards_survive_delayed_supervisor_polling() {
        for (worker, cpu, wall, signal) in [
            ("while True: pass", 1, 4, libc::SIGKILL),
            ("import time; time.sleep(10)", 3, 1, libc::SIGALRM),
        ] {
            let budgets = ComponentBudgets {
                cpu: Duration::from_secs(cpu),
                wall: Duration::from_secs(wall),
                poll: Duration::from_secs(2),
            };
            let (result, measured) =
                attempt_usage::measure(|| run_component_with_budgets(worker, b"", budgets));
            let error = result.unwrap_err();
            let child = observed_child(&measured);
            assert_eq!(child["exit_code"], -signal, "{measured}");
            let measured_cpu =
                child["user_cpu_us"].as_u64().unwrap() + child["system_cpu_us"].as_u64().unwrap();
            if signal == libc::SIGALRM {
                assert_eq!(
                    error.downcast_ref::<ComponentLimit>(),
                    Some(&ComponentLimit::Wall)
                );
            } else if measured_cpu >= 1_000_000 {
                assert_eq!(
                    error.downcast_ref::<ComponentLimit>(),
                    Some(&ComponentLimit::Cpu)
                );
            } else {
                // Some kernels account a hard-limit kill just below the nominal
                // threshold. Preserve failure without inventing its cause.
                assert!(error.downcast_ref::<ComponentLimit>().is_none());
            }
            eprintln!("component kernel guard {signal}: {measured}");
        }
    }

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
        let output = Command::new("/proc/self/exe")
            .args(["--exact", "fixed_python::tests::wait4_survives_a_non_restarting_signal_in_an_isolated_test_process"])
            .env("ALPHA_WAIT4_SIGNAL_CHILD", "1").output().unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}
