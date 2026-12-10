//! Independent CLI acceptance for the bounded synthetic source-admission gate.
//! Runs without executable workers and never opens the control-plane state.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const ROSTER: &[u8] = include_bytes!("../examples/research/universe/roster.synthetic.json");
const SNAPSHOT: &[u8] = include_bytes!("../examples/research/asof/snapshot.synthetic.json");
const QUERY: &[u8] = include_bytes!("../examples/research/universe/query.synthetic.json");
const RIGHTS: &[u8] = include_bytes!("../examples/research/source-admission/rights.synthetic.json");
const MEMBERSHIP: &[u8] =
    include_bytes!("../examples/research/source-admission/historical-membership.synthetic.json");

fn bytes(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap()
}

fn digest(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}

fn query(roster: &[u8], snapshot: &[u8], cutoff: u64) -> Vec<u8> {
    let mut value: Value = serde_json::from_slice(QUERY).unwrap();
    value["roster_sha256"] = json!(digest(roster));
    value["snapshot_sha256"] = json!(digest(snapshot));
    value["cutoff_utc_s"] = json!(cutoff);
    bytes(&value)
}

fn invoke(roster: &[u8], snapshot: &[u8], query: &[u8], use_at: u64) -> Output {
    let directory = tempfile::tempdir().unwrap();
    let roster_path = directory.path().join("roster.json");
    let snapshot_path = directory.path().join("snapshot.json");
    for (path, contents) in [(&roster_path, roster), (&snapshot_path, snapshot)] {
        fs::write(path, contents).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let state = directory.path().join("state-must-not-open");
    let sentinel = b"SYNTHETIC source-admission state preservation sentinel";
    fs::write(&state, sentinel).unwrap();
    let mut child = Command::new(BIN)
        .current_dir(directory.path())
        .env_clear()
        .env("PATH", directory.path().join("no-executables"))
        .arg("--state")
        .arg(&state)
        .arg("research-source-admission")
        .arg("--roster")
        .arg(&roster_path)
        .arg("--snapshot")
        .arg(&snapshot_path)
        .arg("--use-at-utc-s")
        .arg(use_at.to_string())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(query).unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(fs::read(roster_path).unwrap(), roster, "roster changed");
    assert_eq!(
        fs::read(snapshot_path).unwrap(),
        snapshot,
        "snapshot changed"
    );
    assert_eq!(
        fs::read(state).unwrap(),
        sentinel,
        "state was opened or changed"
    );
    assert_eq!(
        fs::read_dir(directory.path()).unwrap().count(),
        3,
        "CLI created files"
    );
    output
}

fn evaluate(roster: &[u8], snapshot: &[u8], query: &[u8], use_at: u64) -> Value {
    let output = invoke(roster, snapshot, query, use_at);
    assert_eq!(
        output.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(output.stderr.is_empty(), "unexpected CLI diagnostics");
    serde_json::from_slice(&output.stdout).unwrap()
}

fn invalid(roster: &[u8], snapshot: &[u8], query: &[u8], use_at: u64) {
    let output = invoke(roster, snapshot, query, use_at);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty(), "invalid input emitted a receipt");
}

fn gate<'a>(receipt: &'a Value, id: &str) -> &'a Value {
    receipt["gates"]
        .as_array()
        .unwrap()
        .iter()
        .find(|entry| entry["id"] == id)
        .unwrap()
}

fn assert_gate(receipt: &Value, id: &str, status: &str) {
    let entry = gate(receipt, id);
    assert_eq!(entry["status"], status, "{id}: {entry}");
    if status == "pass" {
        assert!(entry["reason"].is_null());
    } else {
        assert!(!entry["reason"].as_str().unwrap().is_empty());
    }
}

fn assert_summary(receipt: &Value, roster: &[u8], snapshot: &[u8], query: &[u8]) {
    assert_eq!(receipt["schema_version"], 1);
    assert_eq!(receipt["scope"], "synthetic_source_admission");
    assert_eq!(receipt["policy_version"], "synthetic-source-admission-v1");
    assert_eq!(receipt["synthetic_only"], true);
    for flag in [
        "real_data_admitted",
        "research_validated",
        "deployment_permitted",
    ] {
        assert_eq!(receipt[flag], false);
    }
    assert_eq!(
        receipt["inputs"],
        json!({
            "query_sha256": digest(query), "roster_sha256": digest(roster),
            "snapshot_sha256": digest(snapshot),
        })
    );
    assert_eq!(
        receipt["evidence"],
        json!({"rights_sha256":digest(RIGHTS),
        "historical_membership_sha256":digest(MEMBERSHIP)})
    );
    assert_eq!(
        receipt["gates"]
            .as_array()
            .unwrap()
            .iter()
            .map(|entry| entry["id"].as_str().unwrap())
            .collect::<Vec<_>>(),
        [
            "source_rights",
            "roster_rights",
            "historical_membership",
            "pit_inputs"
        ]
    );
    for key in [
        "panel",
        "members",
        "decisions",
        "records",
        "roster_json",
        "snapshot_json",
        "query_json",
    ] {
        assert!(
            receipt.get(key).is_none(),
            "source-admission exported {key}"
        );
    }
    let encoded = serde_json::to_string(receipt).unwrap();
    for label in [
        "SYNTHETIC_ACTIVE",
        "SYNTHETIC_DELISTED_200",
        "later_delisted",
        "net_income",
    ] {
        assert!(
            !encoded.contains(label),
            "source-admission exposed a member label"
        );
    }
    if receipt["status"] == "blocked" {
        assert!(
            receipt["panel_sha256"].is_null(),
            "blocked admission released panel digest"
        );
    }
}

