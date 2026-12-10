//! Owner-scoped retrieval over immutable terminal attempts, never semantic search.
use crate::{
    policy, research_portfolio_study, research_runs, research_service,
    research_weighted_difference, workspace,
};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Deserializer};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const SCAN_LIMIT: usize = 512;
const BATCH: usize = 64;
const CURSOR_VERSION: &str = "history-v1";
pub(super) fn present<'de, D, T>(deserializer: D) -> std::result::Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(deserializer).map(Some)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    #[serde(default, deserialize_with = "present")]
    query: Option<String>,
    #[serde(default, deserialize_with = "present")]
    fixture: Option<String>,
    #[serde(default, deserialize_with = "present")]
    status: Option<String>,
    #[serde(default, deserialize_with = "present")]
    match_mode: Option<String>,
    #[serde(default, deserialize_with = "present")]
    limit: Option<u64>,
    #[serde(default, deserialize_with = "present")]
    cursor: Option<String>,
}
fn text(s: &str, max: usize) -> bool {
    !s.trim().is_empty() && s.chars().count() <= max && !s.chars().any(char::is_control)
}
fn terms(s: &str) -> BTreeSet<String> {
    s.split(|c: char| !c.is_alphanumeric())
        .filter(|s| !s.is_empty())
        .map(str::to_lowercase)
        .collect()
}
fn code(v: &Value) -> Result<Option<&str>> {
    if v.is_null() {
        return Ok(None);
    }
    let s = v.as_str().context("integrity_failed")?;
    ensure!(
        !s.is_empty()
            && s.len() <= 80
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_:-".contains(&c)),
        "integrity_failed"
    );
    Ok(Some(s))
}
#[derive(Clone)]
struct Anchor {
    rowid: u64,
    run_id: String,
    attempt: u64,
}
fn cursor(version: &str, context: &str, snapshot: &Anchor, before: &Anchor) -> String {
    format!(
        "{version}:{context}:{}:{}:{}:{}",
        snapshot.run_id, snapshot.attempt, before.run_id, before.attempt
    )
}
fn anchor(db: &Connection, owner: &str, id: &str, attempt: &str) -> Result<Anchor> {
    ensure!(
        id.len() == 32
            && id
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid_input"
    );
    let n = attempt
        .parse::<u64>()
        .map_err(|_| anyhow::anyhow!("invalid_input"))?;
    ensure!(
        (1..=30).contains(&n) && n.to_string() == attempt,
        "invalid_input"
    );
    let rowid = db
        .query_row(
            "SELECT a.rowid
         FROM runs r
         JOIN run_attempts a ON a.run_id = r.id
         WHERE r.owner = ? AND r.id = ? AND a.attempt = ? AND a.rowid > 0",
            params![owner, id, n],
            |r| r.get(0),
        )
        .optional()?
        .context("invalid_input")?;
    Ok(Anchor {
        rowid,
        run_id: id.to_owned(),
        attempt: n,
    })
}
fn resume(
    db: &Connection,
    owner: &str,
    value: &str,
    version: &str,
    context: &str,
) -> Result<(Anchor, Anchor)> {
    ensure!(value.len() <= 256, "invalid_input");
    let parts: Vec<_> = value.split(':').collect();
    ensure!(
        parts.len() == 6 && parts[0] == version && parts[1] == context,
        "invalid_input"
    );
    let snapshot = anchor(db, owner, parts[2], parts[3])?;
    let before = anchor(db, owner, parts[4], parts[5])?;
    ensure!(
        before.rowid <= snapshot.rowid && value == cursor(version, context, &snapshot, &before),
        "invalid_input"
    );
    Ok((snapshot, before))
}
pub(super) struct Candidate {
    rowid: u64,
    run_id: String,
    attempt: u64,
    question: String,
}
impl Candidate {
    fn anchor(&self) -> Anchor {
        Anchor {
            rowid: self.rowid,
            run_id: self.run_id.clone(),
            attempt: self.attempt,
        }
    }
}
pub(super) fn project_record(run: &Value, candidate: &Candidate) -> Result<Value> {
    let attempt = run["attempts"]
        .as_array()
        .context("integrity_failed")?
        .iter()
        .find(|a| a["attempt"] == candidate.attempt)
        .context("integrity_failed")?;
    let definition = &run["definition"];
    let fixture = definition["fixture"].as_str().context("integrity_failed")?;
    let question = definition["question"]
        .as_str()
        .context("integrity_failed")?;
    let state = attempt["status"].as_str().context("integrity_failed")?;
    ensure!(
        question == candidate.question
            && text(question, 500)
            && crate::research_fixtures::FIXTURES.contains(&fixture)
            && matches!(
                state,
                "succeeded" | "blocked" | "failed" | "interrupted" | "cancelled"
            )
            && definition["synthetic_only"] == true
            && definition["research_validated"] == false
            && definition["deployment_permitted"] == false,
        "integrity_failed"
    );
    let manifest = &attempt["manifest"];
    let error = code(&manifest["error"])?;
    let block_stage = code(&attempt["result"]["block"]["stage"])?;
    let block_reason = code(&attempt["result"]["block"]["reason"])?;
    ensure!(
        manifest["paid_api_cost_usd"] == 0 && manifest["synthetic_only"] == true,
        "integrity_failed"
    );
    let result_status = attempt["result"]["status"].as_str();
    ensure!(
        matches!(result_status, None | Some("computed" | "blocked")),
        "integrity_failed"
    );
    let hint=match state {
        "succeeded"=>"The fixed synthetic calculation completed; this does not establish scientific validation.",
        "blocked"=>"The synthetic calculation lacked admissible input or evidence; inspect the pinned attempt for the blocking condition.",
        "interrupted"=>"The claimed invocation was interrupted; its consumed work unit and failure remain recorded.",
        "cancelled"=>"The owner cancelled this queued attempt before execution; no invocation unit was spent.",
        _=>match error {
            Some("approval_expired")=>"Approval expired before successful publication; consult work_units for whether execution had started.",
            Some("lease_expired")=>"The execution lease expired; no successful result was published.",
            Some("worker_build_mismatch")=>"The frozen worker build differs from the running service; this queued attempt was closed before execution without spending its reserved unit.",
            _ if research_portfolio_study::arm_name(fixture).is_some()=>"The fixed synthetic study arm failed. Its sole attempt remains available for review.",
            _ if research_weighted_difference::grid_member(fixture).is_some()=>"The fixed synthetic grid point failed. Its sole attempt remains available for review.",
            _=>"The fixed synthetic worker failed; this attempt remains visible even after a later retry.",
        }
    };
    Ok(
        json!({"run_id":candidate.run_id,"attempt":candidate.attempt,"status":state,"fixture":fixture,"question":question,
        "definition_sha256":run["definition_sha256"],"manifest_sha256":attempt["manifest_sha256"],
        "result_status":result_status,"finished_at":attempt["finished_at"],"work_units":attempt["spent_units"],"paid_api_cost_usd":0,
        "outcome_hint":{"error_code":error,"block_stage":block_stage,"block_reason":block_reason,"message":hint}}),
    )
}

