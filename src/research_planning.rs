//! Read-only next-action advice for the registered bundled synthetic recipes.
use crate::{
    policy, research_fixtures, research_portfolio_study, research_runs, research_service,
    research_weighted_difference, workspace,
};
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{json, value::RawValue, Value};
use std::collections::{BTreeMap, BTreeSet};

const MAX_BODY_BYTES: usize = 8192;
const MAX_CANDIDATES: usize = 3;
const MAX_REVIEWED_RUNS: usize = 64;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    #[serde(default)]
    include_source_clocks: bool,
    budget_units: u64,
    candidates: Vec<Box<RawValue>>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Candidate {
    candidate_id: String,
    fixture: String,
    mechanism: String,
    falsifying_observation: String,
}

fn statement(value: &str) -> bool {
    !value.trim().is_empty() && value.chars().count() <= 500 && !value.chars().any(char::is_control)
}

fn request(body: &[u8]) -> Result<(u64, Vec<Candidate>, bool)> {
    ensure!(body.len() <= MAX_BODY_BYTES, "invalid_input");
    let request: Request = research_service::request_object(body)?;
    ensure!(
        request.budget_units <= research_runs::OWNER_LIMIT
            && (1..=MAX_CANDIDATES).contains(&request.candidates.len()),
        "invalid_input"
    );
    let mut ids = BTreeSet::new();
    let mut candidates = Vec::with_capacity(request.candidates.len());
    for raw in request.candidates {
        let candidate: Candidate = research_service::request_object(raw.get().as_bytes())?;
        ensure!(
            (1..=64).contains(&candidate.candidate_id.len())
                && candidate
                    .candidate_id
                    .bytes()
                    .all(|byte| { byte.is_ascii_alphanumeric() || b"._:-".contains(&byte) })
                && ids.insert(candidate.candidate_id.clone())
                && research_fixtures::FIXTURES.contains(&candidate.fixture.as_str())
                && statement(&candidate.mechanism)
                && statement(&candidate.falsifying_observation),
            "invalid_input"
        );
        candidates.push(candidate);
    }
    Ok((
        request.budget_units,
        candidates,
        request.include_source_clocks,
    ))
}

fn recipe_identity(definition: &Value) -> Result<Value> {
    ensure!(
        definition["schema_version"] == 1
            && definition["scope"] == "synthetic_research_recipe"
            && definition["synthetic_only"] == true
            && definition["research_validated"] == false
            && definition["deployment_permitted"] == false
            && definition["execution_admission"]["units_per_attempt"] == 1,
        "integrity_failed"
    );
    let mut identity = serde_json::Map::new();
    for key in ["recipe", "inputs", "code", "environment"] {
        let digest = definition[key]["sha256"]
            .as_str()
            .context("integrity_failed")?;
        ensure!(
            digest.len() == 64
                && digest
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
            "integrity_failed"
        );
        identity.insert(key.into(), json!(digest));
    }
    Ok(Value::Object(identity))
}

#[derive(Serialize)]
struct AttemptRef {
    attempt: u64,
    status: String,
    manifest_sha256: Value,
    result_sha256: Value,
}

#[derive(Serialize)]
struct ExistingRun {
    run_id: String,
    definition_sha256: Value,
    status: String,
    same_recipe_version: bool,
    active_attempt: Value,
    attempts: Vec<AttemptRef>,
}

impl ExistingRun {
    fn reference(receipt: &Value, same_recipe_version: bool) -> Result<Self> {
        let mut attempts = Vec::new();
        for attempt in receipt["attempts"].as_array().context("integrity_failed")? {
            attempts.push(AttemptRef {
                attempt: attempt["attempt"].as_u64().context("integrity_failed")?,
                status: attempt["status"]
                    .as_str()
                    .context("integrity_failed")?
                    .to_owned(),
                manifest_sha256: attempt["manifest_sha256"].clone(),
                result_sha256: attempt["manifest"]["result_sha256"].clone(),
            });
        }
        Ok(Self {
            run_id: receipt["run_id"]
                .as_str()
                .context("integrity_failed")?
                .to_owned(),
            definition_sha256: receipt["definition_sha256"].clone(),
            status: receipt["status"]
                .as_str()
                .context("integrity_failed")?
                .to_owned(),
            same_recipe_version,
            active_attempt: receipt["active_attempt"]["attempt"].clone(),
            attempts,
        })
    }
}

