//! CLI-only synthetic universe tests. The dated roster, never observed data,
//! determines the member set and the member × observation coverage denominator.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const DATA_SOURCE: &str = "SYNTHETIC_DATA_SOURCE";
const ROSTER_SOURCE: &str = "SYNTHETIC_ROSTER_SOURCE";
const UNIVERSE: &str = "SYNTHETIC_UNIVERSE";
fn bytes(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap()
}
fn digest(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}
fn observation(field: &str, period: u64) -> Value {
    json!({"field":field,"period_end_utc_s":period})
}
fn roster(members: Vec<String>) -> Value {
    json!({"schema_version":1,"mode":"synthetic_full_roster","source_id":ROSTER_SOURCE,
        "universe_id":UNIVERSE,"effective_from_utc_s":250,"effective_until_utc_s":400,
        "published_at_utc_s":200,"received_at_utc_s":210,"members":members})
}
fn row(instrument: &str, field: &str, period: u64, value: f64) -> Value {
    json!({"key":{"instrument":instrument,"field":field,"period_end_utc_s":period},
        "revision":1,"published_at_utc_s":220,"received_at_utc_s":230,"state":"value","value":value})
}
fn snapshot(records: Vec<Value>) -> Vec<u8> {
    bytes(
        &json!({"schema_version":1,"mode":"synthetic_asof","source_id":DATA_SOURCE,"records":records}),
    )
}
fn query(roster: &[u8], snapshot: &[u8], observations: Vec<Value>, cutoff: u64) -> Value {
    json!({"schema_version":1,"mode":"synthetic_universe_asof","source_id":DATA_SOURCE,
        "snapshot_sha256":digest(snapshot),"universe_id":UNIVERSE,"roster_source_id":ROSTER_SOURCE,
        "roster_sha256":digest(roster),"cutoff_utc_s":cutoff,"observations":observations})
}
fn invoke(roster: &[u8], snapshot: &[u8], query: &Value) -> Output {
    invoke_raw(roster, snapshot, &bytes(query))
}
fn invoke_raw(roster: &[u8], snapshot: &[u8], query: &[u8]) -> Output {
    let dir = tempfile::tempdir().unwrap();
    let roster_path = dir.path().join("roster.json");
    let snapshot_path = dir.path().join("snapshot.json");
    for (file, content) in [(&roster_path, roster), (&snapshot_path, snapshot)] {
        fs::write(file, content).unwrap();
        fs::set_permissions(file, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let state = dir.path().join("state-must-not-open");
    fs::write(&state, b"SYNTHETIC state preservation sentinel").unwrap();
    let mut child = Command::new(BIN)
        .current_dir(dir.path())
        .arg("--state")
        .arg(&state)
        .arg("research-universe-asof")
        .arg("--roster")
        .arg(&roster_path)
        .arg("--snapshot")
        .arg(&snapshot_path)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(query).unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(
        fs::read(roster_path).unwrap(),
        roster,
        "roster bytes changed"
    );
    assert_eq!(
        fs::read(snapshot_path).unwrap(),
        snapshot,
        "snapshot bytes changed"
    );
    assert_eq!(
        fs::read(state).unwrap(),
        b"SYNTHETIC state preservation sentinel"
    );
    assert_eq!(
        fs::read_dir(dir.path()).unwrap().count(),
        3,
        "command created state"
    );
    output
}
fn evaluate(roster: &[u8], snapshot: &[u8], query: &Value) -> Value {
    let output = invoke(roster, snapshot, query);
    assert_eq!(
        output.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}
fn invalid(roster: &[u8], snapshot: &[u8], query: &Value) {
    assert_eq!(invoke(roster, snapshot, query).status.code(), Some(2));
}
fn unavailable_roster(value: &Value, reason: &str) {
    assert_eq!(value["status"], "blocked");
    assert_eq!(value["roster_status"], reason);
    for name in [
        "member_count",
        "required_count",
        "selected_count",
        "panel",
        "panel_sha256",
    ] {
        assert!(value.get(name).is_some(), "missing output field {name}");
        assert!(value[name].is_null(), "unavailable roster exposed {name}");
    }
    assert_eq!(value["decisions"], json!([]));
}

#[test]
fn bundled_example_has_independent_source_bindings_and_keeps_delisted_member() {
    let r = include_bytes!("../examples/research/universe/roster.synthetic.json");
    let s = include_bytes!("../examples/research/asof/snapshot.synthetic.json");
    let q: Value = serde_json::from_slice(include_bytes!(
        "../examples/research/universe/query.synthetic.json"
    ))
    .unwrap();
    assert_eq!(q["roster_sha256"], digest(r));
    assert_eq!(q["snapshot_sha256"], digest(s));
    assert_ne!(q["source_id"], q["roster_source_id"]);
    let result = evaluate(r, s, &q);
    assert_eq!(result["status"], "ready");
    assert_eq!(result["roster_status"], "eligible");
    assert_eq!(result["member_count"], 2);
    assert_eq!(result["required_count"], 2);
    assert_eq!(result["selected_count"], 2);
    assert_eq!(result["panel"][0]["key"]["instrument"], "SYNTHETIC_ACTIVE");
    assert_eq!(
        result["panel"][0]["revision"], 1,
        "delayed revision is not yet visible"
    );
    assert_eq!(
        result["panel"][1]["key"]["instrument"],
        "SYNTHETIC_DELISTED_200"
    );
    assert_eq!(result["panel"][1]["value"].as_f64(), Some(-50.0));
    assert_eq!(result["panel_sha256"], digest(&bytes(&result["panel"])));
}

#[test]
fn half_open_effective_window_and_advance_publication_are_respected() {
    let r = bytes(&roster(vec!["A".into()]));
    let s = snapshot(vec![row("A", "f", 100, 1.0)]);
    for cutoff in [249, 400, 401] {
        unavailable_roster(
            &evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], cutoff)),
            "outside_effective_window",
        );
    }
    for cutoff in [250, 399] {
        let result = evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], cutoff));
        assert_eq!(result["status"], "ready");
        assert_eq!(result["roster_status"], "eligible");
    }
}