/// The host supplies authenticated owner and a separate READ_ONLY/query_only connection.
/// Cursor context digests are navigation bindings, not MACs or authorization tokens.
pub(crate) fn search(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(
        workspace::owner_valid(owner) && body.len() <= 8192,
        "invalid_input"
    );
    let mut request: Request = research_service::request_object(body)?;
    let mode = request
        .match_mode
        .get_or_insert_with(|| "literal".to_owned())
        .clone();
    let limit = request.limit.unwrap_or(10);
    ensure!(
        (1..=20).contains(&limit)
            && matches!(mode.as_str(), "literal" | "related")
            && (request.query.is_some() || request.fixture.is_some() || request.status.is_some()),
        "invalid_input"
    );
    if let Some(query) = &request.query {
        ensure!(text(query, 200), "invalid_input");
    }
    if let Some(fixture) = &request.fixture {
        ensure!(
            crate::research_fixtures::FIXTURES.contains(&fixture.as_str()),
            "invalid_input"
        );
    }
    if let Some(status) = &request.status {
        ensure!(
            matches!(
                status.as_str(),
                "succeeded" | "blocked" | "failed" | "interrupted" | "cancelled"
            ),
            "invalid_input"
        );
    }
    let query_terms = if mode == "related" {
        terms(request.query.as_deref().context("invalid_input")?)
    } else {
        BTreeSet::new()
    };
    ensure!(
        mode != "related" || (!query_terms.is_empty() && query_terms.len() <= 32),
        "invalid_input"
    );
    let filters = json!({"query":request.query,"fixture":request.fixture,"status":request.status,"match_mode":mode,"limit":limit});
    let context =
        policy::digest(&json!({"owner":owner,"filters":filters,"version":CURSOR_VERSION}));
    let tx = db.unchecked_transaction()?;
    // This endpoint is the existing factor/replay history. Component experiments
    // share the owner ledger and budget, but have a different result contract.
    // Filter before pagination and projection, not after reading a page of runs.
    let fixtures = request.fixture.clone().map_or_else(
        || {
            crate::research_fixtures::FIXTURES
                .map(str::to_owned)
                .to_vec()
        },
        |fixture| vec![fixture],
    );
    let mut response = scan_page(
        &tx,
        owner,
        PageOptions {
            version: CURSOR_VERSION,
            context: &context,
            cursor: request.cursor.as_deref(),
            limit: limit as usize,
            fixtures: Some(&fixtures),
            status: request.status.as_deref(),
            terms: &query_terms,
            literal: request.query.as_deref().filter(|_| mode == "literal"),
        },
        |run, candidate, shared| {
            let mut entry = project_record(run, candidate)?;
            let mut reason = Vec::new();
            if request.query.is_some() {
                reason.push(if request.match_mode.as_deref() == Some("related") {
                    "shared_question_terms"
                } else {
                    "literal_question_substring"
                });
            }
            if request.fixture.is_some() {
                reason.push("same_fixture");
            }
            if request.status.is_some() {
                reason.push("attempt_status");
            }
            entry["reason"] = json!(reason);
            entry["matched_terms"] = json!(shared);
            entry["term_overlap"] = json!({"matched":shared.len(),"query":query_terms.len(),"required":query_terms.len().div_ceil(2)});
            Ok(entry)
        },
    )?;
    response["scope"] = json!("synthetic_research_history");
    response["filters"] = filters;
    response["matching"] = json!({"literal":"Case-sensitive Unicode substring of the original question; fixture/status filters are exact AND constraints.",
            "related":"Lowercase Unicode alphanumeric terms; at least ceil(distinct query terms / 2) must overlap, with no semantic inference or global relevance ranking.",
            "related_chinese":"A contiguous Chinese phrase is one term; use literal mode for Chinese substring matching."});
    response["limitations"]=json!(["Only the nine registered factor/replay recipes are searched; component experiments require their dedicated endpoint.",
            "Only immutable terminal attempts are included; pending, queued and running work is not a historical attempt.",
            "Failures, interruptions and blocked attempts remain separate from any later successful retry.",
            "Each page examines at most 512 filtered candidates; follow next_cursor even if the page has no matches.",
            "The first page pins the newest owned terminal attempt within the selected recipe scope; later attempts appear only in a new search.",
            "Cursor digests bind navigation context, not authorization; the authenticated owner is enforced separately on every request.",
            "A historical match provides a reproducible reference, not scientific validation, financial adoption or an execution instruction."]);
    ensure!(
        policy::canonical(&response).len() <= 128 * 1024,
        "integrity_failed"
    );
    tx.commit()?;
    Ok(response)
}