fn candidate_action(existing: &[ExistingRun], available: u64) -> &'static str {
    let matching = || existing.iter().filter(|run| run.same_recipe_version);
    if matching().any(|run| {
        run.attempts
            .iter()
            .any(|attempt| attempt.status == "succeeded" && !attempt.result_sha256.is_null())
    }) {
        return "review_existing_result";
    }
    if matching().any(|run| matches!(run.status.as_str(), "queued" | "running")) {
        return "wait_for_existing_attempt";
    }
    if matching().any(|run| run.status == "awaiting_approval") {
        return "review_existing_submission";
    }
    if matching().next().is_some() {
        return "review_existing_attempts";
    }
    if !existing.is_empty() {
        return "review_recipe_version_change";
    }
    if available == 0 {
        return "insufficient_budget";
    }
    "propose_submission"
}

fn budget_limitation(candidates: &[Candidate]) -> &'static str {
    let paired = candidates
        .iter()
        .any(|candidate| research_portfolio_study::arm_name(&candidate.fixture).is_some());
    let grid = candidates
        .iter()
        .any(|candidate| research_weighted_difference::grid_member(&candidate.fixture).is_some());
    match (paired, grid) {
        (true, true) => "The budget is a read-only observation. A paired portfolio study needs two approvals, and a full factor grid needs three. Each invocation is one unit and requires its own approval, with no retries or shared reservation. No expected returns or candidate scores are estimated.",
        (true, false) => "The budget is a read-only observation. A paired portfolio study allows two separate one-unit invocations with individual approvals, no retries, and no shared reservation. No expected returns or candidate scores are estimated.",
        (false, true) => "The budget is a read-only observation. A full factor grid requires three separate one-unit invocations with individual approvals, no retries, and no shared reservation. No expected returns or candidate scores are estimated.",
        (false, false) => "The budget is a read-only observation, not a reservation. No expected returns or candidate scores are estimated.",
    }
}

fn receipt(
    policy_version: &str,
    request_sha256: &str,
    status: &str,
    action: &str,
    detail: Value,
    budget_limitation: &str,
) -> Value {
    json!({
        "schema_version":1,"scope":"synthetic_research_planning","policy_version":policy_version,
        "request_sha256":request_sha256,"status":status,"action":action,"detail":detail,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,
        "execution_authorized":false,"data_or_factor_adopted":false,"model_calls":0,"paid_api_cost_usd":0,
        "limitations":[
            "The mechanism and falsifying observation are caller declarations. A matching software result does not test them.",
            "The nine registered factor/replay recipes are this planner's entire inventory; component experiments are excluded. A proposal cannot submit, approve, spend, or retry.",
            budget_limitation
        ]
    })
}