#[test]
fn ready_cli_receipt_independently_binds_evidence_origins_and_original_bytes() {
    let rights: Value = serde_json::from_slice(RIGHTS).unwrap();
    let membership: Value = serde_json::from_slice(MEMBERSHIP).unwrap();
    let original_roster: Value = serde_json::from_slice(ROSTER).unwrap();
    let original_snapshot: Value = serde_json::from_slice(SNAPSHOT).unwrap();
    for evidence in [&rights, &membership] {
        assert_eq!(evidence["schema_version"], 1);
        assert_eq!(evidence["authority"], "project_synthetic_fixture_only");
        assert_eq!(evidence["synthetic_only"], true);
    }
    assert_eq!(rights["scope"], "synthetic_source_rights_evidence");
    assert_eq!(rights["purpose"], "local_synthetic_validation");
    assert_eq!(rights["real_data_rights"], false);
    assert_eq!(
        rights["snapshot"],
        json!({"source_id":original_snapshot["source_id"],
        "sha256":digest(SNAPSHOT)})
    );
    assert_eq!(
        rights["roster"],
        json!({"source_id":original_roster["source_id"],
        "sha256":digest(ROSTER)})
    );
    // These are digests of the original documents, not parsed/reserialized JSON.
    assert_ne!(digest(ROSTER), digest(&bytes(&original_roster)));
    assert_ne!(digest(SNAPSHOT), digest(&bytes(&original_snapshot)));
    assert_eq!(
        membership["scope"],
        "synthetic_historical_membership_evidence"
    );
    assert_eq!(
        membership["evidence_role"],
        "independent_of_submitted_roster"
    );
    assert_eq!(membership["universe_id"], original_roster["universe_id"]);
    assert_eq!(membership["real_market_coverage"], false);
    assert_eq!(membership["membership_known_at_utc_s"], 220);
    assert_eq!(membership["later_status_observed_at_utc_s"], 600);
    let entries = membership["members"].as_array().unwrap();
    assert_eq!(entries.len(), 2);
    assert_eq!(
        entries
            .iter()
            .map(|row| row["instrument"].as_str().unwrap())
            .collect::<Vec<_>>(),
        ["SYNTHETIC_ACTIVE", "SYNTHETIC_DELISTED_200"]
    );
    assert_eq!(entries[1]["later_delisted"], true);
    assert_eq!(entries[1]["later_delisted_at_utc_s"], 450);
    let receipt = evaluate(ROSTER, SNAPSHOT, QUERY, 300);
    assert_summary(&receipt, ROSTER, SNAPSHOT, QUERY);
    assert_eq!(
        receipt["status"], "ready",
        "future delisting is not a historical membership filter"
    );
    assert_eq!(receipt["use_at_utc_s"], 300);
    assert_eq!(receipt["cutoff_utc_s"], 300);
    for id in [
        "source_rights",
        "roster_rights",
        "historical_membership",
        "pit_inputs",
    ] {
        assert_gate(&receipt, id, "pass");
    }
    assert_eq!(
        receipt["counts"],
        json!({"expected_members":2,"provided_members":2,
        "required_observations":2,"selected_observations":2})
    );
    // Independent expected selection: the revision received at 350 is not
    // available at 300, and the original historical member remains required.
    let expected_panel = json!([
        {"key":{"instrument":"SYNTHETIC_ACTIVE","field":"net_income","period_end_utc_s":100},
         "revision":1,"value":100,"published_at_utc_s":150,"received_at_utc_s":160},
        {"key":{"instrument":"SYNTHETIC_DELISTED_200","field":"net_income","period_end_utc_s":100},
         "revision":1,"value":-50,"published_at_utc_s":140,"received_at_utc_s":170}
    ]);
    assert_eq!(receipt["panel_sha256"], digest(&bytes(&expected_panel)));
}