#[test]
fn roster_requires_both_known_visible_clocks_with_inclusive_cutoff() {
    let s = snapshot(vec![row("A", "f", 100, 1.0)]);
    for field in ["published_at_utc_s", "received_at_utc_s"] {
        let mut value = roster(vec!["A".into()]);
        value[field] = json!(301);
        let r = bytes(&value);
        unavailable_roster(
            &evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300)),
            "not_yet_available",
        );
        value[field] = json!(300);
        let r = bytes(&value);
        assert_eq!(
            evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300))["status"],
            "ready"
        );
        value[field] = Value::Null;
        let r = bytes(&value);
        unavailable_roster(
            &evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300)),
            "unknown_clock",
        );
    }
}

#[test]
fn later_smaller_roster_cannot_repair_missing_historical_member() {
    let s = snapshot(vec![row("A_ACTIVE", "f", 100, 1.0)]);
    let old = bytes(&roster(vec!["A_ACTIVE".into(), "B_DELISTED".into()]));
    let old_query = query(&old, &s, vec![observation("f", 100)], 300);
    let result = evaluate(&old, &s, &old_query);
    assert_eq!(result["roster_status"], "eligible");
    assert_eq!(result["status"], "blocked");
    assert_eq!(result["member_count"], 2);
    assert_eq!(result["required_count"], 2);
    assert_eq!(result["selected_count"], 1);
    assert_eq!(result["decisions"][1]["key"]["instrument"], "B_DELISTED");
    assert_eq!(result["decisions"][1]["reason"], "no_visible_revision");
    assert!(result["panel"].is_null());
    assert!(result["panel_sha256"].is_null());
    let mut newer = roster(vec!["A_ACTIVE".into()]);
    newer["effective_from_utc_s"] = json!(400);
    newer["effective_until_utc_s"] = json!(500);
    let new = bytes(&newer);
    invalid(&new, &s, &old_query);
    unavailable_roster(
        &evaluate(&new, &s, &query(&new, &s, vec![observation("f", 100)], 300)),
        "outside_effective_window",
    );
}

#[test]
fn real_thousand_row_fixture_sorts_all_members_and_retains_complete_denominator() {
    let members: Vec<String> = (0..1000).rev().map(|n| format!("S{n:04}")).collect();
    let r = bytes(&roster(members.clone()));
    let records: Vec<Value> = members
        .iter()
        .enumerate()
        .map(|(i, name)| row(name, "f", 100, i as f64))
        .collect();
    let s = snapshot(records.clone());
    let q = query(&r, &s, vec![observation("f", 100)], 300);
    let result = evaluate(&r, &s, &q);
    assert_eq!(result["status"], "ready");
    assert_eq!(result["member_count"], 1000);
    assert_eq!(result["required_count"], 1000);
    assert_eq!(result["selected_count"], 1000);
    let panel = result["panel"].as_array().unwrap();
    assert_eq!(panel.len(), 1000);
    for (i, item) in panel.iter().enumerate() {
        assert_eq!(item["key"]["instrument"], format!("S{i:04}"));
        assert_eq!(item["value"].as_f64(), Some((999 - i) as f64));
        assert_eq!(result["decisions"][i]["key"], item["key"]);
    }
    let missing = snapshot(records.into_iter().skip(1).collect());
    let result = evaluate(
        &r,
        &missing,
        &query(&r, &missing, vec![observation("f", 100)], 300),
    );
    assert_eq!(result["status"], "blocked");
    assert_eq!(result["required_count"], 1000);
    assert_eq!(result["selected_count"], 999);
    assert_eq!(result["decisions"].as_array().unwrap().len(), 1000);
    assert!(result["panel"].is_null());
}

