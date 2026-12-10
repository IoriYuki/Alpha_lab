//! Retrospective synthetic claim checks; no numerical worker or data admission.
use super::{
    objects, pit_ic::Query, select, universe::Roster, Named, ObservationKey, Snapshot, MAX_TIME,
};
use crate::{policy, research_fixtures, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Number, Value};

const CLAIMS: &str =
    include_str!("../../examples/research/source-admission/pit-score-clock-claims.synthetic.json");
const CLAIMS_SHA: &str = "f0a678d06e23a8841cb51dcda60b4889d4320d7c4e34c03dc69bfe5a729e067e";
const SCORE_SOURCE_SHA: &str = "1afb3fdf292245198c883b8ec0a4be16b3567771d4eb83b0afff47cb194449b2";
const ORIGINALS: [(&str, &str, &str, &str); 4] = [
    (
        "query",
        "examples/research/pit-ic/query.synthetic.json",
        include_str!("../../examples/research/pit-ic/query.synthetic.json"),
        "308c2a1f4658aa4fad6a2926617a73fb26e38a2a20bd9879094ce10db030ec9b",
    ),
    (
        "roster",
        "examples/research/pit-ic/roster.synthetic.json",
        include_str!("../../examples/research/pit-ic/roster.synthetic.json"),
        "647081e697bdc0ef072208a38feab83a9294dd4f96e27e8b237344474be4597b",
    ),
    (
        "scores",
        "examples/research/pit-ic/scores.synthetic.json",
        include_str!("../../examples/research/pit-ic/scores.synthetic.json"),
        SCORE_SOURCE_SHA,
    ),
    (
        "prices",
        "examples/research/pit-ic/prices.synthetic.json",
        include_str!("../../examples/research/pit-ic/prices.synthetic.json"),
        "b57df84927e72dc1a29ed3f958fd34b72b577e32012ac4af1b5fd98186ca2a6e",
    ),
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Claims {
    schema_version: u8,
    scope: String,
    provenance: String,
    purpose: String,
    universe_id: String,
    score_source_id: String,
    score_source_sha256: String,
    decision_utc_s: u64,
    #[serde(deserialize_with = "objects")]
    claims: Vec<Claim>,
    synthetic_only: bool,
    real_data_admitted: bool,
    research_validated: bool,
    deployment_permitted: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Claim {
    instrument: String,
    field: String,
    period_end_utc_s: u64,
    revision: u32,
    value: Number,
    available_utc_s: u64,
}
impl Claim {
    fn key(&self) -> ObservationKey {
        ObservationKey {
            instrument: self.instrument.clone(),
            field: self.field.clone(),
            period_end_utc_s: self.period_end_utc_s,
        }
    }
}

fn documents(fixture: &str, inputs: &Value) -> Result<(Query, Roster, Snapshot, Value)> {
    ensure!(
        matches!(fixture, "pit_ic_v1" | "pit_ic_late_v1"),
        "unsupported clock-claim fixture"
    );
    let docs = inputs["documents"]
        .as_array()
        .context("missing frozen documents")?;
    ensure!(
        docs.len() == ORIGINALS.len() && inputs["sha256"] == policy::digest(&json!(docs)),
        "fixture input digest mismatch"
    );
    let mut metadata = json!({"fixture_inputs_sha256":inputs["sha256"]});
    for (index, (slot, source, original, source_sha)) in ORIGINALS.into_iter().enumerate() {
        ensure!(
            policy::hash(original.as_bytes()) == source_sha,
            "original source pin drift"
        );
        let doc = &docs[index];
        let content = doc["content"]
            .as_str()
            .context("missing frozen source bytes")?;
        let actual_sha = match (fixture, slot) {
            ("pit_ic_late_v1", "query") => {
                "237bf891f559ef9a61dc0429dea1bc6d51483d44b04b48186e02505d72066d65"
            }
            ("pit_ic_late_v1", "scores") => {
                "8f9f7f5778e4d241db6fd5eda850fc8eb9f34cef31aa9e06759e8f03c44f49d6"
            }
            _ => source_sha,
        };
        ensure!(
            doc.as_object().is_some_and(|object| object.len() == 7)
                && doc["slot"] == slot
                && doc["source"] == source
                && doc["encoding"] == "utf-8"
                && doc["bytes"] == content.len()
                && doc["embedded_source_sha256"] == source_sha
                && doc["sha256"] == actual_sha
                && policy::hash(content.as_bytes()) == actual_sha,
            "frozen source binding mismatch"
        );
        // The full fixture hash also binds the price document, but neither its
        // content nor its metadata is exported by this score-clock diagnostic.
        if slot != "prices" {
            metadata[slot] =
                json!({"source":source,"sha256":actual_sha,"embedded_source_sha256":source_sha});
        }
    }
    let bytes = |index: usize| {
        docs[index]["content"]
            .as_str()
            .expect("checked content")
            .as_bytes()
    };
    let Named(query): Named<Query> = serde_json::from_slice(bytes(0))?;
    query.validate()?;
    ensure!(
        query.price_snapshot_sha256 == docs[3]["sha256"],
        "invalid frozen PIT query binding"
    );
    let roster = Roster::read_pinned(
        bytes(1),
        &query.roster_sha256,
        &query.roster_source_id,
        &query.universe_id,
    )?;
    let scores = Snapshot::read_pinned(
        bytes(2),
        &query.score_snapshot_sha256,
        &query.score_source_id,
    )?;
    Ok((query, roster, scores, metadata))
}

fn claims(query: &Query) -> Result<Claims> {
    ensure!(
        policy::hash(CLAIMS.as_bytes()) == CLAIMS_SHA,
        "fixed claim pin drift"
    );
    let Named(claims): Named<Claims> = serde_json::from_str(CLAIMS)?;
    ensure!(
        claims.schema_version == 1
            && claims.scope == "synthetic_pit_score_clock_claims"
            && claims.provenance == PROVENANCE
            && claims.purpose == "retrospective_synthetic_metadata_only"
            && claims.universe_id == query.universe_id
            && claims.score_source_id == query.score_source_id
            && claims.score_source_sha256 == SCORE_SOURCE_SHA
            && claims.decision_utc_s == query.decision_utc_s
            && claims.synthetic_only
            && !claims.real_data_admitted
            && !claims.research_validated
            && !claims.deployment_permitted
            && claims.claims.len() == 3,
        "fixed claim context mismatch"
    );
    for claim in &claims.claims {
        claim.key().validate()?;
        ensure!(
            claim.revision > 0 && claim.available_utc_s <= MAX_TIME,
            "invalid claim clock or revision"
        );
    }
    Ok(claims)
}

fn row(query: &Query, member: &str, claims: &[Claim], snapshot: &Snapshot) -> Value {
    let key = ObservationKey {
        instrument: member.into(),
        field: query.score_field.clone(),
        period_end_utc_s: query.score_period_end_utc_s,
    };
    let candidates: Vec<_> = snapshot
        .records
        .iter()
        .filter(|record| record.key == key)
        .collect();
    let (selection, selected) = select(&candidates, query.decision_utc_s);
    let matching: Vec<_> = claims
        .iter()
        .filter(|claim| claim.instrument == member)
        .collect();
    let claim = (matching.len() == 1).then(|| matching[0]);
    let mut result = json!({"instrument":member,"field":key.field,"period_end_utc_s":key.period_end_utc_s,
        "claimed_revision":claim.map(|claim|claim.revision),"selected_revision":selected.map(|record|record.revision),
        "claimed_available_utc_s":claim.map(|claim|claim.available_utc_s),
        "source_published_utc_s":null,"source_received_utc_s":null,"source_available_utc_s":null,
        "pit_selection":selection,"status":"blocked","reason":null,"clock_relation":"unknown"});
    let reason = (|| -> Option<&'static str> {
        if matching.is_empty() {
            return Some("claim_missing");
        }
        if matching.len() != 1 {
            return Some("claim_ambiguous");
        }
        let claim = claim.expect("unique claim");
        if claim.key() != key {
            return Some("claim_identity_mismatch");
        }
        if candidates.is_empty() {
            return Some("source_missing");
        }
        let revisions: Vec<_> = candidates
            .iter()
            .copied()
            .filter(|record| record.revision == claim.revision)
            .collect();
        let record = if let Some(visible) = selected.filter(|r| r.revision == claim.revision) {
            visible
        } else {
            let Some(first) = revisions.first().copied() else {
                return Some("claim_revision_mismatch");
            };
            // No visible record identifies one original. Cite clocks only if
            // every record for this revision agrees on their provenance.
            if revisions.iter().any(|r| {
                r.published_at_utc_s != first.published_at_utc_s
                    || r.received_at_utc_s != first.received_at_utc_s
            }) {
                return Some("source_revision_clocks_ambiguous");
            }
            first
        };
        result["source_published_utc_s"] = json!(record.published_at_utc_s);
        result["source_received_utc_s"] = json!(record.received_at_utc_s);
        let available = record
            .published_at_utc_s
            .zip(record.received_at_utc_s)
            .map(|(p, r)| p.max(r));
        result["source_available_utc_s"] = json!(available);
        if let Some(available) = available {
            result["clock_relation"] = json!(if claim.available_utc_s < available {
                "early"
            } else if claim.available_utc_s > available {
                "conservative"
            } else {
                "exact"
            });
        }
        let (Some(published), Some(received)) =
            (record.published_at_utc_s, record.received_at_utc_s)
        else {
            return Some("source_clock_unknown");
        };
        if published > query.decision_utc_s {
            return Some("source_published_after_decision");
        }
        if received > query.decision_utc_s {
            return Some("source_received_after_decision");
        }
        if selection != "selected" {
            return Some(selection);
        }
        if selected.is_none_or(|selected| selected.revision != claim.revision) {
            return Some("selected_revision_mismatch");
        }
        // Only discuss payload/state after both source clocks and the original
        // PIT selector admit it. Late/unknown values cannot affect the reason.
        if record.value.as_ref() != Some(&claim.value) {
            return Some("claim_value_mismatch");
        }
        if claim.available_utc_s < published.max(received) {
            return Some("claim_precedes_source_availability");
        }
        if claim.available_utc_s > query.decision_utc_s {
            return Some("claimed_available_after_decision");
        }
        None
    })();
    result["reason"] = json!(reason);
    result["status"] = json!(if reason.is_none() { "ready" } else { "blocked" });
    result
}

fn compare(query: &Query, roster: &Roster, scores: &Snapshot, claims: &Claims) -> Result<Value> {
    let availability = roster.availability(query.decision_utc_s);
    let visible = availability == "eligible";
    let mut rows = Vec::new();
    if visible {
        ensure!(
            claims
                .claims
                .iter()
                .all(|claim| roster.members.contains(&claim.instrument)),
            "claim outside decision roster"
        );
        for member in &roster.members {
            rows.push(row(query, member, &claims.claims, scores));
        }
    }
    let ready = rows.iter().filter(|row| row["status"] == "ready").count();
    Ok(
        json!({"status":if visible && ready==roster.members.len() {"ready"} else {"blocked"},
        "roster_status":availability,"counts":{"required_members":visible.then_some(roster.members.len()),
            "claim_rows":claims.claims.len(),"ready_rows":ready,"blocked_rows":rows.len()-ready},"rows":rows}),
    )
}

/// Only two compiler-owned retrospective scenarios are accepted. No source
/// paths, pins, claims, cutoffs or observation values can be supplied by callers.
pub fn evaluate(fixture: &str) -> Result<Value> {
    ensure!(
        matches!(fixture, "pit_ic_v1" | "pit_ic_late_v1"),
        "unsupported clock-claim fixture"
    );
    let inputs = research_fixtures::fixture_inputs(fixture)?;
    let (query, roster, scores, metadata) = documents(fixture, &inputs)?;
    let claims = claims(&query)?;
    let mut report = compare(&query, &roster, &scores, &claims)?;
    report.as_object_mut().expect("fixed report").extend(json!({"schema_version":1,
        "scope":"synthetic_pit_score_clock_claims","policy_version":"pit-score-clock-claims-v1",
        "fixture":fixture,"decision_utc_s":query.decision_utc_s,"inputs":metadata,"claims_sha256":CLAIMS_SHA,
        "synthetic_only":true,"real_data_admitted":false,"research_validated":false,"deployment_permitted":false})
        .as_object().expect("fixed metadata").clone());
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn setup() -> (Query, Roster, Snapshot, Claims) {
        let inputs = research_fixtures::fixture_inputs("pit_ic_v1").unwrap();
        let (query, roster, scores, _) = documents("pit_ic_v1", &inputs).unwrap();
        let claims = claims(&query).unwrap();
        (query, roster, scores, claims)
    }

    fn scores(edit: impl FnOnce(&mut Value)) -> Snapshot {
        let mut document: Value = serde_json::from_str(ORIGINALS[2].2).unwrap();
        edit(&mut document);
        let raw = serde_json::to_vec(&document).unwrap();
        Snapshot::read_pinned(&raw, &policy::hash(&raw), "SYNTHETIC_PIT_SCORE_SOURCE").unwrap()
    }

    fn a_row(snapshot: &Snapshot) -> Value {
        let (query, _, _, claims) = setup();
        row(&query, "SYNTHETIC_A", &claims.claims, snapshot)
    }

    fn no_values(value: &Value) {
        match value {
            Value::Object(object) => {
                for (key, value) in object {
                    assert!(
                        !["value", "content", "prices", "labels", "panel"].contains(&key.as_str())
                    );
                    no_values(value);
                }
            }
            Value::Array(values) => values.iter().for_each(no_values),
            _ => {}
        }
    }

    #[test]
    fn fixed_scenarios_bind_actual_and_embedded_sources_without_payloads() {
        let timely = evaluate("pit_ic_v1").unwrap();
        let late = evaluate("pit_ic_late_v1").unwrap();
        assert_eq!(timely["status"], "ready");
        assert_eq!(
            timely["counts"],
            json!({"required_members":3,"claim_rows":3,"ready_rows":3,"blocked_rows":0})
        );
        assert_eq!(
            late["counts"],
            json!({"required_members":3,"claim_rows":3,"ready_rows":2,"blocked_rows":1})
        );
        let a = &late["rows"][0];
        assert_eq!(a["source_received_utc_s"], 301);
        assert_eq!(a["source_available_utc_s"], 301);
        assert_eq!(a["claimed_available_utc_s"], 210);
        assert_eq!(a["reason"], "source_received_after_decision");
        assert_eq!(a["pit_selection"], "no_visible_revision");
        assert_eq!(a["selected_revision"], Value::Null);
        assert_eq!(a["clock_relation"], "early");
        assert_eq!(
            late["rows"][2]["instrument"],
            "SYNTHETIC_C_DELISTED_AFTER_300"
        );
        for index in [1, 2] {
            assert_eq!(late["rows"][index]["status"], "ready");
            assert_eq!(late["rows"][index]["clock_relation"], "exact");
        }
        assert_eq!(timely["inputs"]["scores"]["sha256"], SCORE_SOURCE_SHA);
        assert_eq!(
            late["inputs"]["scores"]["embedded_source_sha256"],
            SCORE_SOURCE_SHA
        );
        assert_ne!(late["inputs"]["scores"]["sha256"], SCORE_SOURCE_SHA);
        assert_ne!(
            late["inputs"]["fixture_inputs_sha256"],
            timely["inputs"]["fixture_inputs_sha256"]
        );
        assert_eq!(timely["claims_sha256"], policy::hash(CLAIMS.as_bytes()));
        for report in [&timely, &late] {
            no_values(report);
            assert_eq!(report["synthetic_only"], true);
            for flag in [
                "real_data_admitted",
                "research_validated",
                "deployment_permitted",
            ] {
                assert_eq!(report[flag], false);
            }
        }
    }

    #[test]
    fn fixed_bindings_reject_rehashed_substitution_and_unknown_fixture() {
        let mut inputs = research_fixtures::fixture_inputs("pit_ic_v1").unwrap();
        let doc = &mut inputs["documents"][2];
        let replaced = doc["content"]
            .as_str()
            .unwrap()
            .replace("\"value\": 1", "\"value\": 9");
        doc["content"] = json!(replaced);
        doc["bytes"] = json!(replaced.len());
        doc["sha256"] = json!(policy::hash(replaced.as_bytes()));
        inputs["sha256"] = json!(policy::digest(&inputs["documents"]));
        assert!(documents("pit_ic_v1", &inputs).is_err());
        assert!(evaluate("portfolio_v1").is_err());
    }

    #[test]
    fn missing_conflicting_unknown_and_withdrawn_records_stay_blocked() {
        let missing = scores(|document| {
            document["records"].as_array_mut().unwrap().remove(0);
        });
        assert_eq!(a_row(&missing)["reason"], "source_missing");
        let conflicting = scores(|document| {
            let mut duplicate = document["records"][0].clone();
            duplicate["value"] = json!(9);
            document["records"].as_array_mut().unwrap().push(duplicate);
        });
        assert_eq!(a_row(&conflicting)["reason"], "conflicting_revision");
        for clock in ["published_at_utc_s", "received_at_utc_s"] {
            let unknown = scores(|document| document["records"][0][clock] = Value::Null);
            assert_eq!(a_row(&unknown)["reason"], "source_clock_unknown");
        }
        let withdrawn = scores(|document| {
            document["records"][0]["state"] = json!("withdrawn");
            document["records"][0]["value"] = Value::Null;
        });
        assert_eq!(a_row(&withdrawn)["reason"], "withdrawn");
        for (state, received, expected) in [
            ("withdrawn", json!(210), "withdrawn"),
            ("value", Value::Null, "unknown_clock"),
        ] {
            let newer = scores(|document| {
                let mut revision = document["records"][0].clone();
                revision["revision"] = json!(2);
                revision["state"] = json!(state);
                revision["received_at_utc_s"] = received;
                if state == "withdrawn" {
                    revision["value"] = Value::Null;
                }
                document["records"].as_array_mut().unwrap().push(revision);
            });
            assert_eq!(a_row(&newer)["reason"], expected);
        }
    }

    #[test]
    fn two_invisible_records_cannot_supply_an_arbitrary_receipt_clock() {
        let mut rows = Vec::new();
        for (left, right) in [(301, 305), (305, 301)] {
            let source = scores(|document| {
                document["records"][0]["received_at_utc_s"] = json!(left);
                let mut other = document["records"][0].clone();
                other["received_at_utc_s"] = json!(right);
                document["records"].as_array_mut().unwrap().push(other);
            });
            rows.push(a_row(&source));
        }
        assert_eq!(rows[0], rows[1]);
        assert_eq!(rows[0]["reason"], "source_revision_clocks_ambiguous");
        assert_eq!(rows[0]["status"], "blocked");
        assert!(rows[0]["source_received_utc_s"].is_null());
    }

    #[test]
    fn unavailable_source_payloads_cannot_change_the_clock_reason() {
        for value in [json!(1), json!(999), Value::Null] {
            for received in [json!(301), Value::Null] {
                let source = scores(|document| {
                    document["records"][0]["received_at_utc_s"] = received.clone();
                    document["records"][0]["state"] = json!(if value.is_null() {
                        "withdrawn"
                    } else {
                        "value"
                    });
                    document["records"][0]["value"] = value.clone();
                });
                let report = a_row(&source);
                assert_eq!(
                    report["reason"],
                    if received.is_null() {
                        "source_clock_unknown"
                    } else {
                        "source_received_after_decision"
                    }
                );
                no_values(&report);
            }
        }
    }

    #[test]
    fn value_revision_and_identity_bindings_are_required_after_visibility() {
        let changed = scores(|document| document["records"][0]["value"] = json!(9));
        assert_eq!(a_row(&changed)["reason"], "claim_value_mismatch");
        let (query, _, snapshot, mut claims) = setup();
        claims.claims[0].revision = 2;
        assert_eq!(
            row(&query, "SYNTHETIC_A", &claims.claims, &snapshot)["reason"],
            "claim_revision_mismatch"
        );
        claims.claims[0].revision = 1;
        claims.claims[0].field = "other_score".into();
        assert_eq!(
            row(&query, "SYNTHETIC_A", &claims.claims, &snapshot)["reason"],
            "claim_identity_mismatch"
        );
        let newer = scores(|document| {
            let mut revision = document["records"][0].clone();
            revision["revision"] = json!(2);
            document["records"].as_array_mut().unwrap().push(revision);
        });
        assert_eq!(a_row(&newer)["reason"], "selected_revision_mismatch");
    }

    #[test]
    fn conservative_claims_must_still_precede_decision_and_cover_every_member() {
        let (query, roster, scores, mut claims) = setup();
        for (clock, relation, reason) in [
            (250, "conservative", None),
            (
                301,
                "conservative",
                Some("claimed_available_after_decision"),
            ),
            (200, "early", Some("claim_precedes_source_availability")),
        ] {
            claims.claims[0].available_utc_s = clock;
            let report = row(&query, "SYNTHETIC_A", &claims.claims, &scores);
            assert_eq!(report["clock_relation"], relation);
            assert_eq!(report["reason"], json!(reason));
        }
        claims.claims[0].available_utc_s = 210;
        claims.claims.pop();
        let missing = compare(&query, &roster, &scores, &claims).unwrap();
        assert_eq!(missing["status"], "blocked");
        assert_eq!(
            missing["counts"],
            json!({"required_members":3,"claim_rows":2,"ready_rows":2,"blocked_rows":1})
        );
        assert_eq!(missing["rows"][2]["reason"], "claim_missing");
        let duplicate = super::claims(&query).unwrap().claims.remove(0);
        claims.claims.push(duplicate);
        assert_eq!(
            row(&query, "SYNTHETIC_A", &claims.claims, &scores)["reason"],
            "claim_ambiguous"
        );
    }

    #[test]
    fn unavailable_roster_never_releases_member_rows() {
        let (query, _, scores, claims) = setup();
        for (clock, expected) in [
            (Value::Null, "unknown_clock"),
            (json!(301), "not_yet_available"),
        ] {
            let mut source: Value = serde_json::from_str(ORIGINALS[1].2).unwrap();
            source["received_at_utc_s"] = clock;
            let raw = serde_json::to_vec(&source).unwrap();
            let roster = Roster::read_pinned(
                &raw,
                &policy::hash(&raw),
                &query.roster_source_id,
                &query.universe_id,
            )
            .unwrap();
            let report = compare(&query, &roster, &scores, &claims).unwrap();
            assert_eq!(report["roster_status"], expected);
            assert_eq!(report["status"], "blocked");
            assert_eq!(report["rows"], json!([]));
            assert_eq!(
                report["counts"],
                json!({"required_members":null,"claim_rows":3,"ready_rows":0,"blocked_rows":0})
            );
        }
    }
}
