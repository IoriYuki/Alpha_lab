//! Execute only in-binary, fixed Qlib programs using bounded stdin/stdout and a timeout.
use anyhow::{bail, ensure, Context, Result};
use serde_json::Value;
use std::{
    env,
    io::{Read, Write},
    process::{Command, Stdio},
    thread,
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
    ensure!(input.len() <= MAX_INPUT_BYTES, "input too large");
    // PATH is a host setting. The JSON input cannot select an engine or executable.
    let mut child = Command::new("/usr/bin/timeout")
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
        .env(
            "PATH",
            env::var_os("PATH").context("host Python PATH unavailable")?,
        )
        .env("OPENBLAS_NUM_THREADS", "1")
        .env("OMP_NUM_THREADS", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .context("could not start the fixed Qlib worker using GNU timeout")?;
    let mut stdin = child.stdin.take().context("worker stdin unavailable")?;
    let stdout = child.stdout.take().context("worker stdout unavailable")?;
    let stderr = child.stderr.take().context("worker stderr unavailable")?;
    let (status, sent, output, errors) = thread::scope(|scope| -> Result<_> {
        let output = scope.spawn(|| read_pipe(stdout, OUTPUT_LIMIT));
        let errors = scope.spawn(|| read_pipe(stderr, 4096));
        let sent = stdin.write_all(input);
        drop(stdin);
        let status = child.wait()?;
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