#[test]
fn self_consistent_query_hashes_do_not_authorize_changed_originals() {
    // Even JSON-equivalent bytes require their own source-use evidence.
    for change_roster in [false, true] {
        let mut roster = ROSTER.to_vec();
        let mut snapshot = SNAPSHOT.to_vec();
        if change_roster {
            roster.push(b'\n');
        } else {
            snapshot.push(b'\n');
        }
        let query = query(&roster, &snapshot, 300);
        let receipt = evaluate(&roster, &snapshot, &query, 300);
        assert_summary(&receipt, &roster, &snapshot, &query);
        assert_eq!(receipt["status"], "blocked");
        assert_gate(
            &receipt,
            if change_roster {
                "roster_rights"
            } else {
                "source_rights"
            },
            "blocked",
        );
        assert_eq!(
            gate(
                &receipt,
                if change_roster {
                    "roster_rights"
                } else {
                    "source_rights"
                }
            )["reason"],
            "original_bytes_not_licensed"
        );
        assert_gate(
            &receipt,
            if change_roster {
                "source_rights"
            } else {
                "roster_rights"
            },
            "pass",
        );
        assert_gate(&receipt, "pit_inputs", "pass");
    }
    let mut altered: Value = serde_json::from_slice(SNAPSHOT).unwrap();
    altered["records"][0]["value"] = json!(987654321);
    let snapshot = bytes(&altered);
    let query = query(ROSTER, &snapshot, 300);
    let receipt = evaluate(ROSTER, &snapshot, &query, 300);
    assert_summary(&receipt, ROSTER, &snapshot, &query);
    assert_eq!(receipt["status"], "blocked");
    assert_gate(&receipt, "source_rights", "blocked");
    assert_eq!(
        gate(&receipt, "source_rights")["reason"],
        "original_bytes_not_licensed"
    );
    for id in ["roster_rights", "historical_membership", "pit_inputs"] {
        assert_gate(&receipt, id, "pass");
    }
    assert!(!serde_json::to_string(&receipt)
        .unwrap()
        .contains("987654321"));
}

#[test]
fn deleting_a_later_delisted_member_cannot_repair_the_historical_denominator() {
    let mut altered: Value = serde_json::from_slice(ROSTER).unwrap();
    altered["members"] = json!(["SYNTHETIC_ACTIVE"]);
    let roster = bytes(&altered);
    let query = query(&roster, SNAPSHOT, 300);
    let receipt = evaluate(&roster, SNAPSHOT, &query, 300);
    assert_summary(&receipt, &roster, SNAPSHOT, &query);
    assert_eq!(receipt["status"], "blocked");
    assert_gate(&receipt, "source_rights", "pass");
    assert_gate(&receipt, "roster_rights", "blocked");
    assert_gate(&receipt, "historical_membership", "blocked");
    assert_eq!(
        gate(&receipt, "historical_membership")["reason"],
        "historical_membership_mismatch"
    );
    assert_gate(&receipt, "pit_inputs", "pass");
    assert_eq!(
        receipt["counts"],
        json!({"expected_members":2,"provided_members":1,
        "required_observations":1,"selected_observations":1})
    );
}

#[test]
fn source_use_and_historical_coverage_have_separate_half_open_windows() {
    for (cutoff, use_at) in [(250, 250), (300, 499), (399, 499)] {
        let query = query(ROSTER, SNAPSHOT, cutoff);
        let receipt = evaluate(ROSTER, SNAPSHOT, &query, use_at);
        assert_summary(&receipt, ROSTER, SNAPSHOT, &query);
        assert_eq!(
            receipt["status"], "ready",
            "cutoff={cutoff}, use_at={use_at}"
        );
    }
    for use_at in [500, 501] {
        let receipt = evaluate(ROSTER, SNAPSHOT, QUERY, use_at);
        assert_summary(&receipt, ROSTER, SNAPSHOT, QUERY);
        assert_eq!(receipt["status"], "blocked");
        assert_gate(&receipt, "source_rights", "blocked");
        assert_gate(&receipt, "roster_rights", "blocked");
        assert_eq!(
            gate(&receipt, "source_rights")["reason"],
            "use_outside_licensed_window"
        );
        assert_eq!(
            gate(&receipt, "roster_rights")["reason"],
            "use_outside_licensed_window"
        );
        assert_gate(&receipt, "historical_membership", "pass");
        assert_gate(&receipt, "pit_inputs", "pass");
    }
    for cutoff in [249, 400] {
        let query = query(ROSTER, SNAPSHOT, cutoff);
        let receipt = evaluate(ROSTER, SNAPSHOT, &query, 400);
        assert_summary(&receipt, ROSTER, SNAPSHOT, &query);
        assert_eq!(receipt["status"], "blocked");
        assert_gate(&receipt, "source_rights", "pass");
        assert_gate(&receipt, "roster_rights", "pass");
        assert_gate(&receipt, "historical_membership", "blocked");
        assert_gate(&receipt, "pit_inputs", "blocked");
        assert_eq!(
            gate(&receipt, "historical_membership")["reason"],
            "historical_cutoff_not_covered"
        );
        assert_eq!(
            gate(&receipt, "pit_inputs")["reason"],
            "pit_roster_unavailable"
        );
    }
    let query = query(ROSTER, SNAPSHOT, 249);
    let early = evaluate(ROSTER, SNAPSHOT, &query, 249);
    assert_summary(&early, ROSTER, SNAPSHOT, &query);
    assert_gate(&early, "source_rights", "blocked");
    assert_gate(&early, "roster_rights", "blocked");
}

