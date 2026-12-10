//! CLI-only checks for a synthetic preregistration; no engine or state is opened.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    process::{Command, Output, Stdio},
};
const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const EXAMPLE: &[u8] = include_bytes!("../examples/research/baseline/plan.synthetic.json");
const ARMS: [&str; 2] = ["unmodified_rdagent", "alphalab"];
fn example() -> Value {
    serde_json::from_slice(EXAMPLE).unwrap()
}
fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
fn both(field: &str, value: Value) -> Value {
    let mut plan = example();
    for arm in ARMS {
        *plan.pointer_mut(&format!("/arms/{arm}/{field}")).unwrap() = value.clone();
    }
    plan
}
fn invoke(input: &[u8], old_state: bool) -> Output {
    let dir = tempfile::tempdir().unwrap();
    let original = dir.path().join("input.json");
    let state = dir.path().join("never-open-state");
    fs::write(&original, input).unwrap();
    if old_state {
        fs::write(&state, b"preserved historical state").unwrap();
    }
    let output = Command::new(BIN)
        .current_dir(dir.path())
        .env_clear()
        .env("PATH", dir.path().join("no-workers"))
        .args(["--state", state.to_str().unwrap(), "research-baseline-plan"])
        .stdin(fs::File::open(&original).unwrap())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .unwrap();
    assert_eq!(fs::read(&original).unwrap(), input);
    assert_eq!(state.exists(), old_state);
    if old_state {
        assert_eq!(fs::read(&state).unwrap(), b"preserved historical state");
    }
    assert_eq!(
        fs::read_dir(dir.path()).unwrap().count(),
        1 + usize::from(old_state)
    );
    output
}
fn evaluate(plan: &Value) -> Value {
    receipt(&serde_json::to_vec(plan).unwrap(), true)
}
fn receipt(input: &[u8], old_state: bool) -> Value {
    let output = invoke(input, old_state);
    assert!(output.status.success(), "{output:?}");
    assert!(output.stderr.is_empty());
    let result: Value = serde_json::from_slice(&output.stdout).unwrap();
    let plan: Value = serde_json::from_slice(input).unwrap();
    assert_eq!(result["input_sha256"], hash(input));
    let canonical = serde_json::to_vec(&plan).unwrap();
    assert_eq!(result["plan_sha256"], hash(&canonical));
    assert_eq!(result["scope"], "synthetic_baseline_plan_check");
    assert_eq!(result["synthetic_only"], true);
    for flag in [
        "controlled_study_executed",
        "market_holdout_sealed",
        "research_validated",
        "deployment_permitted",
    ] {
        assert_eq!(result[flag], false);
    }
    result
}
fn blocked(plan: Value) {
    assert_eq!(evaluate(&plan)["status"], "blocked");
}
fn matched(plan: Value) {
    assert_eq!(evaluate(&plan)["status"], "matched");
}
#[test]
fn both_denominators_and_semantic_digest_survive_cli_serialization_without_state() {
    let raw = receipt(EXAMPLE, false);
    let compact = evaluate(&example());
    assert_eq!(raw["status"], "matched");
    assert_eq!(raw["plan_sha256"], compact["plan_sha256"]);
    assert_ne!(raw["input_sha256"], compact["input_sha256"]);
    for (mode, denominator, other) in [
        ("fixed_resource", "cpu_seconds", "attempts"),
        ("fixed_attempts", "attempts", "cpu_seconds"),
    ] {
        let mut plan = example();
        plan["comparison_mode"] = json!(mode);
        plan["primary_denominator"] = json!(denominator);
        let result = evaluate(&plan);
        assert_eq!(result["status"], "matched");
        assert_eq!(result["primary_denominator"], denominator);
        plan["primary_denominator"] = json!(other);
        blocked(plan);
    }
}

#[test]
fn matching_each_other_is_not_matching_frozen_sources_or_known_evidence() {
    for field in ["data/snapshot_sha256", "data/roster_sha256"] {
        blocked(both(field, json!("0".repeat(64))));
    }
    blocked(both("engine/qlib_commit", json!("0".repeat(40))));
    blocked(both("engine/qlib_commit", Value::Null));
    let mut missing = example();
    for arm in ARMS {
        let data = &mut missing["arms"][arm]["data"];
        data.as_object_mut().unwrap().remove("roster_sha256");
    }
    blocked(missing);
}

#[test]
fn half_open_windows_keep_the_last_label_strictly_before_the_next_boundary() {
    let windows = example()["arms"][ARMS[0]]["windows"].clone();
    let horizon = windows["label_horizon_seconds"].as_u64().unwrap();
    for (earlier, boundary) in [
        ("search", "validation/start_utc_s"),
        ("validation", "holdout/start_utc_s"),
    ] {
        let last_label = windows[earlier]["end_utc_s"].as_u64().unwrap() - 1 + horizon;
        blocked(both(&format!("windows/{boundary}"), json!(last_label)));
        matched(both(&format!("windows/{boundary}"), json!(last_label + 1)));
    }
    let last = windows["holdout"]["end_utc_s"].as_u64().unwrap() - 1 + horizon;
    blocked(both("windows/holdout_labels_until_utc_s", json!(last)));
    matched(both("windows/holdout_labels_until_utc_s", json!(last + 1)));
    blocked(both("data/use_at_utc_s", json!(500)));
    blocked(both("windows/search/start_utc_s", json!(299)));
    let outside = json!({
        "search":{"start_utc_s":1100,"end_utc_s":1110},
        "validation":{"start_utc_s":1130,"end_utc_s":1140},
        "holdout":{"start_utc_s":1160,"end_utc_s":1170},
        "label_horizon_seconds":10,"holdout_labels_until_utc_s":1180
    });
    blocked(both("windows", outside));
}

#[test]
fn mismatched_budget_and_equal_but_disallowed_limits_are_blocked() {
    for field in ["max_attempts", "max_retries", "max_cpu_seconds"] {
        let mut plan = example();
        let budget = &mut plan["arms"]["alphalab"]["budget"];
        budget[field] = json!(budget[field].as_u64().unwrap() + 1);
        blocked(plan);
    }
    for field in ["max_model_calls", "max_paid_micro_usd"] {
        blocked(both(&format!("budget/{field}"), json!(1)));
    }
    let attempts = example()["arms"][ARMS[0]]["budget"]["max_attempts"].clone();
    blocked(both("budget/max_retries", attempts));
}

#[test]
fn unknown_root_and_nested_fields_are_cli_errors_without_receipts() {
    for pointer in ["", "/arms/alphalab/budget"] {
        let mut plan = example();
        plan.pointer_mut(pointer).unwrap()["execution_approved"] = json!(true);
        let result = invoke(&serde_json::to_vec(&plan).unwrap(), true);
        assert_eq!(result.status.code(), Some(2));
        assert!(result.stdout.is_empty());
    }
}