/// The host supplies the authenticated owner and its read-only, query-only ledger connection.
pub(crate) fn plan(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(workspace::owner_valid(owner), "invalid_input");
    let (budget, candidates, include_source_clocks) = request(body)?;
    let policy_version = if include_source_clocks {
        "bounded-fixed-research-plan-v2"
    } else {
        "bounded-fixed-research-plan-v1"
    };
    let budget_limitation = budget_limitation(&candidates);
    let request_sha256 = policy::hash(body);
    let snapshot = db.unchecked_transaction()?;
    let run_ids = {
        let mut query =
            snapshot.prepare("SELECT id FROM runs WHERE owner=? ORDER BY id LIMIT ?")?;
        let rows = query.query_map((owner, MAX_REVIEWED_RUNS + 1), |row| {
            row.get::<_, String>(0)
        })?;
        rows.collect::<rusqlite::Result<Vec<_>>>()?
    };
    if run_ids.len() > MAX_REVIEWED_RUNS {
        return Ok(receipt(
            policy_version,
            &request_sha256,
            "blocked",
            "history_scan_limit",
            json!({"history_complete":false,"history_run_limit":MAX_REVIEWED_RUNS,"budget":null,"candidates":[]}),
            budget_limitation,
        ));
    }

    let mut identities = BTreeMap::new();
    for candidate in &candidates {
        if !identities.contains_key(candidate.fixture.as_str()) {
            let definition = research_fixtures::definition(
                "Synthetic planning identity",
                &candidate.fixture,
                1,
            )?;
            identities.insert(candidate.fixture.as_str(), recipe_identity(&definition)?);
        }
    }
    let mut by_fixture = BTreeMap::<String, Vec<ExistingRun>>::new();
    for run_id in &run_ids {
        // Validate the common owner ledger even for a different research family.
        // Its count and budget still apply; only supported factor recipes can
        // supply a planner identity or be treated as a duplicate candidate.
        let run = research_runs::read_receipt(&snapshot, owner, run_id)
            .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
        let definition = &run["definition"];
        let fixture = definition["fixture"].as_str().context("integrity_failed")?;
        if !research_fixtures::FIXTURES.contains(&fixture) {
            ensure!(
                research_fixtures::is_registered(fixture),
                "integrity_failed"
            );
            continue;
        }
        let identity = recipe_identity(definition)?;
        if let Some(current) = identities.get(fixture) {
            by_fixture
                .entry(fixture.to_owned())
                .or_default()
                .push(ExistingRun::reference(&run, identity == *current)?);
        }
    }
    let (reserved, spent) = research_runs::usage(&snapshot, owner, None)?;
    let remaining = research_runs::OWNER_LIMIT
        .checked_sub(reserved.checked_add(spent).context("integrity_failed")?)
        .context("integrity_failed")?;
    let available = remaining.min(budget);

    let mut first_id = BTreeMap::new();
    let mut suggestions = Vec::with_capacity(candidates.len());
    let mut possible = Vec::new();
    for candidate in &candidates {
        if let Some(previous) = first_id.get(candidate.fixture.as_str()) {
            suggestions.push(json!({"candidate":candidate,"action":"duplicate_candidate","same_recipe_as":previous}));
            continue;
        }
        first_id.insert(candidate.fixture.as_str(), candidate.candidate_id.as_str());
        let existing = by_fixture
            .get(candidate.fixture.as_str())
            .map(Vec::as_slice)
            .unwrap_or_default();
        let identity = &identities[candidate.fixture.as_str()];
        let clocks = match candidate.fixture.as_str() {
            "pit_ic_v1" | "pit_ic_late_v1" => {
                let checked = crate::asof::panel_clocks::evaluate(&candidate.fixture)
                    .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
                ensure!(
                    checked["inputs"]["fixture_inputs_sha256"] == identity["inputs"]
                        && matches!(checked["status"].as_str(), Some("ready" | "blocked")),
                    "integrity_failed"
                );
                Some(checked)
            }
            _ => None,
        };
        let (action, known_block) =
            if let Some(check) = clocks.as_ref().filter(|c| c["status"] == "blocked") {
                let rows = check["rows"].as_array().context("integrity_failed")?;
                if rows
                    .iter()
                    .any(|row| row["reason"] == "source_received_after_decision")
                {
                    (
                        "known_late_evidence_block",
                        Some("score_received_after_decision"),
                    )
                } else {
                    (
                        "source_clock_evidence_block",
                        Some("source_clock_evidence_block"),
                    )
                }
            } else {
                (candidate_action(existing, available), None)
            };
        if action == "propose_submission" {
            possible.push(candidate.candidate_id.as_str());
        }
        let mut suggestion = json!({"candidate":candidate,"action":action,
            "fixed_recipe_identity":identity,"known_block":known_block,
            "existing_runs":existing,"invocation_units_if_approved":(action=="propose_submission").then_some(1)});
        if let Some(clocks) = clocks.filter(|_| include_source_clocks) {
            suggestion["source_clocks"] = clocks;
        }
        suggestions.push(suggestion);
    }
    snapshot.commit()?;
    let action = match possible.len() {
        0 => "review_candidate_findings",
        1 => "consider_one_submission",
        _ => "human_choose_one_candidate",
    };
    Ok(receipt(
        policy_version,
        &request_sha256,
        "planned",
        action,
        json!({
            "history_complete":true,"history_run_limit":MAX_REVIEWED_RUNS,"history_run_count":run_ids.len(),
            "budget":{"owner_limit_units":research_runs::OWNER_LIMIT,"reserved_units":reserved,"spent_units":spent,
                "owner_remaining_units":remaining,"requested_units":budget,"available_units":available},
            "candidates":suggestions,"eligible_candidate_ids":possible
        }),
        budget_limitation,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::params;

    #[test]
    fn grid_planning_reports_one_unit_options_and_three_separate_approvals() {
        let db = database();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let candidates = research_weighted_difference::GRID_MEMBERS
            .map(|(fixture, key)| proposal(key, fixture))
            .to_vec();
        let value = advice(&db, "owner", 2, candidates.clone());
        assert_eq!(value["action"], "human_choose_one_candidate");
        assert_eq!(value["execution_authorized"], false);
        assert_eq!(value["detail"]["budget"]["available_units"], 2);
        assert_eq!(value["detail"]["budget"]["reserved_units"], 0);
        assert_eq!(
            value["detail"]["eligible_candidate_ids"],
            json!(["w11", "w22", "w12"])
        );
        let options = value["detail"]["candidates"].as_array().unwrap();
        for option in options {
            assert_eq!(option["action"], "propose_submission");
            assert_eq!(option["invocation_units_if_approved"], 1);
        }
        assert_ne!(
            options[0]["fixed_recipe_identity"],
            options[1]["fixed_recipe_identity"]
        );
        assert_ne!(
            options[1]["fixed_recipe_identity"],
            options[2]["fixed_recipe_identity"]
        );
        assert_ne!(
            options[0]["fixed_recipe_identity"],
            options[2]["fixed_recipe_identity"]
        );
        let limitation = value["limitations"][2].as_str().unwrap();
        assert!(
            limitation.contains("three separate one-unit invocations with individual approvals")
        );
        assert!(limitation.contains("no retries, and no shared reservation"));

        let zero = advice(&db, "owner", 0, candidates);
        assert_eq!(zero["detail"]["eligible_candidate_ids"], json!([]));
        let mixed = advice(
            &db,
            "owner",
            1,
            vec![
                proposal("w11", "factor_grid_11_v1"),
                proposal("baseline", "portfolio_study_baseline_v1"),
            ],
        );
        assert!(mixed["limitations"][2].as_str().unwrap().contains(
            "A paired portfolio study needs two approvals, and a full factor grid needs three."
        ));
        assert_eq!(db.total_changes(), 0);
    }

    #[test]
    fn portfolio_study_arms_are_separate_single_unit_suggestions() {
        let db = database();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let candidates = vec![
            proposal("baseline-arm", "portfolio_study_baseline_v1"),
            proposal("candidate-arm", "portfolio_study_candidate_v1"),
        ];
        let value = advice(&db, "owner", 2, candidates.clone());
        assert_eq!(value["action"], "human_choose_one_candidate");
        assert_eq!(
            value["detail"]["eligible_candidate_ids"],
            json!(["baseline-arm", "candidate-arm"])
        );
        let rows = &value["detail"]["candidates"];
        assert_ne!(
            rows[0]["fixed_recipe_identity"]["recipe"],
            rows[1]["fixed_recipe_identity"]["recipe"]
        );
        for row in rows.as_array().unwrap() {
            assert_eq!(row["action"], "propose_submission");
            assert_eq!(row["invocation_units_if_approved"], 1);
        }
        assert_eq!(value["detail"]["budget"]["available_units"], 2);
        assert_eq!(value["detail"]["budget"]["reserved_units"], 0);
        assert_eq!(value["execution_authorized"], false);
        assert!(value["limitations"][2]
            .as_str()
            .unwrap()
            .contains("no retries, and no shared reservation"));
        let no_budget = advice(&db, "owner", 0, candidates);
        assert_eq!(no_budget["detail"]["eligible_candidate_ids"], json!([]));
        assert_eq!(
            no_budget["detail"]["candidates"][0]["action"],
            "insufficient_budget"
        );
        assert_eq!(
            no_budget["detail"]["candidates"][1]["action"],
            "insufficient_budget"
        );
        let old = advice(&db, "owner", 1, vec![proposal("old", "portfolio_v1")]);
        assert_eq!(old["limitations"][2], "The budget is a read-only observation, not a reservation. No expected returns or candidate scores are estimated.");
        assert_eq!(db.total_changes(), 0);
    }

    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        db
    }

    fn proposal(id: &str, fixture: &str) -> Value {
        json!({"candidate_id":id,"fixture":fixture,
            "mechanism":"The fixed synthetic input is available by the decision.",
            "falsifying_observation":"A required score arrives after the decision cutoff."})
    }

    fn advice(db: &Connection, owner: &str, budget: u64, candidates: Vec<Value>) -> Value {
        plan(
            db,
            owner,
            &serde_json::to_vec(&json!({
                "budget_units":budget,"candidates":candidates
            }))
            .unwrap(),
        )
        .unwrap()
    }

    fn submit(db: &mut Connection, owner: &str, fixture: &str) -> Value {
        research_runs::submit(
            db,
            owner,
            &json!({"idempotency_key":"fixture","question":"Other research question",
            "fixture":fixture,"budget_units":2}),
        )
        .unwrap()
    }

    #[test]
    fn chooses_no_winner_between_equal_candidates_and_preserves_governance() {
        let db = database();
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let value = advice(
            &db,
            "owner",
            2,
            vec![
                proposal("ic", "pit_ic_v1"),
                proposal("portfolio", "portfolio_v1"),
                proposal("late", "pit_ic_late_v1"),
            ],
        );
        assert_eq!(value["action"], "human_choose_one_candidate");
        assert_eq!(
            value["detail"]["eligible_candidate_ids"],
            json!(["ic", "portfolio"])
        );
        assert_eq!(
            value["detail"]["candidates"][2]["action"],
            "known_late_evidence_block"
        );
        assert_eq!(value["detail"]["budget"]["spent_units"], 0);
        assert_eq!(value["execution_authorized"], false);
        assert_eq!(value["data_or_factor_adopted"], false);
        assert_eq!(db.total_changes(), 0);
    }

    #[test]
    fn source_clock_citations_preserve_v1_advice_and_owner_budget() {
        let db = database();
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let mut body = json!({"budget_units":1,"candidates":[
            proposal("late", "pit_ic_late_v1"), proposal("repeat", "pit_ic_late_v1"),
            proposal("timely", "pit_ic_v1")
        ]});
        let read = |body: &Value| plan(&db, "owner", &serde_json::to_vec(body).unwrap()).unwrap();
        let old = read(&body);
        assert_eq!(old["policy_version"], "bounded-fixed-research-plan-v1");
        body["include_source_clocks"] = json!(false);
        assert_eq!(old["detail"], read(&body)["detail"]);
        body["include_source_clocks"] = json!(true);
        let new = read(&body);
        assert_eq!(new["policy_version"], "bounded-fixed-research-plan-v2");
        assert_eq!(new["detail"]["eligible_candidate_ids"], json!(["timely"]));
        assert_eq!(new["detail"]["budget"], old["detail"]["budget"]);
        for (index, suggestion) in new["detail"]["candidates"]
            .as_array()
            .unwrap()
            .iter()
            .enumerate()
        {
            let mut v1 = suggestion.clone();
            let clocks = v1.as_object_mut().unwrap().remove("source_clocks");
            assert_eq!(v1, old["detail"]["candidates"][index]);
            if index == 1 {
                assert!(clocks.is_none());
            } else {
                let clocks = clocks.unwrap();
                assert_eq!(
                    clocks["inputs"]["fixture_inputs_sha256"],
                    v1["fixed_recipe_identity"]["inputs"]
                );
                let fixture = v1["candidate"]["fixture"].as_str().unwrap();
                assert_eq!(
                    clocks,
                    crate::asof::panel_clocks::evaluate(fixture).unwrap()
                );
            }
        }
        assert_eq!(db.total_changes(), 0);
    }

    #[test]
    fn owned_queue_blocks_duplicates_and_foreign_history_never_matches() {
        let mut db = database();
        let owned = submit(&mut db, "owner", "pit_ic_v1");
        let foreign = submit(&mut db, "other", "portfolio_v1");
        research_runs::approve(
            &mut db,
            "owner",
            owned["run_id"].as_str().unwrap(),
            owned["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let before = db.total_changes();
        let value = advice(
            &db,
            "owner",
            1,
            vec![
                proposal("ic", "pit_ic_v1"),
                proposal("repeat", "pit_ic_v1"),
                proposal("portfolio", "portfolio_v1"),
            ],
        );
        let candidates = &value["detail"]["candidates"];
        assert_eq!(value["action"], "consider_one_submission");
        assert_eq!(candidates[0]["action"], "wait_for_existing_attempt");
        assert_eq!(
            candidates[0]["existing_runs"][0]["definition_sha256"],
            owned["definition_sha256"]
        );
        assert_eq!(candidates[0]["existing_runs"][0]["active_attempt"], 1);
        assert_eq!(candidates[1]["same_recipe_as"], "ic");
        assert_eq!(candidates[2]["existing_runs"], json!([]));
        assert_eq!(value["detail"]["budget"]["reserved_units"], 1);
        assert!(!value
            .to_string()
            .contains(foreign["run_id"].as_str().unwrap()));
        assert_eq!(db.total_changes(), before);
        let no_budget = advice(&db, "owner", 0, vec![proposal("portfolio", "portfolio_v1")]);
        assert_eq!(
            no_budget["detail"]["candidates"][0]["action"],
            "insufficient_budget"
        );
    }

    #[test]
    fn pinned_late_attempt_returns_original_manifest_and_result_references() {
        let mut db = database();
        let submitted = submit(&mut db, "owner", "pit_ic_late_v1");
        let id = submitted["run_id"].as_str().unwrap();
        research_runs::approve(
            &mut db,
            "owner",
            id,
            submitted["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        assert!(research_runs::perform_next(&mut db).unwrap());
        let original = research_runs::read_receipt(&db, "owner", id).unwrap();
        assert_eq!(original["status"], "blocked");
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let value = advice(&db, "owner", 3, vec![proposal("late", "pit_ic_late_v1")]);
        let returned = &value["detail"]["candidates"][0]["existing_runs"][0]["attempts"][0];
        assert_eq!(returned["manifest_sha256"], original["manifest_sha256"]);
        assert_eq!(
            returned["result_sha256"],
            original["manifest"]["result_sha256"]
        );
        assert_eq!(value["detail"]["budget"]["spent_units"], 1);
        assert_eq!(value["detail"]["eligible_candidate_ids"], json!([]));
    }

    #[test]
    fn successful_fixed_recipe_avoids_a_duplicate_submission() {
        let mut db = database();
        let submitted = submit(&mut db, "owner", "pit_ic_v1");
        let id = submitted["run_id"].as_str().unwrap();
        research_runs::approve(
            &mut db,
            "owner",
            id,
            submitted["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        assert!(research_runs::perform_next(&mut db).unwrap());
        let original = research_runs::read_receipt(&db, "owner", id).unwrap();
        assert_eq!(original["status"], "succeeded");
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let value = advice(&db, "owner", 0, vec![proposal("ic", "pit_ic_v1")]);
        let candidate = &value["detail"]["candidates"][0];
        assert_eq!(candidate["action"], "review_existing_result");
        assert_eq!(
            candidate["existing_runs"][0]["attempts"][0]["manifest_sha256"],
            original["manifest_sha256"]
        );
        assert_eq!(value["detail"]["eligible_candidate_ids"], json!([]));
    }

    #[test]
    fn malformed_input_and_incomplete_history_fail_closed() {
        let db = database();
        for invalid in [
            br#"{"budget_units":1,"budget_units":1,"candidates":[]}"#.as_slice(),
            br#"{"budget_units":1,"candidates":[["x","pit_ic_v1","mechanism","check"]]}"#,
            br#"{"budget_units":1,"candidates":[{"candidate_id":"x","fixture":"pit_ic_v1","mechanism":"m","falsifying_observation":"o","path":"file"}]}"#,
        ] {
            assert!(plan(&db, "owner", invalid).unwrap_err().to_string().contains("invalid_input"));
        }
        let duplicate = json!({"budget_units":1,"candidates":[proposal("x","pit_ic_v1"),proposal("x","portfolio_v1")]});
        assert!(plan(&db, "owner", &serde_json::to_vec(&duplicate).unwrap()).is_err());
        for n in 0..=MAX_REVIEWED_RUNS {
            db.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated)
                VALUES (?1,'owner',?1,'marker','{}','marker',1,'awaiting_approval',0,0)", params![format!("{n:032x}")]).unwrap();
        }
        let value = advice(&db, "owner", 2, vec![proposal("ic", "pit_ic_v1")]);
        assert_eq!(value["status"], "blocked");
        assert_eq!(value["action"], "history_scan_limit");
        assert!(value["detail"]["budget"].is_null());
        assert_eq!(value["detail"]["candidates"], json!([]));
        let belongs_elsewhere = advice(&db, "other", 2, vec![proposal("ic", "pit_ic_v1")]);
        assert_eq!(belongs_elsewhere["action"], "consider_one_submission");
        db.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated)
                VALUES ('invalid','corrupt','k','marker','{}','marker',1,'awaiting_approval',0,0)", []).unwrap();
        let body = serde_json::to_vec(
            &json!({"budget_units":1,"candidates":[proposal("ic","pit_ic_v1")]}),
        )
        .unwrap();
        assert_eq!(
            plan(&db, "corrupt", &body).unwrap_err().to_string(),
            "integrity_failed"
        );
    }
}
