//! Owner-scoped, read-only projection of one predeclared synthetic parameter grid.
//! Reading frozen evidence does not start a worker or create an audit signature.
use crate::{
    policy, research_audit_metrics as metrics, research_fixtures, research_runs,
    research_weighted_difference as weighted,
};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};

const VERSION: &str = "fixed-weighted-difference-grid-v1";
const METRICS: [&str; 2] = ["pearson_ic", "rank_ic"];
const LIMITATIONS: [&str; 3] = [
    "One fixed synthetic cross-section is reused for every parameter setting.",
    "Exposure correlation is descriptive and does not establish economic interchangeability.",
    "No independent samples, FDR estimates, out-of-sample claims, or parameter selection.",
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    study_key: String,
}

pub(crate) enum Slot {
    Missing,
    Occupied,
    Registered(Value),
}

fn unavailable_metrics(reason: &str) -> Value {
    json!({
        "pearson_ic":{"value":null,"reason":reason},
        "rank_ic":{"value":null,"reason":reason}
    })
}

fn number(value: &Value, field: &str) -> Result<u64> {
    value[field].as_u64().context("integrity_failed")
}

/// Preserve manifest error codes without exposing arbitrary stored text.
fn reason(run: &Value) -> Result<Option<String>> {
    let status = run["status"].as_str().context("integrity_failed")?;
    if status == "succeeded" {
        return Ok(None);
    }
    if let Some(error) = run["error"].as_str() {
        ensure!(
            !error.is_empty()
                && error.len() <= 80
                && error.bytes().all(|b| b.is_ascii_lowercase() || b == b'_'),
            "integrity_failed"
        );
        return Ok(Some(error.into()));
    }
    ensure!(run["error"].is_null(), "integrity_failed");
    Ok(Some(status.into()))
}

/// Check the complete history, rather than selecting a later successful retry.
pub(crate) fn singleton_usage(run: &Value) -> Result<Value> {
    let count = number(run, "attempt_number")?;
    let budget = &run["budget"];
    let spent = number(budget, "spent_units")?;
    let reserved = number(budget, "reserved_units")?;
    let attempts = run["attempts"].as_array().context("integrity_failed")?;
    let active = &run["active_attempt"];
    ensure!(
        count <= 1
            && run["definition"]["budget_units"] == 1
            && budget["limit_units"] == 1
            && spent + reserved <= 1
            && count == attempts.len() as u64 + u64::from(!active.is_null())
            && run["costs"]
                == json!({"currency":"USD","paid_api_cost":0,"work_unit":"fixed_synthetic_invocation"}),
        "integrity_failed"
    );
    for attempt in attempts {
        let manifest = &attempt["manifest"];
        ensure!(
            attempt["attempt"] == 1
                && manifest["schema_version"] == 1
                && manifest["scope"] == "synthetic_research_attempt"
                && manifest["paid_api_cost_usd"] == 0
                && manifest["synthetic_only"] == true,
            "integrity_failed"
        );
    }
    let valid = match run["status"].as_str() {
        Some("awaiting_approval") => count == 0 && spent == 0 && reserved == 0,
        Some("queued") => count == 1 && spent == 0 && reserved == 1 && active["attempt"] == 1,
        Some("running") => count == 1 && spent == 1 && reserved == 0 && active["attempt"] == 1,
        Some("succeeded" | "blocked") => {
            count == 1 && spent == 1 && reserved == 0 && attempts.len() == 1
        }
        Some("failed" | "interrupted") => count == 1 && reserved == 0 && attempts.len() == 1,
        Some("cancelled") => spent == 0 && reserved == 0,
        _ => false,
    };
    ensure!(valid, "integrity_failed");
    Ok(json!({"approved_attempts":count,"spent_units":spent,"reserved_units":reserved}))
}

