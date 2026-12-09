//! Independent CLI tests using only synthetic bytes and temporary files.
//! Required cells define coverage; observed records never reduce that denominator.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const SOURCE: &str = "SYNTHETIC_ASOF_TEST";

fn key(instrument: &str) -> Value {
    json!({"instrument":instrument,"field":"net_income","period_end_utc_s":100})
}
fn record(revision: u64, published: Option<u64>, received: Option<u64>, value: f64) -> Value {
    json!({"key":key("SYNTHETIC_A"),"revision":revision,
        "published_at_utc_s":published,"received_at_utc_s":received,
        "state":"value","value":value})
}
fn snapshot(records: Vec<Value>) -> Vec<u8> {
    serde_json::to_vec(
        &json!({"schema_version":1,"mode":"synthetic_asof","source_id":SOURCE,"records":records}),
    )
    .unwrap()
}
fn query(bytes: &[u8], required: Vec<Value>, cutoff: u64) -> Value {
    json!({"schema_version":1,"mode":"synthetic_asof","source_id":SOURCE,
        "snapshot_sha256":format!("{:x}",Sha256::digest(bytes)),
        "cutoff_utc_s":cutoff,"required":required})
}
fn invoke(bytes: &[u8], query: &Value) -> Output {
    invoke_raw(bytes, &serde_json::to_vec(query).unwrap())
}
fn invoke_raw(bytes: &[u8], query_bytes: &[u8]) -> Output {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("snapshot.json");
    fs::write(&file, bytes).unwrap();
    fs::set_permissions(&file, fs::Permissions::from_mode(0o600)).unwrap();
    // Opening this path as a Store would fail. The as-of command must ignore it.
    let state = dir.path().join("state-must-not-open");
    fs::write(&state, b"SYNTHETIC preservation sentinel").unwrap();
    let mut child = Command::new(BIN)
        .current_dir(dir.path())
        .arg("--state")
        .arg(&state)
        .arg("research-asof")
        .arg("--snapshot")
        .arg(&file)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(query_bytes).unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(fs::read(&file).unwrap(), bytes, "snapshot bytes changed");
    assert_eq!(
        fs::read(&state).unwrap(),
        b"SYNTHETIC preservation sentinel"
    );
    assert_eq!(
        fs::read_dir(dir.path()).unwrap().count(),
        2,
        "as-of created runtime state"
    );
    output
}
fn evaluate(bytes: &[u8], query: &Value) -> Value {
    let output = invoke(bytes, query);
    assert_eq!(
        output.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}
fn reason(result: &Value, item: usize, expected: &str) {
    assert_eq!(result["decisions"][item]["reason"], expected);
}
fn blocked(result: &Value, expected: &str) {
    assert_eq!(result["status"], "blocked");
    assert!(
        result["panel"].is_null(),
        "blocked results must not expose a partial panel"
    );
    reason(result, 0, expected);
}
fn invalid(bytes: &[u8], query: &Value) {
    assert_eq!(invoke(bytes, query).status.code(), Some(2));
}

#[test]
fn example_raw_digest_delayed_revision_and_delisted_required_cell() {
    let bytes = include_bytes!("../examples/research/asof/snapshot.synthetic.json");
    let mut q: Value = serde_json::from_slice(include_bytes!(
        "../examples/research/asof/query.synthetic.json"
    ))
    .unwrap();
    assert_eq!(q["snapshot_sha256"], format!("{:x}", Sha256::digest(bytes)));
    let result = evaluate(bytes, &q);
    assert_eq!(result["status"], "ready");
    assert_eq!(result["panel"].as_array().unwrap().len(), 2);
    assert_eq!(result["panel"][0]["revision"], 1);
    assert_eq!(result["panel"][0]["value"].as_f64(), Some(100.0));
    assert_eq!(
        result["panel"][1]["key"]["instrument"],
        "SYNTHETIC_DELISTED_200"
    );
    assert_eq!(result["panel"][1]["value"].as_f64(), Some(-50.0));
    q["cutoff_utc_s"] = json!(350);
    let later = evaluate(bytes, &q);
    assert_eq!(later["panel"][0]["revision"], 2);
    assert_eq!(later["panel"][0]["value"].as_f64(), Some(120.0));
    q["required"].as_array_mut().unwrap().reverse();
    let reversed = evaluate(bytes, &q);
    for (row, requested) in reversed["panel"]
        .as_array()
        .unwrap()
        .iter()
        .zip(q["required"].as_array().unwrap())
    {
        assert_eq!(row["key"], *requested);
    }
}

#[test]
fn both_clocks_must_be_visible_and_cutoff_is_inclusive() {
    let bytes = snapshot(vec![
        record(1, Some(150), Some(160), 10.0),
        record(2, Some(200), Some(301), 20.0),
        record(3, Some(301), Some(200), 30.0),
    ]);
    let mut q = query(&bytes, vec![key("SYNTHETIC_A")], 300);
    assert_eq!(evaluate(&bytes, &q)["panel"][0]["revision"], 1);
    q["cutoff_utc_s"] = json!(301);
    let result = evaluate(&bytes, &q);
    assert_eq!(result["panel"][0]["revision"], 3);
    assert_eq!(result["panel"][0]["published_at_utc_s"], 301);
    assert_eq!(result["panel"][0]["received_at_utc_s"], 200);
}

#[test]
fn highest_visible_revision_wins_over_file_order_and_latest_clock() {
    let records = vec![
        record(9, Some(150), Some(160), 90.0),
        record(2, Some(290), Some(299), 20.0),
    ];
    for records in [records.clone(), records.into_iter().rev().collect()] {
        let bytes = snapshot(records);
        let result = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
        assert_eq!(result["status"], "ready");
        assert_eq!(result["panel"][0]["revision"], 9);
        assert_eq!(result["panel"][0]["value"], 90.0);
    }
}

#[test]
fn missing_and_future_only_cells_block_without_partial_panel() {
    for records in [vec![], vec![record(1, Some(301), Some(302), 1.0)]] {
        let bytes = snapshot(records);
        blocked(
            &evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300)),
            "no_visible_revision",
        );
    }
}

