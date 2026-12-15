//! Read the host's Codex weekly window. Never start a model turn, use reset
//! credits or expose raw account data. This is a pre-dispatch check, not metering.
use crate::{native::NativeLifecycle, policy};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Read, Write},
    os::unix::process::CommandExt,
    path::Path,
    process::{Command, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

const WEEK: u64 = 7 * 24 * 60;
const CAP: u64 = 20;

// Keep upstream text, credentials and account fields out of errors and logs.
#[derive(Debug, Clone, Copy, PartialEq)]
struct UsageError(&'static str);

impl std::fmt::Display for UsageError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for UsageError {}

const UNAUTHORIZED: UsageError = UsageError("weekly_usage_sign_in_required");

fn classify_failure(error: &Value) -> UsageError {
    let message = error["message"].as_str().unwrap_or("").to_ascii_lowercase();
    let code = error["code"].as_i64();
    if code == Some(401) || (code == Some(-32603) && message.contains("401 unauthorized")) {
        UNAUTHORIZED
    } else if code == Some(-32600) && message.contains("authentication required") {
        UsageError("weekly_usage_login_missing")
    } else if code == Some(403) || message.contains("403 forbidden") {
        UsageError("weekly_usage_forbidden")
    } else if code == Some(429) || message.contains("429 too many requests") {
        UsageError("weekly_usage_throttled")
    } else {
        UsageError("weekly_usage_unavailable")
    }
}

fn window(snapshot: &Value, now: u64) -> Option<(u64, u64)> {
    if !snapshot["limitId"].is_null() && snapshot["limitId"] != "codex" {
        return None;
    }
    let mut found = None;
    for name in ["primary", "secondary"] {
        let item = &snapshot[name];
        if item.is_null() {
            continue;
        }
        if item["windowDurationMins"].as_u64()? != WEEK {
            continue;
        }
        let used = item["usedPercent"].as_u64()?;
        let reset = item["resetsAt"].as_u64()?;
        if found.is_some() || used > 100 || reset <= now || reset > now.checked_add(WEEK * 60)? {
            return None;
        }
        found = Some((used, reset));
    }
    found
}

fn blocked(snapshot: &Value) -> bool {
    !snapshot["rateLimitReachedType"].is_null()
        || !matches!(
            snapshot["spendControlReached"],
            Value::Null | Value::Bool(false)
        )
        || ["primary", "secondary"].iter().any(|name| {
            let item = &snapshot[*name];
            !item.is_null() && !matches!(item["usedPercent"].as_u64(), Some(0..100))
        })
}

fn assess(data: &Value, now: u64) -> Value {
    let fallback = &data["rateLimits"];
    let bucket = match &data["rateLimitsByLimitId"] {
        Value::Null => fallback,
        Value::Object(map) => map.get("codex").unwrap_or(&Value::Null),
        _ => &Value::Null,
    };
    let mut outcome = json!({"scope":"codex_weekly_usage","cap_percent":CAP,"checked_at":now,
        "weekly_used_percent":null,"resets_at":null,"can_start":false,"reason":"weekly_usage_unavailable"});
    let Some((used, reset)) = window(bucket, now) else {
        return outcome;
    };
    // The API requires a legacy snapshot even with the per-limit map. When
    // both describe Codex, neither view may contradict the other or deny use.
    let same_meter = fallback["limitId"] == "codex" || fallback["limitId"].is_null();
    if !fallback.is_object()
        || !(same_meter || fallback["limitId"].is_string())
        || (same_meter && window(fallback, now) != Some((used, reset)))
    {
        return outcome;
    }
    outcome["weekly_used_percent"] = json!(used);
    outcome["resets_at"] = json!(reset);
    let reason = if used >= CAP {
        "weekly_usage_limit"
    } else if data["ordinaryUsageAllowed"] != true
        || blocked(bucket)
        || (same_meter && blocked(fallback))
    {
        "ordinary_usage_unconfirmed"
    } else {
        outcome["can_start"] = json!(true);
        "below_weekly_limit"
    };
    outcome["reason"] = json!(reason);
    outcome
}

fn exchange(mut input: impl Write, output: impl Read) -> Result<Value> {
    let mut lines = BufReader::new(output.take(1024 * 1024)).lines();
    let mut client = NativeLifecycle::new(|frame| {
        writeln!(input, "{frame}")?;
        input.flush()?;
        if frame.get("id").is_none() {
            return Ok(None);
        }
        for line in lines.by_ref().take(128) {
            let reply: Value = serde_json::from_str(&line?)?;
            if reply.get("id").is_some() {
                ensure!(reply.get("method").is_none(), "unexpected server request");
                ensure!(reply["id"] == frame["id"], "unexpected response id");
                if frame["method"] == "account/rateLimits/read" && reply.get("result").is_none() {
                    if let Some(error) = reply.get("error") {
                        return Err(classify_failure(error).into());
                    }
                }
                return Ok(Some(reply));
            }
        }
        anyhow::bail!("missing usage response")
    });
    client.initialize()?;
    let method = "account/rateLimits/read";
    let params = json!({"excludeResetCreditDetails":true});
    match client.request(method, params.clone()) {
        // account/read can still report a cached account after a failed
        // refresh. Only a second, fresh rate-limit response can permit launch.
        Err(error) if error.downcast_ref::<UsageError>() == Some(&UNAUTHORIZED) => {
            if !client.refresh_chatgpt().unwrap_or(false) {
                return Err(UNAUTHORIZED.into());
            }
            client.request(method, params)
        }
        result => result,
    }
}

fn read(cwd: &Path) -> Result<Value> {
    let mut child = Command::new("codex")
        .args([
            "app-server",
            "--listen",
            "stdio://",
            "-c",
            "forced_login_method=\"chatgpt\"",
        ])
        .current_dir(cwd)
        .env_remove("OPENAI_API_KEY")
        .env_remove("CODEX_API_KEY")
        .env_remove("CODEX_ACCESS_TOKEN")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()?;
    let (tx, rx) = mpsc::sync_channel(1);
    let pipes = child.stdin.take().zip(child.stdout.take());
    let reader = thread::Builder::new().spawn(move || {
        let result = pipes
            .context("missing pipes")
            .and_then(|(input, output)| exchange(input, output));
        let _ = tx.send(result);
    });
    let reply = rx.recv_timeout(Duration::from_secs(12));
    // Closing the request pipe normally ends the stdio server. Reject a
    // response from an abnormal exit, even if the JSON looked valid.
    let deadline = Instant::now() + Duration::from_secs(1);
    while reply.is_ok() && Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => {
                ensure!(status.success(), "usage reader failed");
                reader?
                    .join()
                    .map_err(|_| anyhow::anyhow!("usage reader panicked"))?;
                return reply?;
            }
            Ok(None) => thread::sleep(Duration::from_millis(10)),
            Err(_) => break,
        }
    }
    // Timeout only. The unreaped leader owns this process group.
    unsafe { libc::kill(-(child.id() as i32), libc::SIGKILL) };
    child.wait()?;
    if matches!(reply, Err(mpsc::RecvTimeoutError::Timeout)) {
        return Err(UsageError("weekly_usage_timeout").into());
    }
    anyhow::bail!("usage reader unavailable")
}

