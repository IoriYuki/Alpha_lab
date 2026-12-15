//! Fixed, synthetic evidence checks layered over the existing PIT selector.
//!
//! `use_at_utc_s` is a reproducible scenario clock, not current time or an ACL.
//! The embedded grant models one local engineering use and grants no real rights.
use super::{universe, MAX_TIME};
use crate::policy;
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const RIGHTS: &str = include_str!("../../examples/research/source-admission/rights.synthetic.json");
const HISTORY: &str =
    include_str!("../../examples/research/source-admission/historical-membership.synthetic.json");
const RIGHTS_SHA256: &str = "015bc8d6b21d2351e2728e398a8f2344df3e3d63fddc106c36de81ff7dfbfc01";
const HISTORY_SHA256: &str = "b407b06176590f2464a38bf0c114a99f2e731a36c7c4083440d69df54311c54c";

fn evidence(bytes: &str, digest: &str) -> Result<Value> {
    // These are compiler-owned literals, never caller-supplied evidence or pins.
    ensure!(
        policy::hash(bytes.as_bytes()) == digest,
        "fixed evidence pin drift"
    );
    serde_json::from_str(bytes).context("invalid fixed evidence")
}

pub(super) fn rights_reason(
    rights: &Value,
    slot: &str,
    source: &Value,
    digest: &str,
    use_at: u64,
) -> Result<Option<&'static str>> {
    if rights[slot]["source_id"] != *source {
        return Ok(Some("source_not_licensed"));
    }
    if rights[slot]["sha256"] != digest {
        return Ok(Some("original_bytes_not_licensed"));
    }
    let start = rights["valid_from_utc_s"]
        .as_u64()
        .context("invalid fixed rights interval")?;
    let end = rights["valid_until_utc_s"]
        .as_u64()
        .context("invalid fixed rights interval")?;
    Ok((!(start..end).contains(&use_at)).then_some("use_outside_licensed_window"))
}

fn gate(id: &str, reason: Option<&str>) -> Value {
    json!({"id":id,"status":if reason.is_none(){"pass"}else{"blocked"},"reason":reason})
}