#[test]
fn instrument_byte_order_then_declared_observation_order_controls_multi_field_slices() {
    let members: Vec<String> = ["a", "A_1", "A:1", "A.2", "A-1", "A"]
        .iter()
        .map(|x| x.to_string())
        .collect();
    let observations = vec![
        observation("z_field", 200),
        observation("a_field", 100),
        observation("z_field", 100),
    ];
    let mut records = Vec::new();
    for member in &members {
        for obs in &observations {
            records.push(row(
                member,
                obs["field"].as_str().unwrap(),
                obs["period_end_utc_s"].as_u64().unwrap(),
                5.0,
            ));
        }
    }
    records.reverse();
    let s = snapshot(records);
    let r = bytes(&roster(members.clone()));
    let result = evaluate(&r, &s, &query(&r, &s, observations.clone(), 300));
    assert_eq!(result["status"], "ready");
    assert_eq!(result["member_count"], 6);
    assert_eq!(result["required_count"], 18);
    assert_eq!(result["selected_count"], 18);
    for (i, member) in ["A", "A-1", "A.2", "A:1", "A_1", "a"].iter().enumerate() {
        for (j, obs) in observations.iter().enumerate() {
            let row = &result["panel"][i * observations.len() + j];
            assert_eq!(row["key"]["instrument"], *member);
            assert_eq!(row["key"]["field"], obs["field"]);
            assert_eq!(row["key"]["period_end_utc_s"], obs["period_end_utc_s"]);
        }
    }
    let r_reordered = bytes(&roster(members.into_iter().rev().collect()));
    let reordered = evaluate(
        &r_reordered,
        &s,
        &query(&r_reordered, &s, observations, 300),
    );
    assert_eq!(reordered["panel"], result["panel"]);
    assert_eq!(reordered["panel_sha256"], result["panel_sha256"]);
}

#[test]
fn unknown_revision_conflict_and_withdrawal_keep_full_roster_cells_blocked() {
    let r = bytes(&roster(vec!["A".into(), "B".into()]));
    let first = row("A", "f", 100, 1.0);
    for (kind, expected) in [
        ("unknown", "unknown_clock"),
        ("conflict", "conflicting_revision"),
        ("withdrawn", "withdrawn"),
    ] {
        let mut last = row("B", "f", 100, 2.0);
        let mut records = vec![first.clone()];
        match kind {
            "unknown" => last["received_at_utc_s"] = Value::Null,
            "conflict" => {
                let mut other = last.clone();
                other["value"] = json!(3);
                records.push(other);
            }
            _ => {
                last["state"] = json!("withdrawn");
                last["value"] = Value::Null;
            }
        }
        records.push(last);
        let s = snapshot(records);
        let result = evaluate(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300));
        assert_eq!(result["status"], "blocked");
        assert_eq!(result["member_count"], 2);
        assert_eq!(result["required_count"], 2);
        assert_eq!(result["selected_count"], 1);
        assert_eq!(result["decisions"][1]["reason"], expected);
        assert!(result["panel"].is_null());
        assert!(result["panel_sha256"].is_null());
    }
}

#[test]
fn maximum_member_and_cell_limits_are_enforced_before_denominator_can_shrink() {
    let members: Vec<String> = (0..4096).map(|i| format!("S{i:04}")).collect();
    let s = snapshot(vec![]);
    let r = bytes(&roster(members.clone()));
    let obs = vec![observation("f", 100), observation("g", 100)];
    let result = evaluate(&r, &s, &query(&r, &s, obs.clone(), 300));
    assert_eq!(result["status"], "blocked");
    assert_eq!(result["member_count"], 4096);
    assert_eq!(result["required_count"], 8192);
    assert_eq!(result["selected_count"], 0);
    assert_eq!(result["decisions"].as_array().unwrap().len(), 8192);
    let mut too_many_obs = obs;
    too_many_obs.push(observation("h", 100));
    for cutoff in [249, 300] {
        invalid(&r, &s, &query(&r, &s, too_many_obs.clone(), cutoff));
    }
    let mut too_many_members = members;
    too_many_members.push("EXTRA".into());
    let r = bytes(&roster(too_many_members));
    invalid(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300));
}

