//! Independent CLI checks for fixed-universe PIT selection before Qlib execution.
//! Every input is synthetic; blocked paths run with no python3 on PATH.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const QUERY: &[u8] = include_bytes!("../examples/research/pit-ic/query.synthetic.json");
const ROSTER: &[u8] = include_bytes!("../examples/research/pit-ic/roster.synthetic.json");
const SCORES: &[u8] = include_bytes!("../examples/research/pit-ic/scores.synthetic.json");
const PRICES: &[u8] = include_bytes!("../examples/research/pit-ic/prices.synthetic.json");
const DELISTED: &str = "SYNTHETIC_C_DELISTED_AFTER_300";

fn bytes(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap()
}
fn hash(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}
#[derive(Clone)]
struct Input {
    query: Value,
    roster: Value,
    scores: Value,
    prices: Value,
}
struct Raw {
    query: Vec<u8>,
    roster: Vec<u8>,
    scores: Vec<u8>,
    prices: Vec<u8>,
}
impl Input {
    fn example() -> Self {
        Self {
            query: serde_json::from_slice(QUERY).unwrap(),
            roster: serde_json::from_slice(ROSTER).unwrap(),
            scores: serde_json::from_slice(SCORES).unwrap(),
            prices: serde_json::from_slice(PRICES).unwrap(),
        }
    }
    fn raw(&self) -> Raw {
        let roster = bytes(&self.roster);
        let scores = bytes(&self.scores);
        let prices = bytes(&self.prices);
        let mut query = self.query.clone();
        query["roster_sha256"] = json!(hash(&roster));
        query["score_snapshot_sha256"] = json!(hash(&scores));
        query["price_snapshot_sha256"] = json!(hash(&prices));
        Raw {
            query: bytes(&query),
            roster,
            scores,
            prices,
        }
    }
}

