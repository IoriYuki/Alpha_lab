//! Read-only declaration matching, not authorization or a completed baseline study.
use crate::{asof::source_admission, policy};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const MAX_TIME: u64 = 253_402_300_799;
const RD_AGENT: &str = "484776c211e4fbbeef03e0ec00d6bbee7362a4f4";
const QLIB: &str = "2fb9380b342556ddb50a4b24e4fe8655d548b2b8";
const DOCKER: &[u8] = include_bytes!("../third_party/rdagent/qlib.Dockerfile");
const QUERY: &[u8] = include_bytes!("../examples/research/universe/query.synthetic.json");
const ROSTER: &[u8] = include_bytes!("../examples/research/universe/roster.synthetic.json");
const SNAPSHOT: &[u8] = include_bytes!("../examples/research/asof/snapshot.synthetic.json");
const HISTORY: &[u8] =
    include_bytes!("../examples/research/source-admission/historical-membership.synthetic.json");

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Comparison {
    FixedResource,
    FixedAttempts,
}
#[derive(Clone, Copy, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Denominator {
    CpuSeconds,
    Attempts,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    schema_version: u8,
    mode: String,
    comparison_mode: Option<Comparison>,
    primary_denominator: Option<Denominator>,
    arms: Option<Arms>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arms {
    unmodified_rdagent: Option<Arm>,
    alphalab: Option<Arm>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arm {
    data: Option<Data>,
    engine: Option<Engine>,
    windows: Option<Windows>,
    budget: Option<Budget>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Data {
    snapshot_sha256: Option<String>,
    roster_sha256: Option<String>,
    cutoff_utc_s: Option<u64>,
    use_at_utc_s: Option<u64>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Engine {
    rdagent_commit: Option<String>,
    qlib_commit: Option<String>,
    dockerfile_sha256: Option<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Window {
    start_utc_s: Option<u64>,
    end_utc_s: Option<u64>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Windows {
    search: Option<Window>,
    validation: Option<Window>,
    holdout: Option<Window>,
    label_horizon_seconds: Option<u64>,
    holdout_labels_until_utc_s: Option<u64>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Budget {
    max_attempts: Option<u64>,
    max_retries: Option<u64>,
    max_cpu_seconds: Option<u64>,
    max_wall_seconds: Option<u64>,
    max_model_calls: Option<u64>,
    max_paid_micro_usd: Option<u64>,
}

fn record(checks: &mut Vec<Value>, field: &str, pass: bool, reason: &str) {
    checks.push(
        json!({"field":field,"status":if pass {"pass"}else{"blocked"},
        "reason":if pass {None}else{Some(reason)}}),
    );
}
fn required<T>(value: Option<T>, field: &str, checks: &mut Vec<Value>) -> Option<T> {
    if value.is_none() {
        record(checks, field, false, "missing_declaration");
    }
    value
}
fn number(
    value: Option<u64>,
    field: &str,
    max: u64,
    checks: &mut Vec<Value>,
) -> Result<Option<u64>> {
    ensure!(
        value.is_none_or(|value| value <= max),
        "out-of-range declaration: {field}"
    );
    Ok(required(value, field, checks))
}
fn pin(value: Option<&str>, field: &str, expected: &str, checks: &mut Vec<Value>) -> Result<bool> {
    let Some(value) = required(value, field, checks) else {
        return Ok(false);
    };
    ensure!(
        value.len() == expected.len()
            && value
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid source digest: {field}"
    );
    record(checks, field, value == expected, "source_pin_mismatch");
    Ok(value == expected)
}
fn all_pass(checks: &[Value]) -> bool {
    checks.iter().all(|check| check["status"] == "pass")
}
fn no_arrays(value: &Value) -> bool {
    match value {
        Value::Array(_) => false,
        Value::Object(map) => map.values().all(no_arrays),
        _ => true,
    }
}

fn differing_fields(
    left: &Value,
    right: &Value,
    prefix: &str,
    reason: &str,
    checks: &mut Vec<Value>,
) {
    if left == right {
        return;
    }
    if let (Some(left), Some(right)) = (left.as_object(), right.as_object()) {
        for (key, value) in left {
            differing_fields(
                value,
                &right[key],
                &format!("{prefix}/{key}"),
                reason,
                checks,
            );
        }
    } else {
        record(checks, prefix, false, reason);
    }
}

fn data(value: &Data, prefix: &str, checks: &mut Vec<Value>) -> Result<Option<Value>> {
    let snapshot_ok = pin(
        value.snapshot_sha256.as_deref(),
        &format!("{prefix}/snapshot_sha256"),
        &policy::hash(SNAPSHOT),
        checks,
    )?;
    let roster_ok = pin(
        value.roster_sha256.as_deref(),
        &format!("{prefix}/roster_sha256"),
        &policy::hash(ROSTER),
        checks,
    )?;
    let cutoff = number(
        value.cutoff_utc_s,
        &format!("{prefix}/cutoff_utc_s"),
        MAX_TIME,
        checks,
    )?;
    let use_at = number(
        value.use_at_utc_s,
        &format!("{prefix}/use_at_utc_s"),
        MAX_TIME,
        checks,
    )?;
    let (Some(cutoff), Some(use_at)) = (cutoff, use_at) else {
        return Ok(None);
    };
    record(
        checks,
        &format!("{prefix}/use_at_utc_s"),
        use_at >= cutoff,
        "use_time_before_cutoff",
    );
    if !snapshot_ok || !roster_ok || use_at < cutoff {
        return Ok(None);
    }
    let mut query: Value = serde_json::from_slice(QUERY)?;
    query["cutoff_utc_s"] = json!(cutoff);
    let admitted = source_admission::evaluate(
        policy::canonical(&query).as_bytes(),
        ROSTER,
        SNAPSHOT,
        use_at,
    )?;
    for gate in admitted["gates"]
        .as_array()
        .context("missing admission gates")?
    {
        record(
            checks,
            &format!(
                "{prefix}/source_admission/{}",
                gate["id"].as_str().context("invalid admission gate")?
            ),
            gate["status"] == "pass",
            gate["reason"]
                .as_str()
                .unwrap_or("source_admission_blocked"),
        );
    }
    Ok(Some(
        json!({"status":admitted["status"],"query_sha256":admitted["inputs"]["query_sha256"],
        "panel_sha256":admitted["panel_sha256"]}),
    ))
}

fn window(
    value: Option<&Window>,
    prefix: &str,
    checks: &mut Vec<Value>,
) -> Result<Option<(u64, u64)>> {
    let Some(value) = required(value, prefix, checks) else {
        return Ok(None);
    };
    let start = number(
        value.start_utc_s,
        &format!("{prefix}/start_utc_s"),
        MAX_TIME,
        checks,
    )?;
    let end = number(
        value.end_utc_s,
        &format!("{prefix}/end_utc_s"),
        MAX_TIME,
        checks,
    )?;
    let (Some(start), Some(end)) = (start, end) else {
        return Ok(None);
    };
    record(checks, prefix, start < end, "invalid_window");
    Ok((start < end).then_some((start, end)))
}
fn windows(
    value: &Windows,
    prefix: &str,
    cutoff: Option<u64>,
    checks: &mut Vec<Value>,
) -> Result<()> {
    let stages = [
        window(value.search.as_ref(), &format!("{prefix}/search"), checks)?,
        window(
            value.validation.as_ref(),
            &format!("{prefix}/validation"),
            checks,
        )?,
        window(value.holdout.as_ref(), &format!("{prefix}/holdout"), checks)?,
    ];
    let history: Value = serde_json::from_slice(HISTORY)?;
    let from = history["effective_from_utc_s"]
        .as_u64()
        .context("invalid historical bound")?;
    let until = history["effective_until_utc_s"]
        .as_u64()
        .context("invalid historical bound")?;
    for (stage, name) in stages.iter().zip(["search", "validation", "holdout"]) {
        if let Some((start, end)) = stage {
            record(
                checks,
                &format!("{prefix}/{name}/historical_bounds"),
                *start >= from && *end <= until,
                "window_outside_historical_coverage",
            );
        }
    }
    if let (Some(cutoff), Some((start, _))) = (cutoff, stages[0]) {
        record(
            checks,
            &format!("{prefix}/panel_cutoff_before_search"),
            cutoff <= start,
            "panel_cutoff_after_first_decision",
        );
    }
    let horizon = number(
        value.label_horizon_seconds,
        &format!("{prefix}/label_horizon_seconds"),
        MAX_TIME,
        checks,
    )?;
    let until = number(
        value.holdout_labels_until_utc_s,
        &format!("{prefix}/holdout_labels_until_utc_s"),
        MAX_TIME,
        checks,
    )?;
    if let Some(horizon) = horizon {
        record(
            checks,
            &format!("{prefix}/label_horizon_seconds"),
            horizon > 0,
            "invalid_label_horizon",
        );
        for (index, name) in ["search", "validation", "holdout"].into_iter().enumerate() {
            let next = if index < 2 {
                stages[index + 1].map(|stage| stage.0)
            } else {
                until
            };
            if let (Some((_, end)), Some(next)) = (stages[index], next) {
                // A half-open integer decision range ends at end-1. No label may
                // touch the next stage, or the exclusive final label boundary.
                let last_label = end
                    .checked_sub(1)
                    .and_then(|last| last.checked_add(horizon));
                record(
                    checks,
                    &format!("{prefix}/{name}/label_boundary"),
                    last_label.is_some_and(|last| last < next),
                    "label_crosses_boundary",
                );
            }
        }
    }
    Ok(())
}
fn budget(value: &Budget, prefix: &str, checks: &mut Vec<Value>) -> Result<()> {
    for (field, value, limit, positive) in [
        ("max_attempts", value.max_attempts, 100_000, true),
        ("max_retries", value.max_retries, 100_000, false),
        ("max_cpu_seconds", value.max_cpu_seconds, 31_536_000, true),
        ("max_wall_seconds", value.max_wall_seconds, 31_536_000, true),
        (
            "max_model_calls",
            value.max_model_calls,
            1_000_000_000,
            false,
        ),
        (
            "max_paid_micro_usd",
            value.max_paid_micro_usd,
            9_007_199_254_740_991,
            false,
        ),
    ] {
        if let Some(value) = number(value, &format!("{prefix}/{field}"), limit, checks)? {
            let (pass, reason) = match field {
                "max_model_calls" => (value == 0, "model_calls_disabled"),
                "max_paid_micro_usd" => (value == 0, "paid_cost_disabled"),
                _ => (!positive || value > 0, "invalid_budget"),
            };
            record(checks, &format!("{prefix}/{field}"), pass, reason);
        }
    }
    if let (Some(attempts), Some(retries)) = (value.max_attempts, value.max_retries) {
        record(
            checks,
            &format!("{prefix}/retry_within_attempts"),
            retries < attempts,
            "retry_limit_invalid",
        );
    }
    Ok(())
}

/// Validate only the bounded submitted declarations and one bundled admission case.
pub fn evaluate(raw: &[u8]) -> Result<Value> {
    ensure!(raw.len() <= 65_536, "baseline plan exceeds 64 KiB");
    // Typed deserialization rejects unknown and duplicate fields. The separate
    // structural check prevents serde's positional-array representation of structs.
    let plan: Plan = serde_json::from_slice(raw).context("invalid baseline plan schema")?;
    let original: Value = serde_json::from_slice(raw)?;
    ensure!(
        original.is_object() && no_arrays(&original),
        "baseline plan requires named objects"
    );
    ensure!(
        plan.schema_version == 1 && plan.mode == "synthetic_baseline_plan",
        "invalid baseline plan version or mode"
    );
    ensure!(
        policy::hash(DOCKER) == "bbfc738c531baa86ee85924b5a6c6e403e0efc7fe416b835a96fca2aa5e3f54f"
            && std::str::from_utf8(DOCKER)?.contains(&format!("git reset {QLIB} --hard")),
        "retained Dockerfile pin drift"
    );
    let mut checks = Vec::new();
    let comparison = required(plan.comparison_mode, "/comparison_mode", &mut checks);
    let denominator = required(
        plan.primary_denominator,
        "/primary_denominator",
        &mut checks,
    );
    if let (Some(mode), Some(actual)) = (comparison, denominator) {
        let expected = match mode {
            Comparison::FixedResource => Denominator::CpuSeconds,
            Comparison::FixedAttempts => Denominator::Attempts,
        };
        record(
            &mut checks,
            "/primary_denominator",
            actual == expected,
            "primary_denominator_mismatch",
        );
    }
    let arms = plan.arms.as_ref();
    let named = [
        (
            "unmodified_rdagent",
            arms.and_then(|arms| arms.unmodified_rdagent.as_ref()),
        ),
        ("alphalab", arms.and_then(|arms| arms.alphalab.as_ref())),
    ];
    let mut admissions = serde_json::Map::new();
    let mut valid_sections = [[false; 4]; 2];
    for (index, (name, arm)) in named.into_iter().enumerate() {
        let prefix = format!("/arms/{name}");
        admissions.insert(name.into(), Value::Null);
        let Some(arm) = required(arm, &prefix, &mut checks) else {
            continue;
        };
        let start = checks.len();
        if let Some(value) = required(arm.data.as_ref(), &format!("{prefix}/data"), &mut checks) {
            admissions.insert(
                name.into(),
                data(value, &format!("{prefix}/data"), &mut checks)?.unwrap_or(Value::Null),
            );
        }
        valid_sections[index][0] = all_pass(&checks[start..]);
        let start = checks.len();
        if let Some(value) = required(
            arm.engine.as_ref(),
            &format!("{prefix}/engine"),
            &mut checks,
        ) {
            for (field, value, expected) in [
                ("rdagent_commit", value.rdagent_commit.as_deref(), RD_AGENT),
                ("qlib_commit", value.qlib_commit.as_deref(), QLIB),
                (
                    "dockerfile_sha256",
                    value.dockerfile_sha256.as_deref(),
                    "bbfc738c531baa86ee85924b5a6c6e403e0efc7fe416b835a96fca2aa5e3f54f",
                ),
            ] {
                pin(
                    value,
                    &format!("{prefix}/engine/{field}"),
                    expected,
                    &mut checks,
                )?;
            }
        }
        valid_sections[index][1] = all_pass(&checks[start..]);
        let start = checks.len();
        if let Some(value) = required(
            arm.windows.as_ref(),
            &format!("{prefix}/windows"),
            &mut checks,
        ) {
            windows(
                value,
                &format!("{prefix}/windows"),
                arm.data.as_ref().and_then(|data| data.cutoff_utc_s),
                &mut checks,
            )?;
        }
        valid_sections[index][2] = all_pass(&checks[start..]);
        let start = checks.len();
        if let Some(value) = required(
            arm.budget.as_ref(),
            &format!("{prefix}/budget"),
            &mut checks,
        ) {
            budget(value, &format!("{prefix}/budget"), &mut checks)?;
        }
        valid_sections[index][3] = all_pass(&checks[start..]);
    }
    for (index, section) in ["data", "engine", "windows", "budget"]
        .into_iter()
        .enumerate()
    {
        let complete = valid_sections[0][index] && valid_sections[1][index];
        let same = original["arms"]["unmodified_rdagent"][section]
            == original["arms"]["alphalab"][section];
        record(
            &mut checks,
            &format!("/comparison/{section}"),
            complete && same,
            if complete {
                match section {
                    "data" => "arms_data_mismatch",
                    "engine" => "arms_engine_mismatch",
                    "windows" => "arms_windows_mismatch",
                    _ => "arms_budget_mismatch",
                }
            } else {
                "comparison_incomplete"
            },
        );
        if complete && !same {
            differing_fields(
                &original["arms"]["unmodified_rdagent"][section],
                &original["arms"]["alphalab"][section],
                &format!("/comparison/{section}"),
                "arms_value_mismatch",
                &mut checks,
            );
        }
    }
    Ok(json!({
        "schema_version":1,"scope":"synthetic_baseline_plan_check","policy_version":"synthetic-baseline-plan-v1",
        "status":if all_pass(&checks){"matched"}else{"blocked"},
        "input_sha256":policy::hash(raw),"plan_sha256":policy::digest(&original),
        "comparison_mode":plan.comparison_mode,"primary_denominator":plan.primary_denominator,
        "checks":checks,"admissions":admissions,
        "source_hashes":{"universe_query_sha256":policy::hash(QUERY),"snapshot_sha256":policy::hash(SNAPSHOT),
            "roster_sha256":policy::hash(ROSTER),"rdagent_dockerfile_sha256":policy::hash(DOCKER),
            "rights_evidence_sha256":policy::hash(include_bytes!("../examples/research/source-admission/rights.synthetic.json")),
            "historical_membership_evidence_sha256":policy::hash(HISTORY)},
        "limitations":[
            "Matching covers submitted declarations and one bundled synthetic admission case, not complete data or return labels for every window.",
            "Arm names and retained source pins do not verify an unmodified runtime, dependency lock, image compatibility or an executed comparison.",
            "fixed_attempts declares a target within common safety caps; this check does not prove that target was reached.",
            "No budget is approved, no market holdout is sealed, and no execution or adoption is authorized."
        ],
        "synthetic_only":true,"controlled_study_executed":false,"market_holdout_sealed":false,
        "research_validated":false,"deployment_permitted":false
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    const SAMPLE: &[u8] = include_bytes!("../examples/research/baseline/plan.synthetic.json");
    fn sample() -> Value {
        serde_json::from_slice(SAMPLE).unwrap()
    }
    fn check(value: &Value) -> Value {
        evaluate(&serde_json::to_vec(value).unwrap()).unwrap()
    }
    #[test]
    fn matched_modes_bind_original_input_and_never_authorize_execution() {
        let receipt = evaluate(SAMPLE).unwrap();
        assert_eq!(receipt["status"], "matched");
        assert_eq!(receipt["input_sha256"], policy::hash(SAMPLE));
        assert_eq!(receipt["plan_sha256"], policy::digest(&sample()));
        let mut other = sample();
        other["comparison_mode"] = json!("fixed_attempts");
        other["primary_denominator"] = json!("attempts");
        assert_eq!(check(&other)["status"], "matched");
        for field in [
            "controlled_study_executed",
            "market_holdout_sealed",
            "research_validated",
            "deployment_permitted",
        ] {
            assert_eq!(receipt[field], false);
        }
    }
    #[test]
    fn equal_missing_wrong_or_zero_declarations_are_not_matches() {
        for pointer in [
            "/data/snapshot_sha256",
            "/engine/qlib_commit",
            "/windows/label_horizon_seconds",
            "/budget/max_attempts",
        ] {
            let mut value = sample();
            for name in ["unmodified_rdagent", "alphalab"] {
                *value
                    .pointer_mut(&format!("/arms/{name}{pointer}"))
                    .unwrap() = Value::Null;
            }
            assert_eq!(check(&value)["status"], "blocked");
        }
        for (field, wrong) in [
            ("snapshot_sha256", json!("0".repeat(64))),
            ("roster_sha256", json!("0".repeat(64))),
        ] {
            let mut value = sample();
            for name in ["unmodified_rdagent", "alphalab"] {
                value["arms"][name]["data"][field] = wrong.clone();
            }
            assert_eq!(check(&value)["status"], "blocked");
        }
        let mut value = sample();
        for name in ["unmodified_rdagent", "alphalab"] {
            value["arms"][name]["engine"]["qlib_commit"] =
                json!("8a165037314818e6d6b93dc165841e5582063a74");
        }
        assert_eq!(check(&value)["status"], "blocked");
    }
    #[test]
    fn labels_budgets_and_expired_admission_block_without_running() {
        for (path, value) in [
            ("/windows/validation/start_utc_s", json!(319)),
            ("/windows/label_horizon_seconds", json!(0)),
            ("/budget/max_retries", json!(3)),
            ("/budget/max_cpu_seconds", json!(0)),
            ("/budget/max_model_calls", json!(1)),
            ("/budget/max_paid_micro_usd", json!(1)),
            ("/data/use_at_utc_s", json!(500)),
        ] {
            let mut plan = sample();
            for name in ["unmodified_rdagent", "alphalab"] {
                *plan.pointer_mut(&format!("/arms/{name}{path}")).unwrap() = value.clone();
            }
            assert_eq!(check(&plan)["status"], "blocked", "{path}");
        }
    }
    #[test]
    fn malformed_duplicate_positional_fractional_and_oversize_requests_fail() {
        for raw in [
            br#"[]"#.as_slice(),
            br#"{"schema_version":1,"schema_version":1,"mode":"synthetic_baseline_plan"}"#,
            br#"{"schema_version":1,"mode":"synthetic_baseline_plan","arms":[]}"#,
        ] {
            assert!(evaluate(raw).is_err());
        }
        for (path, value) in [
            ("/unknown", json!(1)),
            ("/arms/alphalab/budget/max_attempts", json!(1.5)),
            ("/arms/alphalab/budget/max_retries", json!(100001)),
            (
                "/arms/alphalab/windows/search/start_utc_s",
                json!(MAX_TIME + 1),
            ),
        ] {
            let mut plan = sample();
            if path == "/unknown" {
                plan["unknown"] = value;
            } else {
                *plan.pointer_mut(path).unwrap() = value;
            }
            assert!(evaluate(&serde_json::to_vec(&plan).unwrap()).is_err());
        }
        assert!(evaluate(&vec![b' '; 65537]).is_err());
    }

    #[test]
    fn windows_obey_actual_historical_bounds_and_frozen_panel_cutoff() {
        for (field, value, reason) in [
            (
                "/windows/search/start_utc_s",
                249,
                "window_outside_historical_coverage",
            ),
            (
                "/windows/holdout/end_utc_s",
                401,
                "window_outside_historical_coverage",
            ),
            (
                "/data/cutoff_utc_s",
                301,
                "panel_cutoff_after_first_decision",
            ),
        ] {
            let mut plan = sample();
            for name in ["unmodified_rdagent", "alphalab"] {
                *plan.pointer_mut(&format!("/arms/{name}{field}")).unwrap() = json!(value);
                plan["arms"][name]["data"]["use_at_utc_s"] = json!(399);
            }
            let receipt = check(&plan);
            assert_eq!(receipt["status"], "blocked");
            assert!(receipt["checks"]
                .as_array()
                .unwrap()
                .iter()
                .any(|check| check["reason"] == reason));
        }
        let mut plan = sample();
        for name in ["unmodified_rdagent", "alphalab"] {
            plan["arms"][name]["windows"]["holdout"]["end_utc_s"] = json!(400);
            plan["arms"][name]["windows"]["holdout_labels_until_utc_s"] = json!(410);
        }
        assert_eq!(check(&plan)["status"], "matched");
    }

    #[test]
    fn valid_group_mismatch_names_the_exact_leaf() {
        let mut plan = sample();
        plan["arms"]["alphalab"]["budget"]["max_cpu_seconds"] = json!(61);
        let receipt = check(&plan);
        assert_eq!(receipt["status"], "blocked");
        assert!(receipt["checks"]
            .as_array()
            .unwrap()
            .iter()
            .any(
                |check| check["field"] == "/comparison/budget/max_cpu_seconds"
                    && check["reason"] == "arms_value_mismatch"
            ));
    }
}