fn checked_plan(run: &Value, fixture: &str, instance: &str) -> Result<Value> {
    let definition = &run["definition"];
    ensure!(definition["fixture"] == fixture, "integrity_failed");
    research_fixtures::check_audit_inputs(definition)
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    metrics::check_grid_definition(definition).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    let admission = &definition["execution_admission"];
    let binary = definition["code"]["manifest"]["executable"]["sha256"]
        .as_str()
        .context("integrity_failed")?;
    // Validate a recognized archived version without measuring or requiring the
    // currently running binary. An upgrade does not rewrite the frozen plan.
    let plan = weighted::grid_plan(binary).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    ensure!(
        admission["study_instance_sha256"] == instance
            && admission["grid_plan"] == plan
            && admission["grid_plan_sha256"] == policy::digest(&plan)
            && admission["scope"] == "explicit_builtin_synthetic_recipe"
            && admission["units_per_attempt"] == 1
            && admission["requires_store_approval_and_budget_reservation"] == true
            && admission["scientific_execution_permitted"] == false,
        "integrity_failed"
    );
    Ok(plan)
}

fn shared_definition(definition: &Value) -> Value {
    // Fixture/formula identity varies by the declared grid entry. Every other
    // execution assumption and the shared question must agree across members.
    let mut policy = definition["policy"]["manifest"].clone();
    if let Some(object) = policy.as_object_mut() {
        object.remove("fixture");
        object.remove("recipe_sha256");
    }
    json!({"question":definition["question"],"code":definition["code"],
        "environment":definition["environment"],"policy":policy,
        "execution_admission":definition["execution_admission"]})
}

fn row(
    entry: &Value,
    fixture: &str,
    slot: &str,
    source: &Slot,
) -> Result<(Value, Option<metrics::VerifiedGridPoint>)> {
    let mut row = json!({
        "id":entry["id"],"slot":slot,"fixture":fixture,"parameters":entry["parameters"],
        "factor_sha256":entry["factor_sha256"],"status":"not_submitted","reason":"not_submitted",
        "run_id":null,"definition_sha256":null,"attempt":null,
        "manifest_sha256":null,"result_sha256":null,"runtime":null,
        "metrics":unavailable_metrics("not_submitted"),"usage":null
    });
    let run = match source {
        Slot::Missing => return Ok((row, None)),
        Slot::Occupied => {
            row["status"] = json!("unavailable");
            row["reason"] = json!("key_occupied");
            row["metrics"] = unavailable_metrics("key_occupied");
            return Ok((row, None));
        }
        Slot::Registered(run) => run,
    };
    let usage = singleton_usage(run)?;
    let reason = reason(run)?;
    row["status"] = run["status"].clone();
    row["reason"] = json!(reason);
    row["run_id"] = run["run_id"].clone();
    row["definition_sha256"] = run["definition_sha256"].clone();
    row["attempt"] = if usage["approved_attempts"] == 1 {
        json!(1)
    } else {
        Value::Null
    };
    row["manifest_sha256"] = run["manifest_sha256"].clone();
    row["result_sha256"] = run["manifest"]["result_sha256"].clone();
    row["usage"] = usage;
    if let Some(reason) = reason {
        row["metrics"] = unavailable_metrics(&reason);
        return Ok((row, None));
    }
    let point = metrics::grid_archived_metrics(&run["definition"], &run["result"])
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    let expected_members =
        &run["definition"]["execution_admission"]["grid_plan"]["cross_section"]["members"];
    ensure!(
        json!(point
            .scores
            .iter()
            .map(|(member, _)| member)
            .collect::<Vec<_>>())
            == *expected_members
            && point.pearson_ic.is_finite()
            && point.rank_ic.is_finite(),
        "integrity_failed"
    );
    row["runtime"] = point.runtime.clone();
    row["metrics"] = json!({
        "pearson_ic":{"value":point.pearson_ic,"reason":null},
        "rank_ic":{"value":point.rank_ic,"reason":null}
    });
    Ok((row, Some(point)))
}