fn invoke(input: &Raw, without_python: bool) -> Output {
    let directory = tempfile::tempdir().unwrap();
    let roster = directory.path().join("roster.json");
    let scores = directory.path().join("scores.json");
    let prices = directory.path().join("prices.json");
    for (path, contents) in [
        (&roster, &input.roster),
        (&scores, &input.scores),
        (&prices, &input.prices),
    ] {
        fs::write(path, contents).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let state = directory.path().join("state-must-not-open");
    fs::write(&state, b"PIT-IC SYNTHETIC state preservation sentinel").unwrap();
    let mut command = Command::new(BIN);
    command
        .current_dir(directory.path())
        .arg("--state")
        .arg(&state)
        .arg("research-pit-ic")
        .arg("--roster")
        .arg(&roster)
        .arg("--scores")
        .arg(&scores)
        .arg("--prices")
        .arg(&prices)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if without_python {
        command.env(
            "PATH",
            directory.path().join("no-python-or-other-executable"),
        );
    }
    let mut child = command.spawn().unwrap();
    child.stdin.take().unwrap().write_all(&input.query).unwrap();
    let output = child.wait_with_output().unwrap();
    for (path, contents) in [
        (&roster, &input.roster),
        (&scores, &input.scores),
        (&prices, &input.prices),
    ] {
        assert_eq!(fs::read(path).unwrap(), *contents, "input bytes changed");
    }
    assert_eq!(
        fs::read(state).unwrap(),
        b"PIT-IC SYNTHETIC state preservation sentinel"
    );
    assert_eq!(
        fs::read_dir(directory.path()).unwrap().count(),
        4,
        "CLI created state or changed the input file set"
    );
    output
}
fn receipt(input: &Raw, without_python: bool) -> Value {
    let output = invoke(input, without_python);
    assert_eq!(
        output.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}
fn invalid(input: &Raw) {
    let output = invoke(input, true);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty(), "invalid input emitted a receipt");
}
fn blocked(input: &Input, stage: &str, reason: &str) -> Value {
    let result = receipt(&input.raw(), true);
    assert_eq!(result["status"], "blocked");
    assert!(result.get("calculation").unwrap().is_null());
    assert_eq!(result["block"]["stage"], stage);
    assert_eq!(result["block"]["reason"], reason);
    result
}
fn incomplete_member(input: &Input, stage: &str, instrument: &str, reason: &str) {
    let result = blocked(input, stage, "incomplete_panel");
    let cells = result["block"]["cells"].as_array().unwrap();
    assert!(cells
        .iter()
        .any(|cell| { cell["key"]["instrument"] == instrument && cell["reason"] == reason }));
}
fn computed(input: &Raw) -> Value {
    let result = receipt(input, false);
    assert_eq!(result["status"], "computed");
    assert!(result.get("block").unwrap().is_null());
    let calculation = &result["calculation"];
    assert_eq!(calculation["engine"], "qlib.calc_ic");
    assert_eq!(
        calculation["engine_commit"],
        "8a165037314818e6d6b93dc165841e5582063a74"
    );
    assert_eq!(calculation["synthetic_only"], true);
    assert_eq!(calculation["research_validated"], false);
    assert_eq!(calculation["deployment_permitted"], false);
    assert_eq!(calculation["observation_count"], 3);
    let periods = calculation["periods"].as_array().unwrap();
    assert_eq!(periods.len(), 1);
    assert_eq!(periods[0]["decision_utc_s"], 300);
    assert_eq!(periods[0]["label_end_utc_s"], 400);
    assert_eq!(periods[0]["sample_size"], 3);
    assert!((periods[0]["pearson_ic"].as_f64().unwrap() - (12.0_f64 / 13.0).sqrt()).abs() < 1e-12);
    assert!((periods[0]["rank_ic"].as_f64().unwrap() - 1.0).abs() < 1e-12);
    let panel = &result["worker_input"];
    assert_eq!(panel["mode"], "synthetic_qlib_ic");
    assert_eq!(calculation["input_sha256"], hash(&bytes(panel)));
    let rows = panel["observations"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    for (i, (row, expected_return)) in rows.iter().zip([0.0, 0.01, 0.04]).enumerate() {
        assert_eq!(row["decision_utc_s"], 300);
        assert_eq!(row["label_end_utc_s"], 400);
        assert_eq!(row["score"].as_f64(), Some((i + 1) as f64));
        assert!(row["score_available_utc_s"].as_u64().unwrap() <= 300);
        assert!((row["forward_return"].as_f64().unwrap() - expected_return).abs() < 1e-12);
    }
    assert_eq!(rows[2]["instrument"], DELISTED);
    result
}

#[test]
fn bundled_raw_inputs_compute_known_ic_and_retain_initial_delisted_member() {
    let query: Value = serde_json::from_slice(QUERY).unwrap();
    assert_eq!(query["roster_sha256"], hash(ROSTER));
    assert_eq!(query["score_snapshot_sha256"], hash(SCORES));
    assert_eq!(query["price_snapshot_sha256"], hash(PRICES));
    assert_ne!(query["roster_source_id"], query["score_source_id"]);
    assert_ne!(query["score_source_id"], query["price_source_id"]);
    let roster: Value = serde_json::from_slice(ROSTER).unwrap();
    assert!(roster["effective_until_utc_s"].as_u64().unwrap() < 400);
    computed(&Raw {
        query: QUERY.to_vec(),
        roster: ROSTER.to_vec(),
        scores: SCORES.to_vec(),
        prices: PRICES.to_vec(),
    });
}

#[test]
fn missing_python_is_a_real_negative_control_for_worker_free_blocked_paths() {
    let output = invoke(&Input::example().raw(), true);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr)
        .to_lowercase()
        .contains("python"));
}

#[test]
fn missing_delisted_score_or_exit_price_never_shrinks_the_initial_universe() {
    let mut input = Input::example();
    input.scores["records"]
        .as_array_mut()
        .unwrap()
        .retain(|row| row["key"]["instrument"] != DELISTED);
    incomplete_member(&input, "score", DELISTED, "no_visible_revision");
    let mut input = Input::example();
    input.prices["records"]
        .as_array_mut()
        .unwrap()
        .retain(|row| {
            row["key"]["instrument"] != DELISTED || row["key"]["period_end_utc_s"] != 400
        });
    incomplete_member(&input, "exit", DELISTED, "no_visible_revision");
}

#[test]
fn either_late_score_clock_blocks_even_when_visible_by_evaluation_time() {
    for clock in ["published_at_utc_s", "received_at_utc_s"] {
        let mut input = Input::example();
        input.scores["records"][2][clock] = json!(301);
        incomplete_member(&input, "score", DELISTED, "no_visible_revision");
    }
    let mut input = Input::example();
    input.scores["records"][2]["received_at_utc_s"] = Value::Null;
    incomplete_member(&input, "score", DELISTED, "unknown_clock");
}

