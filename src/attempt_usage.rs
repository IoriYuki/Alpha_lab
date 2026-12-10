//! Per-thread measurement of a trusted synthetic attempt and its fixed workers.
//!
//! Reader/helper threads and unawaited descendants are outside this CPU scope.
//! Nested scopes each include the workers started directly by their shared thread.
use crate::policy;
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    cell::RefCell,
    process::ExitStatus,
    time::{Duration, Instant},
};

#[derive(Clone, Copy)]
struct Cpu {
    user: u64,
    system: u64,
}

fn timeval(value: libc::timeval) -> Option<u64> {
    let seconds = u64::try_from(value.tv_sec).ok()?;
    let micros = u64::try_from(value.tv_usec)
        .ok()
        .filter(|value| *value < 1_000_000)?;
    seconds.checked_mul(1_000_000)?.checked_add(micros)
}
fn cpu(usage: &libc::rusage) -> Option<Cpu> {
    Some(Cpu {
        user: timeval(usage.ru_utime)?,
        system: timeval(usage.ru_stime)?,
    })
}
pub(crate) fn process_cpu_us(usage: &libc::rusage) -> Option<u64> {
    let cpu = cpu(usage)?;
    cpu.user.checked_add(cpu.system)
}
fn thread_cpu() -> Option<Cpu> {
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
    // RUSAGE_THREAD excludes unrelated concurrent threads and their children.
    let result = unsafe { libc::getrusage(libc::RUSAGE_THREAD, usage.as_mut_ptr()) };
    if result != 0 {
        return None;
    }
    cpu(&unsafe { usage.assume_init() })
}
fn elapsed(start: Instant) -> u64 {
    // An Instant duration can only exceed u64 nanoseconds after 584 years.
    u64::try_from(start.elapsed().as_nanos()).expect("attempt duration exceeds 584 years")
}

#[derive(Serialize)]
struct ThreadUsage {
    user_cpu_us: Option<u64>,
    system_cpu_us: Option<u64>,
    reason: Option<&'static str>,
}
fn thread_difference(before: Option<Cpu>, after: Option<Cpu>) -> ThreadUsage {
    let missing = |reason| ThreadUsage {
        user_cpu_us: None,
        system_cpu_us: None,
        reason: Some(reason),
    };
    let (Some(before), Some(after)) = (before, after) else {
        return missing("thread_cpu_sample_failed");
    };
    let (Some(user), Some(system)) = (
        after.user.checked_sub(before.user),
        after.system.checked_sub(before.system),
    ) else {
        return missing("thread_cpu_clock_invalid");
    };
    ThreadUsage {
        user_cpu_us: Some(user),
        system_cpu_us: Some(system),
        reason: None,
    }
}

#[derive(Clone, Serialize)]
struct ProcessUsage {
    sequence: u64,
    worker_sha256: String,
    state: &'static str,
    exit_code: Option<i32>,
    wall_ns: Option<u64>,
    user_cpu_us: Option<u64>,
    system_cpu_us: Option<u64>,
    reason: Option<&'static str>,
}
thread_local! {
    static SCOPES: RefCell<Vec<Vec<ProcessUsage>>> = const { RefCell::new(Vec::new()) };
}
pub(crate) fn active() -> bool {
    SCOPES.with(|scopes| !scopes.borrow().is_empty())
}

fn record(record: ProcessUsage) {
    SCOPES.with(|scopes| {
        for scope in scopes.borrow_mut().iter_mut() {
            let mut record = record.clone();
            record.sequence = scope.len() as u64 + 1;
            scope.push(record);
        }
    });
}
fn unavailable(worker: &str, state: &'static str, reason: &'static str) {
    if !active() {
        return;
    }
    record(ProcessUsage {
        sequence: 0,
        worker_sha256: policy::hash(worker.as_bytes()),
        state,
        exit_code: None,
        wall_ns: None,
        user_cpu_us: None,
        system_cpu_us: None,
        reason: Some(reason),
    });
}
pub(crate) fn not_started(worker: &str, reason: &'static str) {
    unavailable(worker, "not_started", reason);
}
pub(crate) fn launch_failed(worker: &str) {
    unavailable(worker, "launch_failed", "process_launch_failed");
}
pub(crate) fn wait_failed(worker: &str) {
    unavailable(worker, "wait_failed", "process_wait_failed");
}

pub(crate) fn reaped(worker: &str, start: Instant, status: ExitStatus, usage: &libc::rusage) {
    reaped_after(worker, start.elapsed(), status, usage);
}

// The supervised component records the same collection instant used to decide
// its wall limit. Later receipt serialization cannot change that observation.
pub(crate) fn reaped_after(
    worker: &str,
    elapsed: Duration,
    status: ExitStatus,
    usage: &libc::rusage,
) {
    if !active() {
        return;
    }
    use std::os::unix::process::ExitStatusExt;
    let measured = cpu(usage);
    record(ProcessUsage {
        sequence: 0,
        worker_sha256: policy::hash(worker.as_bytes()),
        state: "exited",
        exit_code: status
            .code()
            .or_else(|| status.signal().map(|signal| -signal)),
        wall_ns: Some(
            u64::try_from(elapsed.as_nanos()).expect("worker duration exceeds 584 years"),
        ),
        user_cpu_us: measured.map(|cpu| cpu.user),
        system_cpu_us: measured.map(|cpu| cpu.system),
        reason: measured.is_none().then_some("process_cpu_clock_invalid"),
    });
}