fn exposure_pair(
    left_id: &Value,
    right_id: &Value,
    left: Option<&metrics::VerifiedGridPoint>,
    right: Option<&metrics::VerifiedGridPoint>,
) -> Value {
    let mut pair = json!({"left":left_id,"right":right_id,"pearson":null,"rank":null,"reason":"attempt_unavailable"});
    let (Some(left), Some(right)) = (left, right) else {
        return pair;
    };
    if !left
        .scores
        .iter()
        .map(|(id, _)| id)
        .eq(right.scores.iter().map(|(id, _)| id))
    {
        pair["reason"] = json!("incomplete_exposure_panel");
        return pair;
    }
    let xs: Vec<_> = left.scores.iter().map(|(_, n)| *n).collect();
    let ys: Vec<_> = right.scores.iter().map(|(_, n)| *n).collect();
    match metrics::grid_exposure_correlations(&xs, &ys) {
        Ok((pearson, rank)) => {
            pair["pearson"] = json!(pearson);
            pair["rank"] = json!(rank);
            pair["reason"] = Value::Null;
        }
        Err(_) => pair["reason"] = json!("constant_exposure"),
    }
    pair
}

fn metric_range(rows: &[Value], name: &str) -> Value {
    let missing: Vec<_> = rows
        .iter()
        .filter(|r| r["metrics"][name]["value"].is_null())
        .map(|r| r["id"].clone())
        .collect();
    if !missing.is_empty() {
        return json!({"min":null,"max":null,"span":null,"reason":"incomplete_grid_metric","missing_attempts":missing});
    }
    let values: Vec<_> = rows
        .iter()
        .filter_map(|r| r["metrics"][name]["value"].as_f64())
        .collect();
    let low = values.iter().copied().fold(f64::INFINITY, f64::min);
    let high = values.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    json!({"min":low,"max":high,"span":high-low,"reason":null,"missing_attempts":[]})
}

pub(crate) fn read(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(
        body.len() <= 2048 && crate::workspace::owner_valid(owner),
        "invalid_input"
    );
    let request: Request = crate::research_service::request_object(body)?;
    let tx = db.unchecked_transaction()?;
    let study_key = &request.study_key;
    let GridArchive {
        instance,
        plan,
        slots,
    } = load_archive(&tx, owner, study_key)?;
    let mut rows = Vec::with_capacity(3);
    let mut points = Vec::with_capacity(3);
    let mut runtime: Option<Value> = None;
    for (index, (source, (fixture, member))) in slots.iter().zip(weighted::GRID_MEMBERS).enumerate()
    {
        let (row, point) = row(&plan["grid"][index], fixture, member, source)?;
        if let Some(point) = &point {
            if let Some(runtime) = &runtime {
                ensure!(*runtime == point.runtime, "integrity_failed");
            } else {
                runtime = Some(point.runtime.clone());
            }
        }
        rows.push(row);
        points.push(point);
    }
    let mut pairs = Vec::with_capacity(3);
    for (left, right) in [(0, 1), (0, 2), (1, 2)] {
        pairs.push(exposure_pair(
            &rows[left]["id"],
            &rows[right]["id"],
            points[left].as_ref(),
            points[right].as_ref(),
        ));
    }
    let ranges: serde_json::Map<String, Value> = METRICS
        .into_iter()
        .map(|name| (name.into(), metric_range(&rows, name)))
        .collect();
    let complete = pairs.iter().all(|p| p["reason"].is_null())
        && ranges.values().all(|r| r["reason"].is_null());
    let sum = |name: &str| {
        rows.iter()
            .filter_map(|r| r["usage"][name].as_u64())
            .sum::<u64>()
    };
    let response = json!({
        "schema_version":1,"scope":"synthetic_factor_parameter_sensitivity","policy_version":VERSION,
        "status":if complete {"computed"} else {"incomplete"},
        "study_key":study_key,"study_instance_sha256":instance,
        "plan_sha256":policy::digest(&plan),"plan":plan,"attempts":rows,
        "shared_worker_runtime":runtime,"exposure_correlations":pairs,"metric_ranges":ranges,
        "usage":{"registered_runs":slots.iter().filter(|slot| matches!(slot,Slot::Registered(_))).count(),
            "recipe_attempts":sum("approved_attempts"),"spent_units":sum("spent_units"),"reserved_units":sum("reserved_units"),
            "retries":0,"model_calls":0,"paid_api_cost_usd":0},
        "distinct_cross_sections":1,"candidate_selection":null,"multiplicity_adjustment":null,
        "limitations":LIMITATIONS,"synthetic_only":true,"research_validated":false,"deployment_permitted":false,
        "read_only":true,"review_signature_created":false
    });
    tx.commit()?;
    Ok(response)
}