#[test]
fn observation_bounds_and_uniqueness_use_field_period_pairs() {
    let r = bytes(&roster(vec!["A".into()]));
    let s = snapshot(vec![]);
    let observations: Vec<Value> = (0..32)
        .map(|i| observation(&format!("f{i}"), 100))
        .collect();
    let result = evaluate(&r, &s, &query(&r, &s, observations.clone(), 300));
    assert_eq!(result["required_count"], 32);
    assert_eq!(result["decisions"].as_array().unwrap().len(), 32);
    let mut too_many = observations;
    too_many.push(observation("extra", 100));
    invalid(&r, &s, &query(&r, &s, too_many, 300));
    invalid(&r, &s, &query(&r, &s, vec![], 300));
    invalid(
        &r,
        &s,
        &query(
            &r,
            &s,
            vec![observation("f", 100), observation("f", 100)],
            300,
        ),
    );
}

#[test]
fn empty_duplicate_and_invalid_members_are_rejected() {
    let s = snapshot(vec![]);
    for members in [
        vec![],
        vec!["A".into(), "A".into()],
        vec!["../A".into()],
        vec!["证券".into()],
        vec!["".into()],
        vec!["a".repeat(129)],
    ] {
        let r = bytes(&roster(members));
        invalid(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300));
    }
}

#[test]
fn no_injected_required_or_custom_members_can_override_roster() {
    let r = bytes(&roster(vec!["A".into()]));
    let s = snapshot(vec![]);
    let q = query(&r, &s, vec![observation("f", 100)], 300);
    for (field, value) in [
        ("required", json!([])),
        ("members", json!(["OTHER"])),
        ("instruments", json!(["OTHER"])),
        ("validated", json!(true)),
    ] {
        let mut altered = q.clone();
        altered[field] = value;
        invalid(&r, &s, &altered);
    }
    let mut altered = q;
    altered["observations"][0]["instrument"] = json!("OTHER");
    invalid(&r, &s, &altered);
}

#[test]
fn raw_digests_and_all_source_and_universe_bindings_are_checked() {
    let r = bytes(&roster(vec!["A".into()]));
    let s = snapshot(vec![]);
    let q = query(&r, &s, vec![observation("f", 100)], 300);
    let mut changed = r.clone();
    changed.push(b'\n');
    invalid(&changed, &s, &q);
    let mut changed = s.clone();
    changed.push(b'\n');
    invalid(&r, &changed, &q);
    for field in ["source_id", "roster_source_id", "universe_id"] {
        let mut altered = q.clone();
        altered[field] = json!("OTHER_NAMESPACE");
        invalid(&r, &s, &altered);
    }
    for field in ["snapshot_sha256", "roster_sha256"] {
        for value in ["0".repeat(64), "A".repeat(64), "short".into()] {
            let mut altered = q.clone();
            altered[field] = json!(value);
            invalid(&r, &s, &altered);
        }
    }
}

#[test]
fn malformed_intervals_modes_and_future_observation_periods_fail_with_exit_two() {
    let s = snapshot(vec![]);
    let original = roster(vec!["A".into()]);
    for (field, value) in [
        ("effective_until_utc_s", json!(250)),
        ("effective_until_utc_s", json!(249)),
        ("effective_from_utc_s", json!(-1)),
        ("published_at_utc_s", json!(1.5)),
        ("received_at_utc_s", json!(253402300800_u64)),
        ("mode", json!("real")),
        ("extra", json!(true)),
    ] {
        let mut value_roster = original.clone();
        value_roster[field] = value;
        let r = bytes(&value_roster);
        invalid(&r, &s, &query(&r, &s, vec![observation("f", 100)], 300));
    }
    let r = bytes(&original);
    invalid(&r, &s, &query(&r, &s, vec![observation("f", 301)], 300));
    let mut q = query(&r, &s, vec![observation("f", 100)], 300);
    q["mode"] = json!("synthetic_asof");
    invalid(&r, &s, &q);
}

#[test]
fn strict_named_objects_and_duplicate_raw_fields_are_required() {
    let r = bytes(&roster(vec!["A".into()]));
    let s = snapshot(vec![]);
    let mut q = query(&r, &s, vec![observation("f", 100)], 300);
    q["observations"][0] = json!(["f", 100]);
    invalid(&r, &s, &q);
    let q = query(&r, &s, vec![observation("f", 100)], 300);
    let raw = String::from_utf8(bytes(&q)).unwrap().replacen(
        "\"schema_version\":1",
        "\"schema_version\":1,\"schema_version\":1",
        1,
    );
    assert_eq!(invoke_raw(&r, &s, raw.as_bytes()).status.code(), Some(2));
    let duplicated = String::from_utf8(r)
        .unwrap()
        .replacen(
            "\"members\":[\"A\"]",
            "\"members\":[\"A\"],\"members\":[\"B\"]",
            1,
        )
        .into_bytes();
    invalid(
        &duplicated,
        &s,
        &query(&duplicated, &s, vec![observation("f", 100)], 300),
    );
}