/// Check caller data against two independent, fixed synthetic evidence documents.
/// Invalid schemas or self-contradictory query bindings are errors; insufficient
/// rights, coverage or PIT availability produce a bounded blocked receipt.
pub fn evaluate(query: &[u8], roster: &[u8], snapshot: &[u8], use_at_utc_s: u64) -> Result<Value> {
    ensure!(use_at_utc_s <= MAX_TIME, "invalid synthetic use time");
    let selected = universe::evaluate(query, roster, snapshot)?;
    let cutoff = selected["cutoff_utc_s"]
        .as_u64()
        .context("missing selected cutoff")?;
    ensure!(use_at_utc_s >= cutoff, "synthetic use time precedes cutoff");
    let rights = evidence(RIGHTS, RIGHTS_SHA256)?;
    let history = evidence(HISTORY, HISTORY_SHA256)?;
    let snapshot_sha256 = policy::hash(snapshot);
    let roster_sha256 = policy::hash(roster);
    let source_reason = rights_reason(
        &rights,
        "snapshot",
        &selected["source_id"],
        &snapshot_sha256,
        use_at_utc_s,
    )?;
    let roster_reason = rights_reason(
        &rights,
        "roster",
        &selected["roster_source_id"],
        &roster_sha256,
        use_at_utc_s,
    )?;

    let from = history["effective_from_utc_s"]
        .as_u64()
        .context("invalid historical interval")?;
    let until = history["effective_until_utc_s"]
        .as_u64()
        .context("invalid historical interval")?;
    let known_at = history["membership_known_at_utc_s"]
        .as_u64()
        .context("invalid historical clock")?;
    let covered = history["universe_id"] == selected["universe_id"]
        && (from..until).contains(&cutoff)
        && known_at <= cutoff;
    let roster_visible = selected["roster_status"] == "eligible";
    // Membership is selected only by the historical interval and its availability.
    // The later-delisting fields are retained in the frozen evidence for coverage
    // review; neither those fields nor instrument naming influence PIT selection.
    let expected = history["members"]
        .as_array()
        .context("invalid fixed members")?
        .iter()
        .map(|member| {
            member["instrument"]
                .as_str()
                .context("invalid fixed member")
        })
        .collect::<Result<BTreeSet<_>>>()?;
    let membership_reason = if history["universe_id"] != selected["universe_id"] {
        Some("historical_universe_not_covered")
    } else if !covered {
        Some("historical_cutoff_not_covered")
    } else if !roster_visible {
        Some("historical_roster_unavailable")
    } else {
        let roster = universe::Roster::read_pinned(
            roster,
            &roster_sha256,
            selected["roster_source_id"]
                .as_str()
                .context("missing roster source")?,
            selected["universe_id"]
                .as_str()
                .context("missing universe")?,
        )?;
        let actual: BTreeSet<_> = roster.members.iter().map(String::as_str).collect();
        (actual != expected).then_some("historical_membership_mismatch")
    };
    let pit_reason = if !roster_visible {
        Some("pit_roster_unavailable")
    } else if selected["status"] != "ready" {
        Some("pit_observations_unavailable")
    } else {
        None
    };
    let gates = [
        gate("source_rights", source_reason),
        gate("roster_rights", roster_reason),
        gate("historical_membership", membership_reason),
        gate("pit_inputs", pit_reason),
    ];
    let ready = gates.iter().all(|gate| gate["status"] == "pass");
    Ok(json!({
        "schema_version":1,"scope":"synthetic_source_admission",
        "policy_version":"synthetic-source-admission-v1",
        "status":if ready {"ready"}else{"blocked"},
        "use_at_utc_s":use_at_utc_s,"cutoff_utc_s":cutoff,"gates":gates,
        "inputs":{"query_sha256":policy::hash(query),"roster_sha256":roster_sha256,
            "snapshot_sha256":snapshot_sha256},
        "evidence":{"rights_sha256":RIGHTS_SHA256,"historical_membership_sha256":HISTORY_SHA256},
        "counts":{"expected_members":(covered && roster_visible).then_some(expected.len()),
            "provided_members":selected["member_count"],
            "required_observations":selected["required_count"],
            "selected_observations":selected["selected_count"]},
        "panel_sha256":if ready {selected["panel_sha256"].clone()}else{Value::Null},
        "synthetic_only":true,"real_data_admitted":false,
        "research_validated":false,"deployment_permitted":false
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    const QUERY: &[u8] = include_bytes!("../../examples/research/universe/query.synthetic.json");
    const ROSTER: &[u8] = include_bytes!("../../examples/research/universe/roster.synthetic.json");
    const SNAPSHOT: &[u8] = include_bytes!("../../examples/research/asof/snapshot.synthetic.json");

    fn query_for(roster: &[u8], snapshot: &[u8], cutoff: u64) -> Vec<u8> {
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["roster_sha256"] = json!(policy::hash(roster));
        query["snapshot_sha256"] = json!(policy::hash(snapshot));
        query["cutoff_utc_s"] = json!(cutoff);
        serde_json::to_vec(&query).unwrap()
    }

    #[test]
    fn original_evidence_admits_only_bounded_synthetic_output() {
        let receipt = evaluate(QUERY, ROSTER, SNAPSHOT, 300).unwrap();
        let original = universe::evaluate(QUERY, ROSTER, SNAPSHOT).unwrap();
        assert_eq!(receipt["status"], "ready");
        assert_eq!(receipt["panel_sha256"], original["panel_sha256"]);
        assert_eq!(
            receipt["counts"],
            json!({"expected_members":2,"provided_members":2,
            "required_observations":2,"selected_observations":2})
        );
        assert_eq!(
            receipt["evidence"]["rights_sha256"],
            policy::hash(RIGHTS.as_bytes())
        );
        assert_eq!(
            receipt["evidence"]["historical_membership_sha256"],
            policy::hash(HISTORY.as_bytes())
        );
        assert!(receipt["gates"]
            .as_array()
            .unwrap()
            .iter()
            .all(|gate| gate["status"] == "pass" && gate["reason"].is_null()));
        let output = serde_json::to_string(&receipt).unwrap();
        for forbidden in [
            "SYNTHETIC_ACTIVE",
            "SYNTHETIC_DELISTED_200",
            "later_delisted",
            "net_income",
            "\"panel\"",
        ] {
            assert!(!output.contains(forbidden));
        }
        for field in [
            "real_data_admitted",
            "research_validated",
            "deployment_permitted",
        ] {
            assert_eq!(receipt[field], false);
        }
    }

    #[test]
    fn license_and_coverage_windows_are_separate_and_half_open() {
        for cutoff in [250, 399] {
            let query = query_for(ROSTER, SNAPSHOT, cutoff);
            assert_eq!(
                evaluate(&query, ROSTER, SNAPSHOT, 499).unwrap()["status"],
                "ready"
            );
        }
        let expired = evaluate(QUERY, ROSTER, SNAPSHOT, 500).unwrap();
        assert_eq!(expired["gates"][0]["reason"], "use_outside_licensed_window");
        assert_eq!(expired["gates"][1]["reason"], "use_outside_licensed_window");
        assert_eq!(expired["gates"][2]["status"], "pass");
        assert_eq!(expired["gates"][3]["status"], "pass");
        assert!(expired["panel_sha256"].is_null());
        for cutoff in [249, 400] {
            let query = query_for(ROSTER, SNAPSHOT, cutoff);
            let receipt = evaluate(&query, ROSTER, SNAPSHOT, cutoff).unwrap();
            assert_eq!(
                receipt["gates"][2]["reason"],
                "historical_cutoff_not_covered"
            );
            assert_eq!(receipt["gates"][3]["reason"], "pit_roster_unavailable");
            assert!(receipt["counts"]
                .as_object()
                .unwrap()
                .values()
                .all(Value::is_null));
        }
        assert!(evaluate(QUERY, ROSTER, SNAPSHOT, 299).is_err());
        assert!(evaluate(QUERY, ROSTER, SNAPSHOT, MAX_TIME + 1).is_err());
    }

    #[test]
    fn omitted_member_with_rebound_digest_fails_independent_coverage() {
        let mut roster: Value = serde_json::from_slice(ROSTER).unwrap();
        roster["members"] = json!(["SYNTHETIC_ACTIVE"]);
        let roster = serde_json::to_vec(&roster).unwrap();
        let query = query_for(&roster, SNAPSHOT, 300);
        let receipt = evaluate(&query, &roster, SNAPSHOT, 300).unwrap();
        assert_eq!(receipt["status"], "blocked");
        assert_eq!(receipt["gates"][1]["reason"], "original_bytes_not_licensed");
        assert_eq!(
            receipt["gates"][2]["reason"],
            "historical_membership_mismatch"
        );
        assert_eq!(receipt["gates"][3]["status"], "pass");
        assert_eq!(receipt["counts"]["expected_members"], 2);
        assert_eq!(receipt["counts"]["provided_members"], 1);
        assert!(receipt["panel_sha256"].is_null());
    }

    #[test]
    fn rewritten_snapshot_cannot_self_license_by_rehashing() {
        let mut snapshot: Value = serde_json::from_slice(SNAPSHOT).unwrap();
        snapshot["records"][0]["value"] = json!(999);
        let snapshot = serde_json::to_vec(&snapshot).unwrap();
        let query = query_for(ROSTER, &snapshot, 300);
        let receipt = evaluate(&query, ROSTER, &snapshot, 300).unwrap();
        assert_eq!(receipt["gates"][0]["reason"], "original_bytes_not_licensed");
        assert_eq!(receipt["gates"][3]["status"], "pass");
        assert!(receipt["panel_sha256"].is_null());
        assert!(evaluate(QUERY, ROSTER, &snapshot, 300).is_err());
    }

    #[test]
    fn missing_or_future_roster_clock_never_discloses_counts() {
        for clock in [Value::Null, json!(301)] {
            let mut roster: Value = serde_json::from_slice(ROSTER).unwrap();
            roster["received_at_utc_s"] = clock;
            let roster = serde_json::to_vec(&roster).unwrap();
            let query = query_for(&roster, SNAPSHOT, 300);
            let receipt = evaluate(&query, &roster, SNAPSHOT, 300).unwrap();
            assert_eq!(
                receipt["gates"][2]["reason"],
                "historical_roster_unavailable"
            );
            assert_eq!(receipt["gates"][3]["reason"], "pit_roster_unavailable");
            assert!(receipt["counts"]
                .as_object()
                .unwrap()
                .values()
                .all(Value::is_null));
            assert!(receipt["panel_sha256"].is_null());
        }
    }

    #[test]
    fn unknown_observation_clock_and_missing_field_are_coverage_blocks() {
        let mut snapshot: Value = serde_json::from_slice(SNAPSHOT).unwrap();
        snapshot["records"][0]["published_at_utc_s"] = Value::Null;
        let snapshot = serde_json::to_vec(&snapshot).unwrap();
        let query = query_for(ROSTER, &snapshot, 300);
        let receipt = evaluate(&query, ROSTER, &snapshot, 300).unwrap();
        assert_eq!(
            receipt["gates"][3]["reason"],
            "pit_observations_unavailable"
        );
        assert_eq!(receipt["counts"]["selected_observations"], 1);
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["observations"][0]["field"] = json!("not_in_snapshot");
        let receipt =
            evaluate(&serde_json::to_vec(&query).unwrap(), ROSTER, SNAPSHOT, 300).unwrap();
        assert_eq!(receipt["gates"][0]["status"], "pass");
        assert_eq!(
            receipt["gates"][3]["reason"],
            "pit_observations_unavailable"
        );
        assert_eq!(receipt["counts"]["selected_observations"], 0);
    }

    #[test]
    fn invalid_shape_and_inconsistent_query_are_errors_not_coverage_claims() {
        for query in [b"[]".as_slice(), b"{", b"{}"] {
            assert!(evaluate(query, ROSTER, SNAPSHOT, 300).is_err());
        }
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["caller_rights"] = json!(true);
        assert!(evaluate(&serde_json::to_vec(&query).unwrap(), ROSTER, SNAPSHOT, 300).is_err());
        query.as_object_mut().unwrap().remove("caller_rights");
        query["observations"][0]["period_end_utc_s"] = json!(301);
        assert!(evaluate(&serde_json::to_vec(&query).unwrap(), ROSTER, SNAPSHOT, 300).is_err());
    }

    #[test]
    fn reference_explicitly_retains_later_delisted_member_without_selection_by_name() {
        let history = evidence(HISTORY, HISTORY_SHA256).unwrap();
        let members = history["members"].as_array().unwrap();
        assert_eq!(members.len(), 2);
        let later = members
            .iter()
            .find(|member| member["later_delisted"] == true)
            .unwrap();
        assert!(later["later_delisted_at_utc_s"].as_u64().unwrap() >= 400);
        assert_eq!(history["evidence_role"], "independent_of_submitted_roster");
        let receipt = evaluate(QUERY, ROSTER, SNAPSHOT, 300).unwrap();
        assert_eq!(receipt["counts"]["expected_members"], 2);
        assert_eq!(receipt["counts"]["selected_observations"], 2);
    }
}
