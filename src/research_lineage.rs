//! Locate historical attempts by their archived score input and data documents.
use crate::{
    policy, research_factor_identity as factor,
    research_history::{present, project_record, scan_page, PageOptions},
    research_runs, research_service, workspace,
};
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const CURSOR: &str = "factor-history-v1";
use crate::research_fixtures::FIXTURES;

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Reference {
    RunId(String),
    Fixture(String),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    anchor: Reference,
    #[serde(default, deserialize_with = "present")]
    match_on: Option<String>,
    #[serde(default, deserialize_with = "present")]
    status: Option<String>,
    #[serde(default, deserialize_with = "present")]
    limit: Option<usize>,
    #[serde(default, deserialize_with = "present")]
    cursor: Option<String>,
}

pub(crate) fn search(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(
        workspace::owner_valid(owner) && body.len() <= 4096,
        "invalid_input"
    );
    let request: Request = research_service::request_object(body)?;
    let mode = request.match_on.as_deref().unwrap_or("factor_and_data");
    let status = request.status.as_deref();
    let limit = request.limit.unwrap_or(10);
    ensure!(
        matches!(mode, "factor" | "factor_and_data")
            && (1..=20).contains(&limit)
            && matches!(
                status,
                None | Some("succeeded" | "blocked" | "failed" | "interrupted" | "cancelled")
            ),
        "invalid_input"
    );

    let tx = db.unchecked_transaction()?;
    let (reference, definition_sha) = match &request.anchor {
        Reference::Fixture(fixture) => {
            ensure!(FIXTURES.contains(&fixture.as_str()), "invalid_input");
            (factor::for_fixture(fixture)?, Value::Null)
        }
        Reference::RunId(id) => {
            ensure!(workspace::valid_id(id), "invalid_input");
            let run = research_runs::read_receipt(&tx, owner, id)?;
            let fixture = run["definition"]["fixture"]
                .as_str()
                .context("integrity_failed")?;
            ensure!(FIXTURES.contains(&fixture), "unsupported_recipe");
            (
                factor::identity(&run["definition"])?,
                run["definition_sha256"].clone(),
            )
        }
    };
    // Use the finite recipe catalog to narrow the SQL query. Every emitted
    // hit must additionally verify against its own frozen byte descriptors.
    let mut fixtures = Vec::new();
    for fixture in FIXTURES {
        let candidate = factor::for_fixture(fixture)?;
        if reference["factor_sha256"] == candidate["factor_sha256"]
            && (mode == "factor"
                || reference["data_version"]["sha256"] == candidate["data_version"]["sha256"])
        {
            fixtures.push(fixture.to_owned());
        }
    }
    let filters = json!({"match_on":mode,"status":status,"limit":limit});
    let context = policy::digest(
        &json!({"owner":owner,"version":CURSOR,"anchor":request.anchor,
        "anchor_definition_sha256":definition_sha,"factor":reference["factor_sha256"],
        "data":reference["data_version"]["sha256"],"filters":filters}),
    );
    let mut page = scan_page(
        &tx,
        owner,
        PageOptions {
            version: CURSOR,
            context: &context,
            cursor: request.cursor.as_deref(),
            limit,
            fixtures: Some(&fixtures),
            status,
            terms: &BTreeSet::new(),
            literal: None,
        },
        |run, candidate, _| {
            let identity = factor::identity(&run["definition"]).context("integrity_failed")?;
            let same_data =
                reference["data_version"]["sha256"] == identity["data_version"]["sha256"];
            ensure!(
                identity["factor_sha256"] == reference["factor_sha256"]
                    && (mode == "factor" || same_data),
                "integrity_failed"
            );
            let mut row = project_record(run, candidate)?;
            let mut reason = vec![
                if identity["formula_status"] == "known_fixed_expression" {
                    "same_source_qualified_formula_and_parameters"
                } else {
                    "same_source_qualified_factor"
                },
                if same_data {
                    "same_data_version"
                } else {
                    "different_data_version"
                },
            ];
            if status.is_some() {
                reason.push("attempt_status");
            }
            row["reason"] = json!(reason);
            row["factor_identity"] = identity;
            row["same_data_version"] = json!(same_data);
            Ok(row)
        },
    )?;
    page["scope"] = json!("synthetic_factor_history");
    page["anchor"] = json!(request.anchor);
    page["anchor_definition_sha256"] = definition_sha;
    page["identity"] = reference.clone();
    page["filters"] = filters;
    page["cursor_version"] = json!(CURSOR);
    page["matching"] = json!({"level":reference["matching_level"],"formula_status":reference["formula_status"],"automatic_reuse":false});
    page["limitations"]=json!([
        "Coverage is limited to the registered synthetic recipes with verifiable archived inputs. An empty page says nothing about other data sources or unregistered factors.",
        "Different labels can refer to the same input or fixed formula. The identity states whether a generating expression is archived; economic equivalence is not established.",
        "A shared data version binds the non-query original bytes. Compare the selected attempts separately for time, cost, version and budget compatibility."
    ]);
    ensure!(
        policy::canonical(&page).len() <= 256 * 1024,
        "integrity_failed"
    );
    tx.commit()?;
    Ok(page)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grid_lineage_matches_11_to_standalone_without_merging_other_weights() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let standalone = cancelled(&mut db, "weighted_difference_v1");
        let w11 = cancelled(&mut db, "factor_grid_11_v1");
        let w22 = cancelled(&mut db, "factor_grid_22_v1");
        let w12 = cancelled(&mut db, "factor_grid_12_v1");
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let before = db.total_changes();
        let get = |anchor: Value| {
            let body = json!({"anchor":anchor,"match_on":"factor_and_data","status":"cancelled"});
            search(&db, "owner", policy::canonical(&body).as_bytes()).unwrap()
        };
        let original = get(json!({"fixture":"weighted_difference_v1"}));
        let same = get(json!({"run_id":w11}));
        let other_22 = get(json!({"fixture":"factor_grid_22_v1"}));
        let other_12 = get(json!({"fixture":"factor_grid_12_v1"}));
        assert_eq!(original["identity"], same["identity"]);
        for receipt in [&original, &same] {
            let ids = receipt["matches"]
                .as_array()
                .unwrap()
                .iter()
                .map(|item| item["run_id"].as_str().unwrap())
                .collect::<Vec<_>>();
            assert_eq!(ids, vec![w11.as_str(), standalone.as_str()]);
            for item in receipt["matches"].as_array().unwrap() {
                assert_eq!(item["same_data_version"], true);
                assert_eq!(
                    item["reason"][0],
                    "same_source_qualified_formula_and_parameters"
                );
            }
        }
        for (receipt, id) in [(&other_22, w22), (&other_12, w12)] {
            assert_eq!(receipt["matches"].as_array().unwrap().len(), 1);
            assert_eq!(receipt["matches"][0]["run_id"], id);
            assert_eq!(
                receipt["identity"]["data_version"],
                original["identity"]["data_version"]
            );
            assert_ne!(
                receipt["identity"]["factor_sha256"],
                original["identity"]["factor_sha256"]
            );
        }
        assert_ne!(
            other_22["identity"]["factor_sha256"],
            other_12["identity"]["factor_sha256"]
        );
        assert_eq!(db.total_changes(), before);
    }

    #[test]
    fn study_anchors_preserve_each_score_field_and_the_shared_data_version() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let old_id = cancelled(&mut db, "portfolio_v1");
        let baseline_id = cancelled(&mut db, "portfolio_study_baseline_v1");
        let candidate_id = cancelled(&mut db, "portfolio_study_candidate_v1");
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let before = db.total_changes();
        let get = |fixture| {
            let body = json!({"anchor":{"fixture":fixture},"match_on":"factor_and_data"});
            search(&db, "owner", policy::canonical(&body).as_bytes()).unwrap()
        };
        let baseline = get("portfolio_study_baseline_v1");
        let candidate = get("portfolio_study_candidate_v1");
        let portfolio = get("portfolio_v1");
        for (result, id) in [
            (&baseline, baseline_id),
            (&candidate, candidate_id),
            (&portfolio, old_id),
        ] {
            assert_eq!(result["matches"].as_array().unwrap().len(), 1);
            assert_eq!(result["matches"][0]["run_id"], id);
            assert_eq!(result["matches"][0]["same_data_version"], true);
            assert_eq!(
                result["matching"]["formula_status"],
                "upstream_generation_unknown"
            );
            assert_eq!(result["matching"]["level"], "source_qualified_score_input");
        }
        assert_eq!(baseline["identity"]["factor_ast"]["field"], "baseline");
        assert_eq!(
            candidate["identity"]["factor_ast"]["field"],
            "baseline_plus_fixed_overlay"
        );
        assert_ne!(
            baseline["identity"]["factor_sha256"],
            candidate["identity"]["factor_sha256"]
        );
        assert_eq!(
            baseline["identity"]["data_version"],
            candidate["identity"]["data_version"]
        );
        assert_ne!(
            baseline["identity"]["data_version"],
            portfolio["identity"]["data_version"]
        );
        assert_eq!(db.total_changes(), before);
    }

    fn cancelled(db: &mut Connection, fixture: &str) -> String {
        let key = crate::research_portfolio_study::arm_name(fixture)
            .or_else(|| crate::research_weighted_difference::grid_member(fixture))
            .map(|member| format!("lineage-study.{member}"))
            .unwrap_or_else(|| fixture.to_owned());
        let run=research_runs::submit(db,"owner",&json!({"idempotency_key":key,"question":"Same display name","fixture":fixture,"budget_units":1})).unwrap();
        let id = run["run_id"].as_str().unwrap();
        let sha = run["definition_sha256"].as_str().unwrap();
        research_runs::approve(db, "owner", id, sha).unwrap();
        research_runs::cancel(db, "owner", id, sha, 1).unwrap();
        id.to_owned()
    }
    #[test]
    fn weighted_lineage_declares_known_formula_without_merging_stored_score_inputs() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let old = cancelled(&mut db, "pit_ic_v1");
        let generated = cancelled(&mut db, "weighted_difference_v1");
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let changes = db.total_changes();
        let request = json!({"anchor":{"fixture":"weighted_difference_v1"},"match_on":"factor","status":"cancelled"});
        let found = search(&db, "owner", policy::canonical(&request).as_bytes()).unwrap();
        assert_eq!(
            found["matching"]["formula_status"],
            "known_fixed_expression"
        );
        assert_eq!(found["matches"].as_array().unwrap().len(), 1);
        assert_eq!(found["matches"][0]["run_id"], generated);
        assert_eq!(
            found["matches"][0]["reason"][0],
            "same_source_qualified_formula_and_parameters"
        );
        let old_request = json!({"anchor":{"run_id":old},"match_on":"factor"});
        let previous = search(&db, "owner", policy::canonical(&old_request).as_bytes()).unwrap();
        assert_eq!(
            previous["matching"]["formula_status"],
            "upstream_generation_unknown"
        );
        assert_eq!(previous["matches"].as_array().unwrap().len(), 1);
        assert_eq!(previous["matches"][0]["run_id"], old);
        assert_eq!(db.total_changes(), changes);
    }
}