/// Only the sanitized decision is available to the host. Never reuse a previous read.
pub fn check(cwd: &Path) -> Value {
    let result = read(cwd);
    let mut decision = assess(
        result.as_ref().unwrap_or(&Value::Null),
        policy::now() as u64,
    );
    if let Err(error) = result {
        if let Some(reason) = error.downcast_ref::<UsageError>() {
            decision["reason"] = json!(reason.0);
        }
    }
    decision
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(used: u64) -> Value {
        json!({"ordinaryUsageAllowed":true,"accountId":"private-account",
        "rateLimits":{"limitId":"codex","primary":{"windowDurationMins":300,"usedPercent":82},
        "secondary":{"windowDurationMins":10080,"usedPercent":used,"resetsAt":3000}}})
    }

    #[test]
    fn weekly_percent_is_not_the_short_window_or_a_spending_permission() {
        for used in [0, 19, 20, 21, 100] {
            let result = assess(&fixture(used), 2000);
            assert_eq!(result["can_start"], used < CAP);
            assert_eq!(result["weekly_used_percent"], used);
            assert!(!result.to_string().contains("private-account"));
        }
        let mut data = fixture(2);
        let mut bucket = data["rateLimits"].clone();
        bucket["primary"] = bucket["secondary"].take();
        data["rateLimitsByLimitId"] = json!({"codex":bucket});
        assert_eq!(assess(&data, 2000)["can_start"], true);
        data["rateLimits"]["secondary"]["usedPercent"] = json!(32);
        assert_eq!(assess(&data, 2000)["can_start"], false);
    }

    #[test]
    fn missing_stale_conflicting_and_disallowed_windows_stop_dispatch() {
        for field in ["windowDurationMins", "usedPercent", "resetsAt"] {
            for value in [json!(-1), json!(false), json!("10"), Value::Null] {
                let mut data = fixture(9);
                data["rateLimits"]["secondary"][field] = value;
                assert_eq!(assess(&data, 2000)["can_start"], false);
            }
        }
        for value in [json!(false), Value::Null] {
            let mut data = fixture(9);
            data["ordinaryUsageAllowed"] = value;
            assert_eq!(assess(&data, 2000)["can_start"], false);
        }
        assert_eq!(assess(&fixture(9), 3000)["can_start"], false);
        let mut data = fixture(9);
        data["rateLimits"]["primary"] = data["rateLimits"]["secondary"].clone();
        assert_eq!(assess(&data, 2000)["can_start"], false);
        assert_eq!(assess(&Value::Null, 2000)["can_start"], false);
        for bad in [
            json!({"rateLimitsByLimitId":{"other":fixture(9)["rateLimits"]}}),
            json!({"rateLimitsByLimitId":{"codex":fixture(85)["rateLimits"]}}),
        ] {
            let mut data = fixture(9);
            data["rateLimitsByLimitId"] = bad["rateLimitsByLimitId"].clone();
            assert_eq!(assess(&data, 2000)["can_start"], false);
        }
        let mut data = fixture(9);
        data["rateLimits"]["spendControlReached"] = json!(true);
        assert_eq!(assess(&data, 2000)["can_start"], false);
    }

    #[test]
    fn per_limit_read_cannot_hide_a_denial_in_the_legacy_codex_view() {
        let mut data = fixture(3);
        data["rateLimitsByLimitId"] = json!({"codex":data["rateLimits"]});
        for denial in [
            json!({"rateLimitReachedType":"rate_limit_reached"}),
            json!({"spendControlReached":true}),
            json!({"spendControlReached":"true"}),
            json!({"primary":{"windowDurationMins":300,"usedPercent":100}}),
        ] {
            let mut changed = data.clone();
            changed["rateLimits"]
                .as_object_mut()
                .unwrap()
                .extend(denial.as_object().unwrap().clone());
            assert_eq!(assess(&changed, 2000)["can_start"], false);
        }
        data["rateLimits"] = Value::Null;
        assert_eq!(assess(&data, 2000)["can_start"], false);
    }

    #[test]
    fn only_one_refresh_and_only_a_fresh_weekly_read_can_authorize() {
        let private = "private-account-must-not-escape";
        let failure = json!({"code":-32603,"message":format!("401 Unauthorized {private}")});
        let account =
            json!({"account":{"type":"chatgpt","email":private},"requiresOpenaiAuth":true});
        for last in [
            json!({"id":4,"result":fixture(19)}),
            json!({"id":4,"result":fixture(20)}),
            json!({"id":4,"error":failure}),
        ] {
            let raw = format!(
                "{}\n{}\n{}\n{last}\n",
                json!({"id":1,"result":{}}),
                json!({"id":2,"error":failure}),
                json!({"id":3,"result":account})
            );
            let mut sent = Vec::new();
            let reply = exchange(&mut sent, raw.as_bytes());
            if last.get("error").is_some() {
                assert_eq!(reply.unwrap_err().to_string(), UNAUTHORIZED.0);
            } else {
                let fresh = reply.unwrap();
                assert_eq!(fresh, last["result"]);
                assert_eq!(assess(&fresh, 2000)["can_start"], fresh == fixture(19));
            }
            let frames = String::from_utf8(sent).unwrap();
            assert!(!frames.contains(private));
            let calls: Vec<Value> = frames
                .lines()
                .map(|l| serde_json::from_str(l).unwrap())
                .collect();
            assert_eq!(calls.len(), 5);
            assert_eq!(
                calls[3],
                json!({"id":3,"method":"account/read","params":{"refreshToken":true}})
            );
            assert_eq!(calls[4]["method"], "account/rateLimits/read");
            assert_eq!(calls[4]["params"], calls[2]["params"]);
        }
    }

    #[test]
    fn no_refresh_for_unrelated_errors_or_uncorrelated_replies() {
        for denied in [
            json!({"id":2,"error":{"code":-32600,"message":"chatgpt authentication required"}}),
            json!({"id":2,"error":{"code":-32603,"message":"403 Forbidden"}}),
            json!({"id":2,"error":{"code":429}}),
            json!({"id":42,"error":{"code":401}}),
            json!({"id":2,"error":{"code":401},"result":fixture(1)}),
        ] {
            let raw = format!("{}\n{denied}\n", json!({"id":1,"result":{}}));
            let mut sent = Vec::new();
            assert!(exchange(&mut sent, raw.as_bytes()).is_err());
            assert_eq!(String::from_utf8(sent).unwrap().lines().count(), 3);
        }
    }

    #[test]
    fn transport_only_initializes_and_reads_never_resets_or_starts_a_turn() {
        let mut frames = Vec::new();
        let response = format!(
            "{{\"id\":1,\"result\":{{}}}}\n{{\"method\":\"notice\"}}\n{}\n",
            json!({"id":2,"result":fixture(15)})
        );
        assert_eq!(
            exchange(&mut frames, response.as_bytes()).unwrap(),
            fixture(15)
        );
        let calls = String::from_utf8(frames)
            .unwrap()
            .lines()
            .map(|line| {
                serde_json::from_str::<Value>(line).unwrap()["method"]
                    .as_str()
                    .unwrap()
                    .to_string()
            })
            .collect::<Vec<_>>();
        assert_eq!(
            calls,
            ["initialize", "initialized", "account/rateLimits/read"]
        );
        for bad in [
            r#"{"id":1,"error":{"message":"401"}}"#,
            r#"{"id":2,"result":{}}"#,
            r#"{"id":1,"method":"login"}"#,
        ] {
            assert!(exchange(Vec::new(), bad.as_bytes()).is_err());
        }
    }
}