#[test]
fn required_order_and_missing_delisted_cells_keep_the_independent_denominator() {
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0)]);
    let required = vec![
        key("SYNTHETIC_DELISTED"),
        key("SYNTHETIC_A"),
        key("SYNTHETIC_NEVER_OBSERVED"),
    ];
    let result = evaluate(&bytes, &query(&bytes, required.clone(), 300));
    assert_eq!(result["status"], "blocked");
    assert!(result["panel"].is_null());
    let decisions = result["decisions"].as_array().unwrap();
    assert_eq!(
        decisions.len(),
        3,
        "do not reduce required coverage to observed records"
    );
    for (decision, requested) in decisions.iter().zip(required) {
        assert_eq!(decision["key"], requested);
    }
    reason(&result, 0, "no_visible_revision");
    reason(&result, 1, "selected");
    reason(&result, 2, "no_visible_revision");
}

#[test]
fn unknown_clocks_at_or_above_selected_revision_block() {
    for revision in [1, 2] {
        for (published, received) in [(None, Some(200)), (Some(200), None), (None, None)] {
            let bytes = snapshot(vec![
                record(1, Some(150), Some(160), 10.0),
                record(revision, published, received, 20.0),
            ]);
            blocked(
                &evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300)),
                "unknown_clock",
            );
        }
    }
}

#[test]
fn unknown_clock_without_any_visible_revision_blocks() {
    let bytes = snapshot(vec![record(1, None, Some(200), 1.0)]);
    blocked(
        &evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300)),
        "unknown_clock",
    );
}

#[test]
fn known_future_clock_excludes_unknown_other_clock_and_old_unknown_does_not_override() {
    let bytes = snapshot(vec![
        record(1, None, Some(150), 10.0),
        record(2, Some(200), Some(200), 20.0),
        record(3, Some(301), None, 30.0),
        record(4, None, Some(301), 40.0),
    ]);
    let result = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    assert_eq!(result["status"], "ready");
    assert_eq!(result["panel"][0]["revision"], 2);
}

#[test]
fn identical_complete_duplicates_fold_but_any_same_revision_difference_blocks() {
    let item = record(1, Some(150), Some(160), 0.0);
    let bytes = snapshot(vec![item.clone(), item.clone()]);
    let result = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    assert_eq!(result["status"], "ready");
    assert_eq!(result["panel"].as_array().unwrap().len(), 1);
    assert_eq!(result["panel"][0]["value"], 0.0);
    for (field, value) in [
        ("value", json!(1)),
        ("published_at_utc_s", json!(151)),
        ("received_at_utc_s", json!(161)),
    ] {
        let mut different = item.clone();
        different[field] = value;
        let bytes = snapshot(vec![item.clone(), different]);
        blocked(
            &evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300)),
            "conflicting_revision",
        );
    }
}

#[test]
fn lower_revision_conflict_does_not_override_a_higher_visible_revision() {
    let bytes = snapshot(vec![
        record(1, Some(150), Some(160), 1.0),
        record(1, Some(150), Some(160), 2.0),
        record(2, Some(200), Some(210), 3.0),
    ]);
    let result = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    assert_eq!(result["status"], "ready");
    assert_eq!(result["panel"][0]["revision"], 2);
}

#[test]
fn visible_withdrawal_blocks_without_fallback_and_future_withdrawal_is_excluded() {
    let mut withdrawal = record(2, Some(200), Some(250), 0.0);
    withdrawal["state"] = json!("withdrawn");
    withdrawal["value"] = Value::Null;
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0), withdrawal]);
    blocked(
        &evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300)),
        "withdrawn",
    );
    let earlier = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 249));
    assert_eq!(earlier["status"], "ready");
    assert_eq!(earlier["panel"][0]["revision"], 1);
}