struct Scope(usize);
impl Scope {
    fn enter() -> Self {
        SCOPES.with(|scopes| {
            let mut scopes = scopes.borrow_mut();
            let depth = scopes.len();
            scopes.push(Vec::new());
            Self(depth)
        })
    }
    fn finish(self) -> Vec<ProcessUsage> {
        SCOPES.with(|scopes| scopes.borrow_mut().pop().expect("active measurement scope"))
    }
}
impl Drop for Scope {
    fn drop(&mut self) {
        SCOPES.with(|scopes| scopes.borrow_mut().truncate(self.0));
    }
}

fn total(thread: &ThreadUsage, processes: &[ProcessUsage]) -> (Option<u64>, Option<&'static str>) {
    let (Some(user), Some(system)) = (thread.user_cpu_us, thread.system_cpu_us) else {
        return (None, Some("thread_cpu_unavailable"));
    };
    let mut total = user.checked_add(system);
    for process in processes {
        // A preflight rejection never invoked spawn. A launch error is different:
        // std may already have reaped a short-lived exec-failure child internally,
        // leaving no PID/rusage for us. Its missing CPU must invalidate the total.
        if process.state == "not_started" {
            continue;
        }
        let (Some(user), Some(system)) = (process.user_cpu_us, process.system_cpu_us) else {
            return (None, Some("subprocess_cpu_unavailable"));
        };
        total = total
            .and_then(|sum| sum.checked_add(user))
            .and_then(|sum| sum.checked_add(system));
    }
    (total, total.is_none().then_some("cpu_total_overflow"))
}

/// Measure one trusted closure without changing its return value or error semantics.
/// No scope is inherited by other threads. No records are silently truncated.
pub(crate) fn measure<T>(operation: impl FnOnce() -> T) -> (T, Value) {
    let started = Instant::now();
    let before = thread_cpu();
    let scope = Scope::enter();
    let result = operation();
    let thread = thread_difference(before, thread_cpu());
    let processes = scope.finish();
    let (total_cpu_us, total_cpu_reason) = total(&thread, &processes);
    (
        result,
        json!({"schema_version":1,"method":"linux_rusage_thread_wait4",
        "wall_ns":elapsed(started),"thread":thread,"subprocesses":processes,
        "total_cpu_us":total_cpu_us,"total_cpu_reason":total_cpu_reason}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn missing_samples_and_invalid_clocks_are_not_zero_cpu() {
        let unknown = thread_difference(None, Some(Cpu { user: 1, system: 1 }));
        assert_eq!(unknown.reason, Some("thread_cpu_sample_failed"));
        assert_eq!(total(&unknown, &[]), (None, Some("thread_cpu_unavailable")));
        let reversed = thread_difference(
            Some(Cpu { user: 2, system: 1 }),
            Some(Cpu { user: 1, system: 1 }),
        );
        assert_eq!(reversed.reason, Some("thread_cpu_clock_invalid"));
        assert_eq!(
            timeval(libc::timeval {
                tv_sec: 0,
                tv_usec: 1_000_000
            }),
            None
        );
        let overflow = ThreadUsage {
            user_cpu_us: Some(u64::MAX),
            system_cpu_us: Some(1),
            reason: None,
        };
        assert_eq!(total(&overflow, &[]), (None, Some("cpu_total_overflow")));
        let (_, failed) = measure(|| wait_failed("unobserved-worker"));
        assert!(failed["subprocesses"][0]["wall_ns"].is_null());
        assert!(failed["total_cpu_us"].is_null());
        assert_eq!(failed["total_cpu_reason"], "subprocess_cpu_unavailable");
    }
    #[test]
    fn scopes_are_thread_local_nested_and_restored_after_panics() {
        assert!(!active());
        let ((inner, other), outer) = measure(|| {
            not_started("one", "input_too_large");
            let (_, inner) = measure(|| not_started("two", "input_too_large"));
            let other =
                std::thread::spawn(|| measure(|| not_started("three", "input_too_large")).1)
                    .join()
                    .unwrap();
            (inner, other)
        });
        assert_eq!(outer["subprocesses"].as_array().unwrap().len(), 2);
        assert_eq!(inner["subprocesses"].as_array().unwrap().len(), 1);
        assert_eq!(other["subprocesses"].as_array().unwrap().len(), 1);
        assert_eq!(outer["subprocesses"][1]["sequence"], 2);
        assert!(!active());
        let _ = std::panic::catch_unwind(|| measure(|| panic!("isolated scope")));
        assert!(!active());
        assert!(measure(|| 42).1["subprocesses"]
            .as_array()
            .unwrap()
            .is_empty());
    }
}