#[test]
fn known_late_revisions_keep_old_score_entry_and_exit_values_at_their_own_cutoffs() {
    let mut input = Input::example();
    let mut later = input.scores["records"][2].clone();
    later["revision"] = json!(2);
    later["value"] = json!(-1000);
    later["received_at_utc_s"] = json!(301);
    input.scores["records"].as_array_mut().unwrap().push(later);
    let mut later = input.prices["records"][2].clone();
    later["revision"] = json!(2);
    later["value"] = json!(1000);
    later["received_at_utc_s"] = json!(301);
    input.prices["records"].as_array_mut().unwrap().push(later);
    let mut later = input.prices["records"][5].clone();
    later["revision"] = json!(2);
    later["value"] = json!(1);
    later["received_at_utc_s"] = json!(501);
    input.prices["records"].as_array_mut().unwrap().push(later);
    computed(&input.raw());
}

#[test]
fn entry_requires_exact_decision_and_both_clocks_visible_at_decision() {
    let mut input = Input::example();
    input.prices["records"][2]["key"]["period_end_utc_s"] = json!(299);
    incomplete_member(&input, "entry", DELISTED, "no_visible_revision");
    for clock in ["published_at_utc_s", "received_at_utc_s"] {
        let mut input = Input::example();
        input.prices["records"][2][clock] = json!(301);
        incomplete_member(&input, "entry", DELISTED, "no_visible_revision");
    }
    let mut input = Input::example();
    input.prices["records"][2]["key"]["field"] = json!("close");
    incomplete_member(&input, "entry", DELISTED, "no_visible_revision");
}

#[test]
fn exit_requires_exact_label_end_and_both_clocks_visible_at_evaluation() {
    for wrong_end in [399, 401] {
        let mut input = Input::example();
        input.prices["records"][5]["key"]["period_end_utc_s"] = json!(wrong_end);
        incomplete_member(&input, "exit", DELISTED, "no_visible_revision");
    }
    for clock in ["published_at_utc_s", "received_at_utc_s"] {
        let mut input = Input::example();
        input.prices["records"][5][clock] = json!(501);
        incomplete_member(&input, "exit", DELISTED, "no_visible_revision");
    }
    let mut input = Input::example();
    input.prices["records"][5]["received_at_utc_s"] = Value::Null;
    incomplete_member(&input, "exit", DELISTED, "unknown_clock");
}

#[test]
fn future_or_unknown_roster_cannot_replace_the_historical_members() {
    let mut input = Input::example();
    input.roster["effective_from_utc_s"] = json!(350);
    input.roster["effective_until_utc_s"] = json!(450);
    blocked(&input, "roster", "outside_effective_window");
    let mut input = Input::example();
    input.roster["received_at_utc_s"] = json!(301);
    blocked(&input, "roster", "not_yet_available");
    input.roster["received_at_utc_s"] = Value::Null;
    blocked(&input, "roster", "unknown_clock");
}

#[test]
fn unknown_higher_revision_conflict_and_withdrawal_block_before_python() {
    let mut input = Input::example();
    let mut later = input.scores["records"][2].clone();
    later["revision"] = json!(2);
    later["received_at_utc_s"] = Value::Null;
    input.scores["records"].as_array_mut().unwrap().push(later);
    incomplete_member(&input, "score", DELISTED, "unknown_clock");
    let mut input = Input::example();
    let mut conflict = input.prices["records"][5].clone();
    conflict["value"] = json!(103);
    input.prices["records"]
        .as_array_mut()
        .unwrap()
        .push(conflict);
    incomplete_member(&input, "exit", DELISTED, "conflicting_revision");
    let mut input = Input::example();
    input.prices["records"][5]["state"] = json!("withdrawn");
    input.prices["records"][5]["value"] = Value::Null;
    incomplete_member(&input, "exit", DELISTED, "withdrawn");
}

#[test]
fn nonmember_records_cannot_fill_a_missing_member_or_expand_the_worker_panel() {
    let mut input = Input::example();
    let mut extra = input.scores["records"][2].clone();
    extra["key"]["instrument"] = json!("SYNTHETIC_EXTRA_NONMEMBER");
    input.scores["records"].as_array_mut().unwrap().push(extra);
    for index in [2, 5] {
        let mut extra = input.prices["records"][index].clone();
        extra["key"]["instrument"] = json!("SYNTHETIC_EXTRA_NONMEMBER");
        input.prices["records"].as_array_mut().unwrap().push(extra);
    }
    computed(&input.raw());
    input.scores["records"]
        .as_array_mut()
        .unwrap()
        .retain(|row| row["key"]["instrument"] != DELISTED);
    incomplete_member(&input, "score", DELISTED, "no_visible_revision");
}