#[test]
fn future_or_unknown_input_clocks_are_not_repaired_by_a_later_use_time() {
    for field in ["published_at_utc_s", "received_at_utc_s"] {
        for clock in [json!(301), Value::Null] {
            let mut altered: Value = serde_json::from_slice(ROSTER).unwrap();
            altered[field] = clock;
            let roster = bytes(&altered);
            let query = query(&roster, SNAPSHOT, 300);
            let receipt = evaluate(&roster, SNAPSHOT, &query, 350);
            assert_summary(&receipt, &roster, SNAPSHOT, &query);
            assert_eq!(receipt["status"], "blocked");
            assert_gate(&receipt, "pit_inputs", "blocked");
            assert!(receipt["counts"]
                .as_object()
                .unwrap()
                .values()
                .all(Value::is_null));
            assert_eq!(
                gate(&receipt, "pit_inputs")["reason"],
                "pit_roster_unavailable"
            );
        }
    }
    for clock in [json!(301), Value::Null] {
        let mut altered: Value = serde_json::from_slice(SNAPSHOT).unwrap();
        for record in altered["records"].as_array_mut().unwrap() {
            record["received_at_utc_s"] = clock.clone();
        }
        let snapshot = bytes(&altered);
        let query = query(ROSTER, &snapshot, 300);
        let receipt = evaluate(ROSTER, &snapshot, &query, 350);
        assert_summary(&receipt, ROSTER, &snapshot, &query);
        assert_eq!(receipt["status"], "blocked");
        assert_gate(&receipt, "pit_inputs", "blocked");
        assert_eq!(
            gate(&receipt, "pit_inputs")["reason"],
            "pit_observations_unavailable"
        );
        assert_eq!(receipt["counts"]["required_observations"], 2);
        assert_eq!(receipt["counts"]["selected_observations"], 0);
    }
}

#[test]
fn invalid_cli_bindings_times_and_self_asserted_approval_return_no_receipt() {
    for field in ["roster_sha256", "snapshot_sha256"] {
        let mut altered: Value = serde_json::from_slice(QUERY).unwrap();
        altered[field] = json!("0".repeat(64));
        invalid(ROSTER, SNAPSHOT, &bytes(&altered), 300);
    }
    for (field, value) in [
        ("source_rights_verified", json!(true)),
        ("historical_membership_complete", json!(true)),
        ("members", json!(["SYNTHETIC_ACTIVE"])),
    ] {
        let mut altered: Value = serde_json::from_slice(QUERY).unwrap();
        altered[field] = value;
        invalid(ROSTER, SNAPSHOT, &bytes(&altered), 300);
    }
    // Query-bound source IDs are still strict parser bindings, independently
    // of whether this ID would be admitted by the fixed evidence registry.
    for field in ["source_id", "roster_source_id", "universe_id"] {
        let mut altered: Value = serde_json::from_slice(QUERY).unwrap();
        altered[field] = json!("OTHER_SYNTHETIC_NAMESPACE");
        invalid(ROSTER, SNAPSHOT, &bytes(&altered), 300);
    }
    let mut changed = ROSTER.to_vec();
    changed.push(b'\n');
    invalid(&changed, SNAPSHOT, QUERY, 300);
    let mut changed = SNAPSHOT.to_vec();
    changed.push(b'\n');
    invalid(ROSTER, &changed, QUERY, 300);
    invalid(ROSTER, SNAPSHOT, QUERY, 299);
    invalid(ROSTER, SNAPSHOT, QUERY, 253_402_300_800);
    let mut future: Value = serde_json::from_slice(QUERY).unwrap();
    future["observations"][0]["period_end_utc_s"] = json!(301);
    invalid(ROSTER, SNAPSHOT, &bytes(&future), 300);
}