#[test]
fn unrequested_unknown_or_conflicting_cells_do_not_change_requested_coverage() {
    let mut other = record(9, None, None, 90.0);
    other["key"] = key("SYNTHETIC_OTHER");
    let bytes = snapshot(vec![other, record(1, Some(150), Some(160), 10.0)]);
    let result = evaluate(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    assert_eq!(result["status"], "ready");
    assert_eq!(result["decisions"].as_array().unwrap().len(), 1);
}

#[test]
fn digest_binds_raw_snapshot_bytes_and_source_namespace() {
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0)]);
    let q = query(&bytes, vec![key("SYNTHETIC_A")], 300);
    let mut changed = bytes.clone();
    changed.push(b'\n');
    invalid(&changed, &q);
    let mut bad = q.clone();
    bad["snapshot_sha256"] = json!("0".repeat(64));
    invalid(&bytes, &bad);
    bad["snapshot_sha256"] = json!("A".repeat(64));
    invalid(&bytes, &bad);
    let mut other = q;
    other["source_id"] = json!("ANOTHER_SOURCE");
    invalid(&bytes, &other);
}

#[test]
fn strict_query_fields_types_names_and_clocks_reject_invalid_input() {
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0)]);
    let original = query(&bytes, vec![key("SYNTHETIC_A")], 300);
    for (name, value) in [
        ("status", json!("ready")),
        ("metrics", json!({})),
        ("upstream", json!("https://example.invalid")),
    ] {
        let mut q = original.clone();
        q[name] = value;
        invalid(&bytes, &q);
    }
    for cutoff in [
        json!(-1),
        json!(300.5),
        json!(253402300800_u64),
        json!("300"),
        Value::Null,
    ] {
        let mut q = original.clone();
        q["cutoff_utc_s"] = cutoff;
        invalid(&bytes, &q);
    }
    for bad_name in ["", "space name", "../file", "证券", &"a".repeat(129)] {
        let mut q = original.clone();
        q["required"][0]["instrument"] = json!(bad_name);
        invalid(&bytes, &q);
    }
    let mut q = original.clone();
    q["required"][0]["period_end_utc_s"] = json!(301);
    invalid(&bytes, &q);
    let mut q = original;
    q["mode"] = json!("real");
    invalid(&bytes, &q);
}

#[test]
fn strict_snapshot_record_state_and_realized_fact_clocks_reject_invalid_input() {
    let base = record(1, Some(150), Some(160), 10.0);
    for (field, value) in [
        ("revision", json!(0)),
        ("revision", json!(1.5)),
        ("state", json!("approved")),
        ("value", Value::Null),
        ("published_at_utc_s", json!(99)),
        ("received_at_utc_s", json!(99)),
        ("received_at_utc_s", json!(253402300800_u64)),
        ("validated", json!(true)),
    ] {
        let mut item = base.clone();
        item[field] = value;
        let bytes = snapshot(vec![item]);
        invalid(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    }
    let mut item = base;
    item["state"] = json!("withdrawn");
    let bytes = snapshot(vec![item]);
    invalid(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
    let bytes = b"not-json";
    invalid(bytes, &query(bytes, vec![key("SYNTHETIC_A")], 300));
}

#[test]
fn positional_arrays_cannot_substitute_for_named_objects() {
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0)]);
    let mut q = query(&bytes, vec![key("SYNTHETIC_A")], 300);
    q["required"][0] = json!(["SYNTHETIC_A", "net_income", 100]);
    invalid(&bytes, &q);
    let mut item = record(1, Some(150), Some(160), 10.0);
    item["key"] = json!(["SYNTHETIC_A", "net_income", 100]);
    let bytes = snapshot(vec![item]);
    invalid(&bytes, &query(&bytes, vec![key("SYNTHETIC_A")], 300));
}

#[test]
fn duplicate_object_fields_are_rejected_in_raw_query_and_bound_snapshot_bytes() {
    let bytes = snapshot(vec![record(1, Some(150), Some(160), 10.0)]);
    let q = query(&bytes, vec![key("SYNTHETIC_A")], 300);
    let encoded = serde_json::to_string(&q).unwrap();
    for (field, replacement) in [
        (
            "\"schema_version\":1",
            "\"schema_version\":1,\"schema_version\":1",
        ),
        (
            "\"instrument\":\"SYNTHETIC_A\"",
            "\"instrument\":\"SYNTHETIC_A\",\"instrument\":\"SYNTHETIC_A\"",
        ),
    ] {
        assert!(encoded.contains(field));
        let duplicate = encoded.replacen(field, replacement, 1);
        assert_eq!(
            invoke_raw(&bytes, duplicate.as_bytes()).status.code(),
            Some(2)
        );
    }
    let encoded = String::from_utf8(bytes).unwrap();
    for (field, replacement) in [
        (
            "\"schema_version\":1",
            "\"schema_version\":1,\"schema_version\":1",
        ),
        ("\"revision\":1", "\"revision\":1,\"revision\":2"),
    ] {
        assert!(encoded.contains(field));
        let duplicate = encoded.replacen(field, replacement, 1).into_bytes();
        // Hash the duplicated bytes themselves: rejection must not be a digest mismatch.
        invalid(
            &duplicate,
            &query(&duplicate, vec![key("SYNTHETIC_A")], 300),
        );
    }
}