#[test]
fn all_three_raw_byte_hashes_and_source_namespaces_are_required() {
    for field in [
        "roster_source_id",
        "score_source_id",
        "price_source_id",
        "universe_id",
    ] {
        let mut input = Input::example();
        input.query[field] = json!("OTHER_NAMESPACE");
        invalid(&input.raw());
    }
    for field in [
        "roster_sha256",
        "score_snapshot_sha256",
        "price_snapshot_sha256",
    ] {
        let mut raw = Input::example().raw();
        let mut query: Value = serde_json::from_slice(&raw.query).unwrap();
        query[field] = json!("0".repeat(64));
        raw.query = bytes(&query);
        invalid(&raw);
    }
    for which in ["roster", "scores", "prices"] {
        let mut raw = Input::example().raw();
        match which {
            "roster" => raw.roster.push(b'\n'),
            "scores" => raw.scores.push(b'\n'),
            _ => raw.prices.push(b'\n'),
        }
        invalid(&raw);
    }
}

#[test]
fn query_cannot_inject_members_returns_or_custom_price_fields() {
    for (field, value) in [
        ("members", json!(["SYNTHETIC_A"])),
        ("required", json!([])),
        ("observations", json!([])),
        ("forward_returns", json!([0, 0.01, 0.04])),
        ("price_field", json!("close")),
        ("command", json!("never executed")),
        ("research_validated", json!(true)),
    ] {
        let mut input = Input::example();
        input.query[field] = value;
        invalid(&input.raw());
    }
}

#[test]
fn strict_named_query_and_ordered_integer_time_contract_reject_invalid_inputs() {
    for (field, value) in [
        ("score_period_end_utc_s", json!(301)),
        ("label_end_utc_s", json!(300)),
        ("label_end_utc_s", json!(299)),
        ("evaluation_utc_s", json!(399)),
        ("decision_utc_s", json!(300.0)),
        ("evaluation_utc_s", json!(253402300800_u64)),
        ("score_period_end_utc_s", json!(-1)),
        ("mode", json!("real")),
    ] {
        let mut input = Input::example();
        input.query[field] = value;
        invalid(&input.raw());
    }
    let mut raw = Input::example().raw();
    raw.query = b"[]".to_vec();
    invalid(&raw);
    let mut raw = Input::example().raw();
    raw.query = String::from_utf8(raw.query)
        .unwrap()
        .replacen(
            "\"schema_version\":1",
            "\"schema_version\":1,\"schema_version\":1",
            1,
        )
        .into_bytes();
    invalid(&raw);
}

#[test]
fn invalid_price_indices_and_unrepresentable_returns_are_blocked_without_worker() {
    for value in [0.0, -1.0] {
        let mut input = Input::example();
        input.prices["records"][2]["value"] = json!(value);
        blocked(&input, "return", "invalid_entry_index");
    }
    let mut input = Input::example();
    input.prices["records"][5]["value"] = json!(-1);
    blocked(&input, "return", "invalid_exit_index");
    let mut input = Input::example();
    input.prices["records"][2]["value"] = json!(1e-308);
    input.prices["records"][5]["value"] = json!(1e308);
    blocked(&input, "return", "unrepresentable_return");
    let mut input = Input::example();
    input.prices["records"][5]["value"] = json!(1e-308);
    blocked(&input, "return", "unrepresentable_return");
}

#[test]
fn explicit_zero_terminal_index_keeps_the_delisted_member_and_negative_one_return() {
    let mut input = Input::example();
    input.prices["records"][5]["value"] = json!(0);
    let result = receipt(&input.raw(), false);
    assert_eq!(result["status"], "computed");
    assert!(result["block"].is_null());
    let rows = result["worker_input"]["observations"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[2]["instrument"], DELISTED);
    assert_eq!(rows[2]["forward_return"].as_f64(), Some(-1.0));
    assert_eq!(result["calculation"]["observation_count"], 3);
    assert_eq!(result["calculation"]["deployment_permitted"], false);
    assert_eq!(result["calculation"]["research_validated"], false);
    assert!(
        (result["calculation"]["periods"][0]["rank_ic"]
            .as_f64()
            .unwrap()
            + 0.5)
            .abs()
            < 1e-12
    );
}