pub(crate) struct GridArchive {
    pub instance: String,
    pub plan: Value,
    pub slots: Vec<Slot>,
}

/// Load the owner-bound grid within the caller's snapshot. Numerical agreement
/// is assessed separately so a disputed result can still be counted and costed.
pub(crate) fn load_archive(db: &Connection, owner: &str, study_key: &str) -> Result<GridArchive> {
    let instance = research_runs::grid_instance_digest(owner, study_key)?;
    let mut slots = Vec::with_capacity(3);
    for (fixture, member) in weighted::GRID_MEMBERS {
        // Exact owner/idem index lookup. An unrelated occupant is deliberately
        // not opened through read_receipt and its identity/state is not released.
        let found: Option<(String, Option<String>)> = db
            .query_row(
                "SELECT id,json_extract(definition,'$.fixture') FROM runs WHERE owner=? AND idem=?",
                params![owner, format!("{study_key}.{member}")],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
        slots.push(match found {
            None => Slot::Missing,
            Some((id, candidate)) if candidate.as_deref() == Some(fixture) => {
                Slot::Registered(research_runs::read_receipt(db, owner, &id)?)
            }
            Some(_) => Slot::Occupied,
        });
    }
    let mut plan: Option<Value> = None;
    let mut shared: Option<Value> = None;
    for (source, (fixture, _)) in slots.iter().zip(weighted::GRID_MEMBERS) {
        let Slot::Registered(run) = source else {
            continue;
        };
        let current_plan = checked_plan(run, fixture, &instance)?;
        let current_shared = shared_definition(&run["definition"]);
        if let (Some(plan), Some(shared)) = (&plan, &shared) {
            ensure!(
                *plan == current_plan && *shared == current_shared,
                "integrity_failed"
            );
        } else {
            plan = Some(current_plan);
            shared = Some(current_shared);
        }
    }
    let plan = plan.context("not_found")?;
    Ok(GridArchive {
        instance,
        plan,
        slots,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        db
    }

    fn submit(db: &mut Connection, owner: &str, key: &str, index: usize) -> Value {
        let (fixture, slot) = weighted::GRID_MEMBERS[index];
        research_runs::submit(db, owner, &json!({
            "idempotency_key":format!("{key}.{slot}"),"question":"Describe the fixed parameter grid.",
            "fixture":fixture,"budget_units":1
        })).unwrap()
    }

    fn approve(db: &mut Connection, run: &Value) {
        research_runs::approve(
            db,
            "owner",
            run["run_id"].as_str().unwrap(),
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
    }

    fn inspect(db: &Connection, owner: &str, key: &str) -> Result<Value> {
        let changes = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let response = read(
            db,
            owner,
            policy::canonical(&json!({"study_key":key})).as_bytes(),
        );
        assert_eq!(db.total_changes(), changes);
        db.execute_batch("PRAGMA query_only=OFF").unwrap();
        response
    }

    fn close(actual: &Value, expected: f64) {
        assert!(
            (actual.as_f64().unwrap() - expected).abs() <= 1e-12,
            "{actual} != {expected}"
        );
    }

    #[test]
    fn fixed_grid_is_read_only_and_preserves_partial_evidence_before_completing() {
        let mut db = database();
        let first = submit(&mut db, "owner", "trial", 0);
        let draft = inspect(&db, "owner", "trial").unwrap();
        assert_eq!(draft["status"], "incomplete");
        assert_eq!(draft["attempts"][0]["status"], "awaiting_approval");
        assert!(draft["attempts"][0]["attempt"].is_null());
        assert_eq!(draft["attempts"][1]["status"], "not_submitted");
        assert_eq!(draft["usage"]["recipe_attempts"], 0);
        assert!(draft["shared_worker_runtime"].is_null());

        approve(&mut db, &first);
        let queued = inspect(&db, "owner", "trial").unwrap();
        assert_eq!(queued["attempts"][0]["status"], "queued");
        assert_eq!(queued["attempts"][0]["attempt"], 1);
        assert!(queued["attempts"][0]["manifest_sha256"].is_null());
        assert_eq!(queued["usage"]["recipe_attempts"], 1);
        assert_eq!(queued["usage"]["reserved_units"], 1);
        assert_eq!(queued["usage"]["spent_units"], 0);
        assert!(research_runs::perform_next(&mut db).unwrap());

        let second = submit(&mut db, "owner", "trial", 1);
        approve(&mut db, &second);
        assert!(research_runs::perform_next(&mut db).unwrap());
        let partial = inspect(&db, "owner", "trial").unwrap();
        assert_eq!(partial["status"], "incomplete");
        assert_eq!(partial["attempts"][0]["status"], "succeeded");
        close(&partial["exposure_correlations"][0]["pearson"], 1.0);
        close(&partial["exposure_correlations"][0]["rank"], 1.0);
        assert_eq!(
            partial["exposure_correlations"][1]["reason"],
            "attempt_unavailable"
        );
        for name in METRICS {
            assert_eq!(
                partial["metric_ranges"][name],
                json!({
                    "min":null,"max":null,"span":null,"reason":"incomplete_grid_metric", "missing_attempts":["attempt-3"]
                })
            );
        }
        assert_eq!(
            partial["usage"],
            json!({"registered_runs":2,"recipe_attempts":2,"spent_units":2,"reserved_units":0,
            "retries":0,"model_calls":0,"paid_api_cost_usd":0})
        );

        let third = submit(&mut db, "owner", "trial", 2);
        approve(&mut db, &third);
        assert!(research_runs::perform_next(&mut db).unwrap());
        let complete = inspect(&db, "owner", "trial").unwrap();
        assert_eq!(complete["status"], "computed");
        assert_eq!(
            complete["plan"],
            first["definition"]["execution_admission"]["grid_plan"]
        );
        assert_eq!(complete["plan_sha256"], policy::digest(&complete["plan"]));
        assert_eq!(
            complete["study_instance_sha256"],
            research_runs::grid_instance_digest("owner", "trial").unwrap()
        );
        for index in 0..3 {
            let row = &complete["attempts"][index];
            assert_eq!(row["id"], format!("attempt-{}", index + 1));
            assert_eq!(row["status"], "succeeded");
            assert_eq!(row["attempt"], 1);
            assert!(row["reason"].is_null());
            assert_eq!(row["runtime"], complete["shared_worker_runtime"]);
            assert_eq!(
                row["usage"],
                json!({"approved_attempts":1,"spent_units":1,"reserved_units":0})
            );
        }
        close(
            &complete["attempts"][0]["metrics"]["pearson_ic"]["value"],
            19.0 / 364.0_f64.sqrt(),
        );
        close(
            &complete["attempts"][1]["metrics"]["pearson_ic"]["value"],
            19.0 / 364.0_f64.sqrt(),
        );
        close(
            &complete["attempts"][2]["metrics"]["pearson_ic"]["value"],
            1.0 / 13.0_f64.sqrt(),
        );
        close(&complete["attempts"][2]["metrics"]["rank_ic"]["value"], 0.0);
        close(
            &complete["exposure_correlations"][1]["pearson"],
            1.0 / 28.0_f64.sqrt(),
        );
        close(
            &complete["exposure_correlations"][2]["pearson"],
            1.0 / 28.0_f64.sqrt(),
        );
        close(&complete["exposure_correlations"][1]["rank"], 0.0);
        close(&complete["metric_ranges"]["rank_ic"]["span"], 1.0);
        assert_eq!(complete["usage"]["spent_units"], 3);
        assert_eq!(complete["review_signature_created"], false);
        assert_eq!(complete["read_only"], true);
        assert_eq!(complete["research_validated"], false);
        assert_eq!(complete["deployment_permitted"], false);
        assert!(complete["candidate_selection"].is_null());
        assert!(complete["multiplicity_adjustment"].is_null());

        // A same-owner immutable result is not accepted merely because its row
        // and manifest exist: changed stored bytes must still fail the read.
        db.execute_batch("DROP TRIGGER attempts_no_update").unwrap();
        db.execute(
            "UPDATE run_attempts SET result='{}' WHERE run_id=?",
            [third["run_id"].as_str().unwrap()],
        )
        .unwrap();
        assert_eq!(
            inspect(&db, "owner", "trial").unwrap_err().to_string(),
            "integrity_failed"
        );
    }

    #[test]
    fn owner_scope_and_unrelated_key_occupants_never_become_grid_evidence() {
        let mut db = database();
        assert_eq!(
            inspect(&db, "owner", "absent").unwrap_err().to_string(),
            "not_found"
        );
        submit(&mut db, "owner", "trial", 0);
        let unrelated=research_runs::submit(&mut db,"owner",&json!({
            "idempotency_key":"trial.w22","question":"Unrelated private question", "fixture":"pit_ic_v1","budget_units":1
        })).unwrap();
        let other = submit(&mut db, "other", "trial", 2);
        let value = inspect(&db, "owner", "trial").unwrap();
        let occupied = &value["attempts"][1];
        assert_eq!(occupied["status"], "unavailable");
        assert_eq!(occupied["reason"], "key_occupied");
        for field in [
            "run_id",
            "definition_sha256",
            "attempt",
            "manifest_sha256",
            "result_sha256",
            "usage",
        ] {
            assert!(occupied[field].is_null());
        }
        assert_eq!(value["attempts"][2]["status"], "not_submitted");
        assert_eq!(value["usage"]["registered_runs"], 1);
        let encoded = policy::canonical(&value);
        assert!(!encoded.contains(unrelated["run_id"].as_str().unwrap()));
        assert!(!encoded.contains(other["run_id"].as_str().unwrap()));
        assert!(!encoded.contains("Unrelated private question"));
        let separate = inspect(&db, "other", "trial").unwrap();
        assert_ne!(
            value["study_instance_sha256"],
            separate["study_instance_sha256"]
        );
        assert_eq!(separate["attempts"][0]["status"], "not_submitted");
        assert_eq!(
            inspect(&db, "stranger", "trial").unwrap_err().to_string(),
            "not_found"
        );

        research_runs::submit(&mut db,"owner",&json!({
            "idempotency_key":"legacy.w11","question":"Legacy only", "fixture":"pit_ic_v1","budget_units":1
        })).unwrap();
        assert_eq!(
            inspect(&db, "owner", "legacy").unwrap_err().to_string(),
            "not_found"
        );
    }

    #[test]
    fn queued_and_cancelled_points_preserve_reservations_and_missing_metrics() {
        let mut db = database();
        let first = submit(&mut db, "owner", "trial", 0);
        approve(&mut db, &first);
        research_runs::recover(&mut db).unwrap();
        let second = submit(&mut db, "owner", "trial", 1);
        research_runs::cancel(
            &mut db,
            "owner",
            second["run_id"].as_str().unwrap(),
            second["definition_sha256"].as_str().unwrap(),
            0,
        )
        .unwrap();
        let third = submit(&mut db, "owner", "trial", 2);
        approve(&mut db, &third);
        research_runs::cancel(
            &mut db,
            "owner",
            third["run_id"].as_str().unwrap(),
            third["definition_sha256"].as_str().unwrap(),
            1,
        )
        .unwrap();
        let value = inspect(&db, "owner", "trial").unwrap();
        assert_eq!(value["status"], "incomplete");
        assert_eq!(value["attempts"][0]["status"], "queued");
        assert_eq!(value["attempts"][1]["status"], "cancelled");
        assert!(value["attempts"][1]["attempt"].is_null());
        assert!(value["attempts"][1]["manifest_sha256"].is_null());
        assert_eq!(value["attempts"][2]["attempt"], 1);
        assert_eq!(value["attempts"][2]["reason"], "owner_cancelled");
        assert_eq!(value["usage"]["recipe_attempts"], 2);
        assert_eq!(value["usage"]["spent_units"], 0);
        assert_eq!(value["usage"]["reserved_units"], 1);
        assert!(value["shared_worker_runtime"].is_null());
        for row in value["attempts"].as_array().unwrap() {
            assert!(row["metrics"]["pearson_ic"]["value"].is_null());
            assert!(row["result_sha256"].is_null());
        }
        assert_eq!(
            research_runs::retry(
                &mut db,
                "owner",
                first["run_id"].as_str().unwrap(),
                first["definition_sha256"].as_str().unwrap(),
                1
            )
            .unwrap_err()
            .to_string(),
            "state_conflict"
        );
    }

    #[test]
    fn malformed_requests_are_rejected_before_any_grid_read() {
        let db = database();
        for body in [
            b"null".as_slice(),
            b"[]",
            b"[\"trial\"]",
            b"{}",
            b"{\"study_key\":null}",
            b"{\"study_key\":\"trial\",\"owner\":\"other\"}",
            b"{\"study_key\":\"a\",\"study_key\":\"a\"}",
        ] {
            assert_eq!(
                read(&db, "owner", body).unwrap_err().to_string(),
                "invalid_input"
            );
        }
        for key in [
            "".to_string(),
            "x".repeat(111),
            "a/b".into(),
            "\u{4e2d}".into(),
            "a\0b".into(),
        ] {
            assert_eq!(
                inspect(&db, "owner", &key).unwrap_err().to_string(),
                "invalid_input"
            );
        }
        assert_eq!(
            read(&db, "owner", &vec![b' '; 2049])
                .unwrap_err()
                .to_string(),
            "invalid_input"
        );
        assert_eq!(
            read(&db, "bad/owner", b"{\"study_key\":\"trial\"}")
                .unwrap_err()
                .to_string(),
            "invalid_input"
        );
    }

    #[test]
    fn frozen_plan_source_and_budget_mutations_cannot_supply_metrics() {
        let mut db = database();
        let run = submit(&mut db, "owner", "trial", 0);
        let instance = research_runs::grid_instance_digest("owner", "trial").unwrap();
        checked_plan(&run, "factor_grid_11_v1", &instance).unwrap();
        for path in ["plan", "source", "instance", "preflight"] {
            let mut changed = run.clone();
            let definition = &mut changed["definition"];
            match path {
                "plan" => {
                    definition["execution_admission"]["grid_plan"]["max_retries"] = json!(1);
                    definition["execution_admission"]["grid_plan_sha256"] = json!(policy::digest(
                        &definition["execution_admission"]["grid_plan"]
                    ));
                }
                "source" => definition["inputs"]["documents"][4]["content"] = json!("{}"),
                "instance" => {
                    definition["execution_admission"]["study_instance_sha256"] =
                        json!("b".repeat(64))
                }
                _ => definition["preflight"]["receipt"]["validated"] = json!(true),
            }
            assert_eq!(
                checked_plan(&changed, "factor_grid_11_v1", &instance)
                    .unwrap_err()
                    .to_string(),
                "integrity_failed",
                "{path}"
            );
        }
        let mut hidden_retry = run.clone();
        hidden_retry["attempt_number"] = json!(2);
        assert!(singleton_usage(&hidden_retry).is_err());
        let mut extra_budget = run.clone();
        extra_budget["budget"]["limit_units"] = json!(2);
        assert!(singleton_usage(&extra_budget).is_err());
        let mut forged_success = run.clone();
        forged_success["status"] = json!("succeeded");
        assert!(singleton_usage(&forged_success).is_err());

        // Test storage corruption separately from unsupported-but-well-hashed
        // definition content; this database is a fresh in-memory fixture.
        db.execute_batch("DROP TRIGGER runs_definition_immutable")
            .unwrap();
        db.execute(
            "UPDATE runs SET definition=json_set(definition,'$.question','changed') WHERE id=?",
            [run["run_id"].as_str().unwrap()],
        )
        .unwrap();
        assert_eq!(
            inspect(&db, "owner", "trial").unwrap_err().to_string(),
            "integrity_failed"
        );
    }
}