/// Common snapshot, owner filter, budget and integrity checks for both kinds of evidence search.
pub(super) struct PageOptions<'a> {
    pub version: &'a str,
    pub context: &'a str,
    pub cursor: Option<&'a str>,
    pub limit: usize,
    pub fixtures: Option<&'a [String]>,
    pub status: Option<&'a str>,
    pub terms: &'a BTreeSet<String>,
    pub literal: Option<&'a str>,
}
pub(super) fn scan_page(
    tx: &Connection,
    owner: &str,
    opts: PageOptions<'_>,
    mut project: impl FnMut(&Value, &Candidate, &[String]) -> Result<Value>,
) -> Result<Value> {
    let fixture_json = opts.fixtures.map(|v| json!(v).to_string());
    let (snapshot, mut before) = match opts.cursor {
        Some(value) => {
            let (s, b) = resume(tx, owner, value, opts.version, opts.context)?;
            (Some(s), Some(b.rowid))
        }
        None => (
            tx.query_row(
                "SELECT a.rowid, r.id, a.attempt
             FROM runs r
             JOIN run_attempts a ON a.run_id = r.id
             WHERE r.owner = ? AND a.rowid > 0
               AND (? IS NULL OR json_extract(r.definition, '$.fixture') IN (SELECT value FROM json_each(?)))
             ORDER BY a.rowid DESC
             LIMIT 1",
                params![owner, fixture_json, fixture_json],
                |r| {
                    Ok(Anchor {
                        rowid: r.get(0)?,
                        run_id: r.get(1)?,
                        attempt: r.get(2)?,
                    })
                },
            )
            .optional()?,
            None,
        ),
    };
    let mut matches = Vec::new();
    let mut matched_anchors = Vec::new();
    let mut cache = BTreeMap::<String, Value>::new();
    let mut scanned = 0;
    let mut more = false;
    let mut extra_match = false;
    let mut last_scanned = None;
    'scan: while snapshot.is_some() && scanned < SCAN_LIMIT {
        let count = BATCH.min(SCAN_LIMIT - scanned);
        let mut statement = tx.prepare(
            "SELECT a.rowid, r.id, a.attempt, json_extract(r.definition, '$.question')
             FROM runs r
             JOIN run_attempts a ON a.run_id = r.id
             WHERE r.owner = ?
               AND a.rowid > 0 AND a.rowid <= ?
               AND (? IS NULL OR a.rowid < ?)
               AND (? IS NULL OR json_extract(r.definition, '$.fixture') IN (SELECT value FROM json_each(?)))
               AND (? IS NULL OR json_extract(a.manifest, '$.status') = ?)
               AND (? IS NULL OR instr(json_extract(r.definition, '$.question'), ?) > 0)
             ORDER BY a.rowid DESC
             LIMIT ?",
        )?;
        let candidates = statement
            .query_map(
                params![
                    owner,
                    snapshot.as_ref().context("integrity_failed")?.rowid,
                    before,
                    before,
                    fixture_json,
                    fixture_json,
                    opts.status,
                    opts.status,
                    opts.literal,
                    opts.literal,
                    count + 1
                ],
                |r| {
                    Ok(Candidate {
                        rowid: r.get(0)?,
                        run_id: r.get(1)?,
                        attempt: r.get(2)?,
                        question: r.get(3)?,
                    })
                },
            )?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        more = candidates.len() > count;
        for candidate in candidates.into_iter().take(count) {
            scanned += 1;
            last_scanned = Some(candidate.anchor());
            before = Some(candidate.rowid);
            ensure!(text(&candidate.question, 500), "integrity_failed");
            let shared = if !opts.terms.is_empty() {
                opts.terms
                    .intersection(&terms(&candidate.question))
                    .cloned()
                    .collect::<Vec<_>>()
            } else {
                Vec::new()
            };
            if !opts.terms.is_empty() && shared.len() < opts.terms.len().div_ceil(2) {
                continue;
            }
            if matches.len() == opts.limit {
                more = true;
                extra_match = true;
                break 'scan;
            }
            if !cache.contains_key(&candidate.run_id) {
                let run = research_runs::read_receipt(tx, owner, &candidate.run_id)
                    .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
                cache.insert(candidate.run_id.clone(), run);
            }
            matches.push(project(
                cache.get(&candidate.run_id).context("integrity_failed")?,
                &candidate,
                &shared,
            )?);
            matched_anchors.push(candidate.anchor());
        }
        if !more {
            break;
        }
    }
    // When an extra match was consumed, resume after the last returned match so
    // the lookahead match is not lost. Otherwise skip only already examined rows.
    let next = if more {
        let boundary = if extra_match {
            matched_anchors.last()
        } else {
            last_scanned.as_ref()
        };
        Some(cursor(
            opts.version,
            opts.context,
            snapshot.as_ref().context("integrity_failed")?,
            boundary.context("integrity_failed")?,
        ))
    } else {
        None
    };
    Ok(
        json!({"schema_version":1,"attempt_scope":"terminal_attempts_only","order":"most_recently_stored_attempt_first",
        "semantic_search":false,"matches":matches,"truncated":more,"next_cursor":next,"scanned_candidates":scanned,
        "scan_limit":SCAN_LIMIT,"synthetic_only":true,"research_validated":false,"deployment_permitted":false}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn component_runs_are_isolated_from_legacy_factor_surfaces() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let question = "Shared component and factor question";
        let first = failed(&db, "owner", question, "pit_ic_v1");
        let second = failed(&db, "owner", question, "pit_ic_v1");
        let mut components = Vec::new();
        for (arm, fixture) in [
            ("baseline", "component_baseline_v1"),
            ("current", "component_current_v1"),
        ] {
            let run = research_runs::submit(
                &mut db,
                "owner",
                &json!({
                    "idempotency_key":format!("mixed-component.ic_{arm}"),
                    "question":question,"fixture":fixture,"budget_units":1
                }),
            )
            .unwrap();
            let id = run["run_id"].as_str().unwrap();
            research_runs::approve(
                &mut db,
                "owner",
                id,
                run["definition_sha256"].as_str().unwrap(),
            )
            .unwrap();
            research_runs::cancel(
                &mut db,
                "owner",
                id,
                run["definition_sha256"].as_str().unwrap(),
                1,
            )
            .unwrap();
            components.push(research_runs::status(&db, "owner", id).unwrap());
        }
        let queued = research_runs::submit(
            &mut db,
            "owner",
            &json!({
                "idempotency_key":"reserved-component.ic_baseline","question":question,
                "fixture":"component_baseline_v1","budget_units":1
            }),
        )
        .unwrap();
        research_runs::approve(
            &mut db,
            "owner",
            queued["run_id"].as_str().unwrap(),
            queued["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let before = db.total_changes();

        for query in [
            json!({"query":question}),
            json!({"query":"shared factor","match_mode":"related"}),
            json!({"status":"failed"}),
        ] {
            let response = find(&db, "owner", query);
            assert_eq!(response["scanned_candidates"], 2);
            assert_eq!(
                response["matches"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|row| row["run_id"].as_str().unwrap())
                    .collect::<Vec<_>>(),
                vec![second.as_str(), first.as_str()]
            );
        }
        assert_eq!(
            find(&db, "owner", json!({"status":"cancelled"}))["matches"],
            json!([])
        );
        let page = find(&db, "owner", json!({"query":question,"limit":1}));
        assert_eq!(page["matches"][0]["run_id"], second);
        let next = find(
            &db,
            "owner",
            json!({"query":question,"limit":1,"cursor":page["next_cursor"]}),
        );
        assert_eq!(next["matches"][0]["run_id"], first);
        assert!(next["next_cursor"].is_null());
        for component in &components {
            assert!(!page["next_cursor"]
                .as_str()
                .unwrap()
                .contains(component["run_id"].as_str().unwrap()));
            let fixture = component["definition"]["fixture"].as_str().unwrap();
            assert_eq!(
                search(
                    &db,
                    "owner",
                    policy::canonical(&json!({"fixture":fixture})).as_bytes()
                )
                .unwrap_err()
                .to_string(),
                "invalid_input"
            );
            for (owner, expected) in [("owner", "unsupported_recipe"), ("other", "not_found")] {
                assert_eq!(
                    crate::research_lineage::search(
                        &db,
                        owner,
                        policy::canonical(&json!({"anchor":{"run_id":component["run_id"]}}))
                            .as_bytes()
                    )
                    .unwrap_err()
                    .to_string(),
                    expected
                );
                assert_eq!(
                    crate::research_compare::compare(
                        &db,
                        owner,
                        policy::canonical(
                            &json!({"left":{"run_id":component["run_id"],"attempt":1},
                        "right":{"run_id":first,"attempt":1}})
                        )
                        .as_bytes()
                    )
                    .unwrap_err()
                    .to_string(),
                    expected
                );
            }
            assert_eq!(
                crate::research_lineage::search(
                    &db,
                    "owner",
                    policy::canonical(&json!({"anchor":{"fixture":fixture}})).as_bytes()
                )
                .unwrap_err()
                .to_string(),
                "invalid_input"
            );

            let mut audit = Connection::open_in_memory().unwrap();
            audit.execute_batch(crate::research_audit::SCHEMA).unwrap();
            let assignment = json!({"reviewer_principal":"reviewer","attempt":1,
                "definition_sha256":component["definition_sha256"],
                "manifest_sha256":component["manifest_sha256"]});
            let audit_before = audit.total_changes();
            for (owner, expected) in [("owner", "evidence_release_denied"), ("other", "not_found")]
            {
                assert_eq!(
                    crate::research_audit::assign(
                        &mut audit,
                        &db,
                        owner,
                        component["run_id"].as_str().unwrap(),
                        &assignment,
                        "reviewer"
                    )
                    .unwrap_err()
                    .to_string(),
                    expected
                );
            }
            assert_eq!(audit.total_changes(), audit_before);
            let verdict = crate::research_audit_metrics::verify(
                &component["definition"],
                &json!({"status":"computed","synthetic_only":true,
                    "research_validated":false,"deployment_permitted":false}),
            )
            .unwrap();
            assert_eq!(verdict["verdict"], "blocked");
            assert_eq!(verdict["verified_metrics"], json!([]));
        }
        let lineage =
            crate::research_lineage::search(&db, "owner", br#"{"anchor":{"fixture":"pit_ic_v1"}}"#)
                .unwrap();
        assert_eq!(lineage["matches"].as_array().unwrap().len(), 2);
        let old_compare = crate::research_compare::compare(
            &db,
            "owner",
            policy::canonical(&json!({"left":{"run_id":first,"attempt":1},
                "right":{"run_id":second,"attempt":1}}))
            .as_bytes(),
        )
        .unwrap();
        assert_eq!(old_compare["status"], "not_comparable");
        let proposal = json!({"budget_units":10,"candidates":[{
            "candidate_id":"factor","fixture":"pit_ic_v1","mechanism":"Synthetic assertion",
            "falsifying_observation":"Missing score"}]});
        let plan =
            crate::research_planning::plan(&db, "owner", policy::canonical(&proposal).as_bytes())
                .unwrap();
        assert_eq!(plan["detail"]["history_run_count"], 5);
        assert_eq!(plan["detail"]["budget"]["reserved_units"], 1);
        assert_eq!(plan["detail"]["budget"]["owner_remaining_units"], 9);
        assert_eq!(
            plan["detail"]["candidates"][0]["existing_runs"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
        assert!(!plan
            .to_string()
            .contains(queued["run_id"].as_str().unwrap()));
        let mut component_proposal = proposal.clone();
        component_proposal["candidates"][0]["fixture"] = json!("component_baseline_v1");
        assert_eq!(
            crate::research_planning::plan(
                &db,
                "owner",
                policy::canonical(&component_proposal).as_bytes()
            )
            .unwrap_err()
            .to_string(),
            "invalid_input"
        );
        assert_eq!(db.total_changes(), before);
    }

    #[test]
    fn fixed_group_filters_keep_all_registered_recipe_histories_readable() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let question = "Common registered recipe context";
        let fixtures = [
            "pit_ic_v1",
            "pit_ic_late_v1",
            "portfolio_v1",
            "weighted_difference_v1",
            "portfolio_study_baseline_v1",
            "portfolio_study_candidate_v1",
            "factor_grid_11_v1",
            "factor_grid_22_v1",
            "factor_grid_12_v1",
        ];
        for fixture in fixtures {
            let member = research_portfolio_study::arm_name(fixture)
                .or_else(|| research_weighted_difference::grid_member(fixture));
            let (id, status) = if let Some(member) = member {
                (
                    cancelled_member(&mut db, "owner", question, fixture, member),
                    "cancelled",
                )
            } else {
                (failed(&db, "owner", question, fixture), "failed")
            };
            let filtered = find(&db, "owner", json!({"fixture":fixture,"status":status}));
            assert_eq!(filtered["matches"].as_array().unwrap().len(), 1);
            assert_eq!(filtered["matches"][0]["run_id"], id);
            assert_eq!(filtered["matches"][0]["fixture"], fixture);
        }
        cancelled_member(
            &mut db,
            "other",
            question,
            "portfolio_study_candidate_v1",
            "candidate",
        );
        cancelled_member(&mut db, "other", question, "factor_grid_11_v1", "w11");
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let previous = db.total_changes();
        let all = find(&db, "owner", json!({"query":question}));
        assert_eq!(
            all["matches"]
                .as_array()
                .unwrap()
                .iter()
                .map(|item| item["fixture"].as_str().unwrap())
                .collect::<Vec<_>>(),
            fixtures.into_iter().rev().collect::<Vec<_>>()
        );
        assert_eq!(db.total_changes(), previous);
    }

    fn cancelled_member(
        db: &mut Connection,
        owner: &str,
        question: &str,
        fixture: &str,
        member: &str,
    ) -> String {
        let run = research_runs::submit(
            db,
            owner,
            &json!({"idempotency_key":format!("history-study.{member}"),
                "question":question,"fixture":fixture,"budget_units":1}),
        )
        .unwrap();
        let id = run["run_id"].as_str().unwrap();
        let digest = run["definition_sha256"].as_str().unwrap();
        research_runs::approve(db, owner, id, digest).unwrap();
        research_runs::cancel(db, owner, id, digest, 1).unwrap();
        id.to_owned()
    }

    #[test]
    fn registered_weighted_recipe_coexists_with_old_terminal_history() {
        let db = database();
        let old = failed(&db, "owner", "Shared question", "pit_ic_v1");
        let generated = failed(&db, "owner", "Shared question", "weighted_difference_v1");
        let page = find(&db, "owner", json!({"query":"Shared question"}));
        assert_eq!(page["matches"].as_array().unwrap().len(), 2);
        assert_eq!(page["matches"][0]["run_id"], generated);
        assert_eq!(page["matches"][1]["run_id"], old);
        let selected = find(
            &db,
            "owner",
            json!({"fixture":"weighted_difference_v1","status":"failed"}),
        );
        assert_eq!(selected["matches"].as_array().unwrap().len(), 1);
        assert_eq!(selected["matches"][0]["run_id"], generated);
    }
    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        db
    }
    // Fresh synthetic ledger fixtures, with the same immutable hashes checked by
    // read_receipt. They are not execution or performance evidence.
    fn failed(db: &Connection, owner: &str, question: &str, fixture: &str) -> String {
        let id = policy::id();
        let definition = crate::research_fixtures::definition(question, fixture, 1).unwrap();
        let digest = policy::digest(&definition);
        let approval = json!({"run_id":id,"owner":owner,"attempt":1,"retry_of":null,"definition_sha256":digest,"approved_at":100,"expires_at":400});
        let manifest = json!({"schema_version":1,"scope":"synthetic_research_attempt","run_id":id,"attempt":1,
            "definition_sha256":digest,"approval_sha256":policy::digest(&approval),"status":"failed","approved_at":100,
            "started_at":null,"finished_at":401,"work_units":0,"paid_api_cost_usd":0,"result_sha256":null,"error":"approval_expired",
            "synthetic_only":true,"research_validated":false,"deployment_permitted":false});
        db.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated) VALUES (?,?,?,?,?,?,1,'failed',100,401)",params![id,owner,id,"0".repeat(64),policy::canonical(&definition),digest]).unwrap();
        db.execute("INSERT INTO run_approvals(run_id,attempt,retry_of,document,sha256) VALUES (?,1,NULL,?,?)",params![id,policy::canonical(&approval),policy::digest(&approval)]).unwrap();
        db.execute("INSERT INTO run_attempts(run_id,attempt,spent_units,manifest,sha256,result) VALUES (?,1,0,?,?,NULL)",params![id,policy::canonical(&manifest),policy::digest(&manifest)]).unwrap();
        let event = json!({"run_id":id,"definition_sha256":digest,"action":"test_fixture","attempt":1,"at":401});
        db.execute(
            "INSERT INTO events(run_id,document,previous_sha256,sha256) VALUES (?,?,NULL,?)",
            params![
                id,
                policy::canonical(&event),
                policy::digest(&json!({"previous":null,"event":event}))
            ],
        )
        .unwrap();
        id
    }
    fn find(db: &Connection, owner: &str, request: Value) -> Value {
        search(db, owner, policy::canonical(&request).as_bytes()).unwrap()
    }
    #[test]
    fn request_is_a_strict_bounded_object() {
        let db = database();
        for raw in [
            "{}",
            "[]",
            "[\"x\",null,null,null,null,null]",
            "{\"query\":\"x\",\"query\":\"y\"}",
            "{\"query\":null}",
            "{\"status\":\"running\"}",
            "{\"fixture\":\"unknown\"}",
            "{\"query\":\"x\",\"owner\":\"other\"}",
            "{\"query\":\" \"}",
            "{\"query\":\"a\\nb\"}",
            "{\"query\":\"x\",\"limit\":0}",
            "{\"query\":\"x\",\"limit\":21}",
            "{\"query\":\"x\",\"limit\":1.0}",
            "{\"status\":\"failed\",\"match_mode\":\"related\"}",
            "{\"query\":\"!?\",\"match_mode\":\"related\"}",
        ] {
            assert_eq!(
                search(&db, "owner", raw.as_bytes())
                    .unwrap_err()
                    .to_string(),
                "invalid_input",
                "{raw}"
            );
        }
        assert!(search(
            &db,
            "owner",
            policy::canonical(&json!({"query":"字".repeat(201)})).as_bytes()
        )
        .is_err());
        assert!(search(&db, "bad owner", b"{\"status\":\"failed\"}").is_err());
        assert_eq!(
            find(&db, "owner", json!({"query":"' OR 1=1 --"}))["matches"],
            json!([])
        );
    }
    #[test]
    fn related_terms_are_case_and_order_independent_but_not_semantic() {
        let db = database();
        let one = failed(&db, "owner", "Momentum value risk", "pit_ic_v1");
        let two = failed(&db, "owner", "Risk VALUE reversal", "portfolio_v1");
        failed(&db, "owner", "value isolated", "pit_ic_v1");
        failed(&db, "owner", "低波动 因子", "pit_ic_v1");
        failed(&db, "other", "Momentum value risk", "pit_ic_v1");
        let response = find(
            &db,
            "owner",
            json!({"query":"VALUE momentum risk","match_mode":"related"}),
        );
        assert_eq!(response["matches"].as_array().unwrap().len(), 2);
        assert_eq!(response["matches"][0]["run_id"], two);
        assert_eq!(response["matches"][1]["run_id"], one);
        assert_eq!(
            response["matches"][0]["matched_terms"],
            json!(["risk", "value"])
        );
        assert_eq!(
            response["matches"][0]["term_overlap"],
            json!({"matched":2,"query":3,"required":2})
        );
        assert_eq!(response["semantic_search"], false);
        assert_eq!(
            find(&db, "owner", json!({"query":"波动"}))["matches"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        assert_eq!(
            find(&db, "owner", json!({"query":"波动","match_mode":"related"}))["matches"],
            json!([])
        );
        assert_eq!(
            find(
                &db,
                "owner",
                json!({"query":"risk value","match_mode":"literal"})
            )["matches"],
            json!([])
        );
        assert_eq!(
            find(
                &db,
                "owner",
                json!({"query":"Momentum","fixture":"portfolio_v1"})
            )["matches"],
            json!([])
        );
    }
    #[test]
    fn stable_owned_paging_excludes_new_attempts_and_binds_filters() {
        let db = database();
        let first = failed(&db, "owner", "First", "pit_ic_v1");
        let second = failed(&db, "owner", "Second", "pit_ic_v1");
        let third = failed(&db, "owner", "Third", "pit_ic_v1");
        let initial = find(&db, "owner", json!({"fixture":"pit_ic_v1","limit":1}));
        assert_eq!(initial["matches"][0]["run_id"], third);
        let token = initial["next_cursor"].as_str().unwrap();
        assert!(token.len() <= 256);
        assert!(token.contains(&third));
        failed(&db, "owner", "New after snapshot", "pit_ic_v1");
        let page2 = find(
            &db,
            "owner",
            json!({"fixture":"pit_ic_v1","limit":1,"cursor":token}),
        );
        assert_eq!(page2["matches"][0]["run_id"], second);
        let page3 = find(
            &db,
            "owner",
            json!({"fixture":"pit_ic_v1","limit":1,"cursor":page2["next_cursor"]}),
        );
        assert_eq!(page3["matches"][0]["run_id"], first);
        assert_eq!(page3["truncated"], false);
        assert!(page3["next_cursor"].is_null());
        for request in [
            json!({"fixture":"pit_ic_v1","limit":2,"cursor":token}),
            json!({"fixture":"portfolio_v1","limit":1,"cursor":token}),
            json!({"fixture":"pit_ic_v1","query":"First","limit":1,"cursor":token}),
        ] {
            assert_eq!(
                search(&db, "owner", policy::canonical(&request).as_bytes())
                    .unwrap_err()
                    .to_string(),
                "invalid_input"
            );
        }
        assert_eq!(
            search(
                &db,
                "other",
                policy::canonical(&json!({"fixture":"pit_ic_v1","limit":1,"cursor":token}))
                    .as_bytes()
            )
            .unwrap_err()
            .to_string(),
            "invalid_input"
        );
        // Even a caller who can recompute a navigation digest cannot rebind another
        // owner's anchors: both ids are resolved under the authenticated owner.
        let digest = policy::digest(
            &json!({"owner":"other","filters":initial["filters"],"version":CURSOR_VERSION}),
        );
        let mut parts = token.split(':').map(str::to_owned).collect::<Vec<_>>();
        parts[1] = digest;
        assert_eq!(
            search(
                &db,
                "other",
                policy::canonical(
                    &json!({"fixture":"pit_ic_v1","limit":1,"cursor":parts.join(":")})
                )
                .as_bytes()
            )
            .unwrap_err()
            .to_string(),
            "invalid_input"
        );
    }
    #[test]
    fn failures_survive_retry_and_search_does_not_mutate_state() {
        let mut db = database();
        let run=research_runs::submit(&mut db,"owner",&json!({"idempotency_key":"history-retry","question":"Repeated fixed recipe","fixture":"pit_ic_late_v1","budget_units":2})).unwrap();
        let id = run["run_id"].as_str().unwrap();
        let sha = run["definition_sha256"].as_str().unwrap();
        research_runs::approve(&mut db, "owner", id, sha).unwrap();
        db.execute("UPDATE runs SET status='running',lease='synthetic-test',started=?,deadline=? WHERE id=?",params![policy::now() as u64,policy::now() as u64+60,id]).unwrap();
        research_runs::recover(&mut db).unwrap();
        research_runs::retry(&mut db, "owner", id, sha, 1).unwrap();
        research_runs::perform_next(&mut db).unwrap();
        let before = research_runs::status(&db, "owner", id).unwrap();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let response = find(&db, "owner", json!({"fixture":"pit_ic_late_v1"}));
        assert_eq!(response["matches"].as_array().unwrap().len(), 2);
        assert_eq!(response["matches"][0]["attempt"], 2);
        assert_eq!(response["matches"][0]["status"], "blocked");
        assert_eq!(response["matches"][1]["attempt"], 1);
        assert_eq!(response["matches"][1]["status"], "interrupted");
        assert_eq!(
            response["matches"][1]["outcome_hint"]["error_code"],
            "service_restarted"
        );
        assert_eq!(
            response["matches"][0]["outcome_hint"]["block_reason"],
            "incomplete_panel"
        );
        assert_eq!(
            find(&db, "owner", json!({"status":"interrupted"}))["matches"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        assert_eq!(research_runs::status(&db, "owner", id).unwrap(), before);
    }
    #[test]
    fn bounded_empty_page_has_a_cursor_instead_of_losing_later_matches() {
        let db = database();
        let target = failed(&db, "owner", "Rare signal", "pit_ic_v1");
        for index in 0..512 {
            failed(
                &db,
                "owner",
                &format!("Common context {index}"),
                "pit_ic_v1",
            );
        }
        let page = find(
            &db,
            "owner",
            json!({"query":"rare signal","match_mode":"related"}),
        );
        assert_eq!(page["matches"], json!([]));
        assert_eq!(page["scanned_candidates"], 512);
        assert_eq!(page["truncated"], true);
        assert!(page["next_cursor"].is_string());
        let next = find(
            &db,
            "owner",
            json!({"query":"rare signal","match_mode":"related","cursor":page["next_cursor"]}),
        );
        assert_eq!(next["matches"][0]["run_id"], target);
        assert_eq!(next["truncated"], false);
    }
    #[test]
    fn visible_corruption_fails_closed_and_other_owners_are_not_read() {
        let db = database();
        let owned = failed(&db, "owner", "Owned record", "pit_ic_v1");
        let foreign = failed(&db, "other", "Other record", "pit_ic_v1");
        db.execute_batch("DROP TRIGGER runs_definition_immutable")
            .unwrap();
        db.execute("UPDATE runs SET digest='bad' WHERE id=?", [foreign])
            .unwrap();
        assert_eq!(
            find(&db, "owner", json!({"fixture":"pit_ic_v1"}))["matches"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        db.execute("UPDATE runs SET digest='bad' WHERE id=?", [owned])
            .unwrap();
        assert_eq!(
            search(&db, "owner", b"{\"fixture\":\"pit_ic_v1\"}")
                .unwrap_err()
                .to_string(),
            "integrity_failed"
        );
    }
    #[test]
    fn unattempted_and_queued_runs_are_explicitly_excluded() {
        let mut db = database();
        let run=research_runs::submit(&mut db,"owner",&json!({"idempotency_key":"no-attempt","question":"Pending history","fixture":"pit_ic_v1","budget_units":1})).unwrap();
        assert_eq!(
            find(&db, "owner", json!({"fixture":"pit_ic_v1"}))["matches"],
            json!([])
        );
        research_runs::approve(
            &mut db,
            "owner",
            run["run_id"].as_str().unwrap(),
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        let found = find(&db, "owner", json!({"fixture":"pit_ic_v1"}));
        assert_eq!(found["attempt_scope"], "terminal_attempts_only");
        assert_eq!(found["matches"], json!([]));
    }
    #[test]
    fn full_page_of_maximum_unicode_questions_stays_within_response_bound() {
        let db = database();
        let query = (0..32)
            .map(|n| format!("𐐀𐐁𐐂{n}"))
            .collect::<Vec<_>>()
            .join(" ");
        assert!(query.chars().count() <= 200);
        let question = format!("{query} {}", "𐐀".repeat(499 - query.chars().count()));
        assert_eq!(question.chars().count(), 500);
        for _ in 0..20 {
            failed(&db, "owner", &question, "pit_ic_v1");
        }
        let result = find(
            &db,
            "owner",
            json!({"query":query,"match_mode":"related","limit":20}),
        );
        assert_eq!(result["matches"].as_array().unwrap().len(), 20);
        assert_eq!(
            result["matches"][0]["matched_terms"]
                .as_array()
                .unwrap()
                .len(),
            32
        );
        assert!(policy::canonical(&result).len() <= 128 * 1024);
        assert_eq!(result["truncated"], false);
    }
}
