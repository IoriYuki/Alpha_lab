//! Read-only accounting for a fixed synthetic grid, including duplicate work.
use crate::{policy, research_audit, research_grid, research_weighted_difference as weighted};
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Value};

const METHOD: &str = "independent_weighted_difference_pit_oracle";
const LIMITATIONS: [&str; 4] = [
    "Counts describe one fixed synthetic grid, not scientific validation or candidate selection.",
    "Positive coefficient ratios identify only this frozen expression and context; they do not establish economic interchangeability.",
    "Execution CPU covers the attempt thread and reaped subprocesses; full real-world costs are unknown.",
    "Run and audit snapshots are separate; no cross-database atomic snapshot is claimed.",
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    study_key: String,
}

#[derive(Clone, Copy)]
struct Cpu {
    value: Option<u64>,
    reason: Option<&'static str>,
}
impl Cpu {
    fn known(value: u64) -> Self {
        Self {
            value: Some(value),
            reason: None,
        }
    }
    fn unknown(reason: &'static str) -> Self {
        Self {
            value: None,
            reason: Some(reason),
        }
    }
    fn add(self, other: Self) -> Self {
        let priority = |reason| match reason {
            "execution_in_progress" => 0,
            "missing_execution_measurement" => 1,
            "cpu_measurement_unavailable" => 2,
            _ => 3,
        };
        match (self.reason, other.reason) {
            (Some(a), Some(b)) => Self::unknown(if priority(a) <= priority(b) { a } else { b }),
            (Some(reason), _) | (_, Some(reason)) => Self::unknown(reason),
            _ => self
                .value
                .unwrap()
                .checked_add(other.value.unwrap())
                .map(Self::known)
                .unwrap_or_else(|| Self::unknown("cpu_total_overflow")),
        }
    }
}

fn keys(value: &Value, names: &[&str]) -> bool {
    value.as_object().is_some_and(|object| {
        object.len() == names.len() && names.iter().all(|name| object.contains_key(*name))
    })
}
fn pair(value: &Value) -> Option<u64> {
    value["user_cpu_us"]
        .as_u64()?
        .checked_add(value["system_cpu_us"].as_u64()?)
}

/// Check the saved measurement's own arithmetic and the two fixed worker
/// identities. Unsupported, incomplete or missing measurement is not zero cost.
fn measured_cpu(run: &Value, usage: &Value) -> Cpu {
    let unknown = || Cpu::unknown("cpu_measurement_unavailable");
    if !keys(
        usage,
        &[
            "schema_version",
            "method",
            "wall_ns",
            "thread",
            "subprocesses",
            "total_cpu_us",
            "total_cpu_reason",
        ],
    ) || usage["schema_version"] != 1
        || usage["method"] != "linux_rusage_thread_wait4"
        || usage["wall_ns"].as_u64().is_none()
        || !keys(
            &usage["thread"],
            &["user_cpu_us", "system_cpu_us", "reason"],
        )
        || !usage["thread"]["reason"].is_null()
    {
        return unknown();
    }
    let Some(mut total) = pair(&usage["thread"]) else {
        return unknown();
    };
    let Some(workers) = usage["subprocesses"].as_array() else {
        return unknown();
    };
    let expected = [
        &run["definition"]["recipe"]["manifest"]["transformation"]["generator_worker_sha256"],
        &run["definition"]["execution_admission"]["grid_plan"]["engine"]["worker_sha256"],
    ];
    if workers.len() > expected.len() || (run["status"] == "succeeded" && workers.len() != 2) {
        return unknown();
    }
    for (index, worker) in workers.iter().enumerate() {
        if !keys(
            worker,
            &[
                "sequence",
                "worker_sha256",
                "state",
                "exit_code",
                "wall_ns",
                "user_cpu_us",
                "system_cpu_us",
                "reason",
            ],
        ) || worker["sequence"] != index as u64 + 1
            || expected[index].as_str().is_none()
            || worker["worker_sha256"] != *expected[index]
        {
            return unknown();
        }
        if worker["state"] == "not_started" {
            if run["status"] == "succeeded"
                || !matches!(
                    worker["reason"].as_str(),
                    Some("input_too_large" | "host_path_unavailable")
                )
                || ["exit_code", "wall_ns", "user_cpu_us", "system_cpu_us"]
                    .iter()
                    .any(|key| !worker[key].is_null())
            {
                return unknown();
            }
            continue;
        }
        if worker["state"] != "exited"
            || !worker["reason"].is_null()
            || worker["exit_code"].as_i64().is_none()
            || worker["wall_ns"].as_u64().is_none()
            || (run["status"] == "succeeded" && worker["exit_code"] != 0)
        {
            return unknown();
        }
        let Some(cpu) = pair(worker) else {
            return unknown();
        };
        let Some(sum) = total.checked_add(cpu) else {
            return Cpu::unknown("cpu_total_overflow");
        };
        total = sum;
    }
    if usage["total_cpu_reason"].is_null() && usage["total_cpu_us"].as_u64() == Some(total) {
        Cpu::known(total)
    } else if usage["total_cpu_reason"] == "cpu_total_overflow" {
        Cpu::unknown("cpu_total_overflow")
    } else {
        unknown()
    }
}

fn run_cpu(run: &Value, spent: u64) -> Result<Cpu> {
    if spent == 0 {
        return Ok(Cpu::known(0));
    }
    if run["status"] == "running" {
        return Ok(Cpu::unknown("execution_in_progress"));
    }
    let attempts = run["attempts"].as_array().context("integrity_failed")?;
    let mut charged = 0;
    let mut cpu = Cpu::known(0);
    for attempt in attempts {
        let units = attempt["spent_units"]
            .as_u64()
            .context("integrity_failed")?;
        ensure!(units <= 1, "integrity_failed");
        if units == 0 {
            continue;
        }
        charged += units;
        let sample = match attempt["manifest"].get("resource_usage") {
            Some(usage) => measured_cpu(run, usage),
            None => Cpu::unknown("missing_execution_measurement"),
        };
        cpu = cpu.add(sample);
    }
    ensure!(charged == spent, "integrity_failed");
    Ok(cpu)
}

fn terminal(status: &Value) -> bool {
    matches!(
        status.as_str(),
        Some("succeeded" | "blocked" | "failed" | "interrupted" | "cancelled")
    )
}
fn final_review(review: &Value) -> bool {
    matches!(
        review["status"].as_str(),
        Some("matched" | "mismatch" | "blocked")
    )
}
fn matched(row: &Value) -> bool {
    row["status"] == "succeeded"
        && row["review"]["status"] == "matched"
        && row["review"]["method"] == METHOD
}
fn empty_review(status: &str) -> Value {
    json!({"status":status,"review_id":null,"assignment_sha256":null,
        "verification_sha256":null,"method":null})
}

fn coefficients(entry: &Value) -> Result<(u64, u64)> {
    let left = entry["parameters"]["left_weight"]
        .as_u64()
        .context("integrity_failed")?;
    let right = entry["parameters"]["right_weight"]
        .as_u64()
        .context("integrity_failed")?;
    ensure!(left > 0 && right > 0, "integrity_failed");
    let (mut a, mut b) = (left, right);
    while b != 0 {
        (a, b) = (b, a % b);
    }
    Ok((left / a, right / a))
}

fn rows(archive: &research_grid::GridArchive, reviews: &[Value]) -> Result<Vec<Value>> {
    let entries = archive.plan["grid"]
        .as_array()
        .context("integrity_failed")?;
    ensure!(
        entries.len() == 3 && archive.slots.len() == 3 && reviews.len() == 3,
        "integrity_failed"
    );
    let plan_sha = policy::digest(&archive.plan);
    let mut rows = Vec::with_capacity(3);
    for (index, (fixture, slot)) in weighted::GRID_MEMBERS.into_iter().enumerate() {
        let entry = &entries[index];
        let (left, right) = coefficients(entry)?;
        let model = policy::digest(&json!({"version":"positive-coefficient-ratio-v1",
            "plan_sha256":plan_sha,"left_weight":left,"right_weight":right}));
        let mut row = json!({"slot":slot,"fixture":fixture,"factor_sha256":entry["factor_sha256"],
            "model_sha256":model,"normalized_coefficients":{"left_weight":left,"right_weight":right},
            "run_id":null,"definition_sha256":null,"attempt":null,"manifest_sha256":null,
            "status":"not_submitted","charged_attempts":0,"work_units":0,
            "execution_cpu_us":0,"cpu_reason":null,"review":reviews[index]});
        match &archive.slots[index] {
            research_grid::Slot::Missing => {}
            research_grid::Slot::Occupied => row["status"] = json!("unavailable"),
            research_grid::Slot::Registered(run) => {
                let usage = research_grid::singleton_usage(run)?;
                let spent = usage["spent_units"].as_u64().context("integrity_failed")?;
                let cpu = run_cpu(run, spent)?;
                for field in ["run_id", "definition_sha256", "manifest_sha256", "status"] {
                    row[field] = run[field].clone();
                }
                row["attempt"] = if usage["approved_attempts"] == 1 {
                    json!(1)
                } else {
                    Value::Null
                };
                row["charged_attempts"] = json!(spent);
                row["work_units"] = json!(spent);
                row["execution_cpu_us"] = json!(cpu.value);
                row["cpu_reason"] = json!(cpu.reason);
            }
        }
        rows.push(row);
    }
    Ok(rows)
}

fn models(rows: &[Value]) -> Vec<Value> {
    let mut groups: Vec<Value> = Vec::new();
    for row in rows {
        if groups
            .iter()
            .any(|group| group["model_sha256"] == row["model_sha256"])
        {
            continue;
        }
        let members: Vec<_> = rows
            .iter()
            .filter(|item| item["model_sha256"] == row["model_sha256"])
            .collect();
        let rejected = members.iter().any(|member| {
            (terminal(&member["status"]) && member["status"] != "succeeded")
                || (member["status"] == "succeeded"
                    && final_review(&member["review"])
                    && !matched(member))
        });
        let incomplete = members.iter().any(|member| !terminal(&member["status"]));
        let (status, reason) = if rejected {
            ("not_matched", Some("member_not_matched"))
        } else if incomplete {
            ("pending", Some("slot_incomplete"))
        } else if members.iter().all(|member| matched(member)) {
            ("matched", None)
        } else {
            ("pending", Some("review_incomplete"))
        };
        groups.push(json!({"model_sha256":row["model_sha256"],"normalized_coefficients":row["normalized_coefficients"],
            "slots":members.iter().map(|member|member["slot"].clone()).collect::<Vec<_>>(),
            "registered_runs":members.iter().filter(|member|!member["run_id"].is_null()).count(),
            "status":status,"reason":reason,"raw_matched_attempts":members.iter().filter(|member|matched(member)).count()}));
    }
    groups
}

fn ratio(numerator: Option<u64>, denominator: u64, incomplete: Option<&str>) -> Value {
    let reason = incomplete.or(if denominator == 0 {
        Some("zero_denominator")
    } else if numerator.is_none() {
        Some("cost_unknown")
    } else {
        None
    });
    json!({"value":if reason.is_none() { Some(numerator.unwrap() as f64 / denominator as f64) } else { None },
        "numerator":numerator,"denominator":denominator,"reason":reason})
}

fn outcome(
    study_key: &str,
    archive: &research_grid::GridArchive,
    reviews: &[Value],
    configured: bool,
) -> Result<Value> {
    let rows = rows(archive, reviews)?;
    let models = models(&rows);
    let registered = rows.iter().filter(|row| !row["run_id"].is_null()).count() as u64;
    let distinct = models
        .iter()
        .filter(|model| model["registered_runs"].as_u64().unwrap() > 0)
        .count() as u64;
    let charged = rows
        .iter()
        .map(|row| row["charged_attempts"].as_u64().unwrap())
        .sum::<u64>();
    let raw_matched = rows.iter().filter(|row| matched(row)).count() as u64;
    let unique = models
        .iter()
        .filter(|model| model["status"] == "matched")
        .count() as u64;
    let terminal_count = rows.iter().filter(|row| terminal(&row["status"])).count();
    let incomplete = if terminal_count != 3 {
        Some("grid_incomplete")
    } else if rows
        .iter()
        .any(|row| row["status"] == "succeeded" && !final_review(&row["review"]))
    {
        Some("reviews_incomplete")
    } else {
        None
    };
    let cpu = rows.iter().fold(Cpu::known(0), |total, row| {
        let value = row["execution_cpu_us"].as_u64();
        let reason = match row["cpu_reason"].as_str() {
            Some("execution_in_progress") => Some("execution_in_progress"),
            Some("missing_execution_measurement") => Some("missing_execution_measurement"),
            Some("cpu_measurement_unavailable") => Some("cpu_measurement_unavailable"),
            Some("cpu_total_overflow") => Some("cpu_total_overflow"),
            _ => None,
        };
        total.add(Cpu { value, reason })
    });
    Ok(
        json!({"schema_version":1,"scope":"synthetic_factor_grid_outcomes","policy_version":"grid-outcomes-v1",
        "status":if incomplete.is_none() {"complete"} else {"incomplete"},"study_key":study_key,
        "study_instance_sha256":archive.instance,"plan_sha256":policy::digest(&archive.plan),
        "audit_evidence":if configured {"configured_snapshot"} else {"not_configured"},
        "counting":{"deduplication":"positive_coefficient_ratio_within_verified_frozen_grid",
            "group_rule":"all_predeclared_members_succeeded_and_matched","http_submissions":"not_recorded",
            "cpu_scope":"attempt_thread_plus_reaped_subprocesses"},
        "counts":{"declared_slots":3,"registered_runs":registered,"charged_attempts":charged,
            "terminal_runs":terminal_count,"succeeded_runs":rows.iter().filter(|row|row["status"] == "succeeded").count(),
            "http_submissions":null,"distinct_candidate_models":distinct,"duplicate_registered_runs":registered-distinct,
            "raw_matched_attempts":raw_matched,"unique_matched_models":unique},
        "costs":{"work_units":charged,"paid_api_usd":0,"execution_cpu_us":cpu.value,"cpu_reason":cpu.reason,"real_full_cost_usd":null},
        "ratios":{"raw_matched_per_charged_attempt":ratio(Some(raw_matched),charged,incomplete),
            "unique_matched_per_candidate":ratio(Some(unique),distinct,incomplete),
            "work_units_per_unique_match":ratio(Some(charged),unique,incomplete),
            "execution_cpu_us_per_unique_match":ratio(cpu.value,unique,incomplete),
            "paid_api_usd_per_unique_match":ratio(Some(0),unique,incomplete)},
        "slots":rows,"models":models,"limitations":LIMITATIONS,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,
        "read_only":true,"review_signature_created":false}),
    )
}

pub(crate) fn read(
    runs: &Connection,
    audit: Option<(&Connection, &str)>,
    owner: &str,
    body: &[u8],
) -> Result<Value> {
    ensure!(
        body.len() <= 2048 && crate::workspace::owner_valid(owner),
        "invalid_input"
    );
    let request: Request = crate::research_service::request_object(body)?;
    let runs_tx = runs.unchecked_transaction()?;
    let audit_tx = audit
        .map(|(db, _)| db.unchecked_transaction())
        .transpose()?;
    let archive = research_grid::load_archive(&runs_tx, owner, &request.study_key)?;
    let mut reviews = Vec::with_capacity(3);
    for slot in &archive.slots {
        let review = match slot {
            research_grid::Slot::Registered(run) if !run["manifest_sha256"].is_null() => {
                match (&audit_tx, audit) {
                    (Some(tx), Some((_, reviewer))) => {
                        research_audit::grid_review(tx, owner, reviewer, run)?
                    }
                    _ => empty_review("unavailable"),
                }
            }
            _ => empty_review("not_applicable"),
        };
        reviews.push(review);
    }
    let result = outcome(&request.study_key, &archive, &reviews, audit.is_some())?;
    ensure!(
        serde_json::to_vec(&result)?.len() <= 16 * 1024,
        "integrity_failed"
    );
    if let Some(tx) = audit_tx {
        tx.commit()?;
    }
    runs_tx.commit()?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::research_runs;

    // Aggregation fixtures only; HTTP tests exercise real worker/audit records.
    fn run(index: usize, status: &str, cpu: Option<u64>) -> Value {
        let spent = u64::from(!matches!(
            status,
            "awaiting_approval" | "queued" | "cancelled"
        ));
        let active = matches!(status, "queued" | "running");
        let count = u64::from(active || terminal(&json!(status)) && status != "cancelled");
        let mut manifest = json!({"schema_version":1,"scope":"synthetic_research_attempt",
            "work_units":spent,"paid_api_cost_usd":0,"synthetic_only":true,"status":status});
        if let Some(cpu) = cpu {
            assert!(cpu >= 20);
            let workers = [("a".repeat(64), 5), ("b".repeat(64), cpu - 20)]
                .into_iter()
                .enumerate()
                .map(|(index, (sha, cpu))| {
                    json!({
                        "sequence":index+1,"worker_sha256":sha,"state":"exited","exit_code":0,
                        "wall_ns":100,"user_cpu_us":cpu,"system_cpu_us":0,"reason":null,
                    })
                })
                .collect::<Vec<_>>();
            manifest["resource_usage"] = json!({"schema_version":1,"method":"linux_rusage_thread_wait4",
                "wall_ns":1000,"thread":{"user_cpu_us":10,"system_cpu_us":5,"reason":null},
                "subprocesses":workers,"total_cpu_us":cpu,"total_cpu_reason":null});
        }
        let attempts = if count == 1 && !active {
            json!([{"attempt":1,"spent_units":spent,"manifest":manifest}])
        } else {
            json!([])
        };
        json!({"run_id":format!("{:032x}",index+1),"definition_sha256":"d".repeat(64),
            "definition":{"budget_units":1,"recipe":{"manifest":{"transformation":{"generator_worker_sha256":"a".repeat(64)}}},
                "execution_admission":{"grid_plan":{"engine":{"worker_sha256":"b".repeat(64)}}}},
            "manifest_sha256":if count == 1 && !active {json!("c".repeat(64))} else {Value::Null},
            "status":status,"attempt_number":count,"attempts":attempts,
            "active_attempt":if active {json!({"attempt":1})} else {Value::Null},
            "budget":{"limit_units":1,"spent_units":spent,"reserved_units":u64::from(status=="queued")},
            "costs":{"currency":"USD","paid_api_cost":0,"work_unit":"fixed_synthetic_invocation"}})
    }
    fn archive() -> research_grid::GridArchive {
        research_grid::GridArchive {
            instance: "f".repeat(64),
            plan: json!({"grid":[
                {"parameters":{"left_weight":1,"right_weight":1},"factor_sha256":"1".repeat(64)},
                {"parameters":{"left_weight":2,"right_weight":2},"factor_sha256":"2".repeat(64)},
                {"parameters":{"left_weight":1,"right_weight":2},"factor_sha256":"3".repeat(64)},
            ]}),
            slots: (0..3)
                .map(|index| research_grid::Slot::Registered(run(index, "succeeded", Some(1000))))
                .collect(),
        }
    }
    fn reviews() -> Vec<Value> {
        (0..3)
            .map(|_| {
                json!({"status":"matched","method":METHOD,"review_id":"e".repeat(32),
            "assignment_sha256":"a".repeat(64),"verification_sha256":"b".repeat(64)})
            })
            .collect()
    }

    #[test]
    fn duplicate_models_keep_all_charged_work_and_context_bound_identity() {
        let archive = archive();
        let result = outcome("grid", &archive, &reviews(), true).unwrap();
        assert_eq!(
            result["counts"],
            json!({"declared_slots":3,"registered_runs":3,
            "charged_attempts":3,"terminal_runs":3,"succeeded_runs":3,"http_submissions":null,
            "distinct_candidate_models":2,"duplicate_registered_runs":1,
            "raw_matched_attempts":3,"unique_matched_models":2})
        );
        assert_eq!(result["costs"]["execution_cpu_us"], 3000);
        assert_eq!(
            result["ratios"]["work_units_per_unique_match"]["value"],
            1.5
        );
        assert_eq!(
            result["ratios"]["execution_cpu_us_per_unique_match"]["value"],
            1500.0
        );
        assert_eq!(
            result["slots"][0]["model_sha256"],
            result["slots"][1]["model_sha256"]
        );
        assert_ne!(
            result["slots"][0]["factor_sha256"],
            result["slots"][1]["factor_sha256"]
        );
        let expected = policy::digest(&json!({"version":"positive-coefficient-ratio-v1",
            "plan_sha256":policy::digest(&archive.plan),"left_weight":1,"right_weight":1}));
        assert_eq!(result["models"][0]["model_sha256"], expected);
        assert_eq!(result["models"][0]["slots"], json!(["w11", "w22"]));
        assert_eq!(result["status"], "complete");
        assert!(result["costs"]["real_full_cost_usd"].is_null());
    }

    #[test]
    fn incomplete_and_pending_reviews_do_not_claim_a_completed_grid_rate() {
        let mut archive = archive();
        let mut reviews = reviews();
        reviews[1] = empty_review("assigned");
        let result = outcome("grid", &archive, &reviews, true).unwrap();
        assert_eq!(result["counts"]["raw_matched_attempts"], 2);
        assert_eq!(result["counts"]["unique_matched_models"], 1);
        assert_eq!(result["models"][0]["reason"], "review_incomplete");
        assert_eq!(
            result["ratios"]["unique_matched_per_candidate"]["denominator"],
            2
        );
        assert_eq!(
            result["ratios"]["unique_matched_per_candidate"]["reason"],
            "reviews_incomplete"
        );
        archive.slots[1] = research_grid::Slot::Missing;
        let result = outcome("grid", &archive, &reviews, true).unwrap();
        assert_eq!(result["counts"]["registered_runs"], 2);
        assert_eq!(result["counts"]["duplicate_registered_runs"], 0);
        assert_eq!(result["models"][0]["reason"], "slot_incomplete");
        assert_eq!(
            result["ratios"]["raw_matched_per_charged_attempt"]["reason"],
            "grid_incomplete"
        );
    }

    #[test]
    fn mismatch_and_failed_duplicate_cannot_be_hidden_by_a_matched_member() {
        let mut archive = archive();
        let mut reviews = reviews();
        reviews[1]["status"] = json!("mismatch");
        let result = outcome("grid", &archive, &reviews, true).unwrap();
        assert_eq!(result["status"], "complete");
        assert_eq!(result["models"][0]["status"], "not_matched");
        assert_eq!(result["counts"]["raw_matched_attempts"], 2);
        assert_eq!(result["counts"]["unique_matched_models"], 1);
        assert_eq!(result["costs"]["work_units"], 3);
        assert_eq!(
            result["ratios"]["raw_matched_per_charged_attempt"]["value"],
            2.0 / 3.0
        );
        archive.slots[1] = research_grid::Slot::Registered(run(1, "failed", None));
        reviews[1]["status"] = json!("blocked");
        let result = outcome("grid", &archive, &reviews, true).unwrap();
        assert_eq!(result["slots"][1]["review"]["status"], "blocked");
        assert_eq!(result["costs"]["work_units"], 3);
        assert_eq!(
            result["costs"]["cpu_reason"],
            "missing_execution_measurement"
        );
        assert!(result["costs"]["execution_cpu_us"].is_null());
        assert_eq!(
            result["ratios"]["execution_cpu_us_per_unique_match"]["reason"],
            "cost_unknown"
        );
        assert_eq!(
            result["ratios"]["paid_api_usd_per_unique_match"]["value"],
            0.0
        );
    }

    #[test]
    fn no_matches_and_unconfigured_audit_keep_zero_denominators_unavailable() {
        let mut archive = archive();
        archive.slots = (0..3)
            .map(|index| research_grid::Slot::Registered(run(index, "failed", Some(1000))))
            .collect();
        let reviews = vec![empty_review("unavailable"); 3];
        let result = outcome("grid", &archive, &reviews, false).unwrap();
        assert_eq!(result["status"], "complete");
        assert_eq!(result["audit_evidence"], "not_configured");
        assert_eq!(result["counts"]["unique_matched_models"], 0);
        assert_eq!(result["costs"]["work_units"], 3);
        for name in [
            "work_units_per_unique_match",
            "execution_cpu_us_per_unique_match",
            "paid_api_usd_per_unique_match",
        ] {
            assert_eq!(result["ratios"][name]["reason"], "zero_denominator");
            assert!(result["ratios"][name]["value"].is_null());
        }
        archive.slots = (0..3)
            .map(|index| research_grid::Slot::Registered(run(index, "cancelled", None)))
            .collect();
        let result = outcome("grid", &archive, &reviews, false).unwrap();
        assert_eq!(result["costs"]["execution_cpu_us"], 0);
        assert_eq!(
            result["ratios"]["raw_matched_per_charged_attempt"]["reason"],
            "zero_denominator"
        );
    }

    #[test]
    fn cpu_samples_are_bound_complete_and_arithmetically_consistent() {
        let mut run = run(0, "succeeded", Some(1000));
        assert_eq!(run_cpu(&run, 1).unwrap().value, Some(1000));
        run["attempts"][0]["manifest"]["resource_usage"]["total_cpu_us"] = json!(999);
        assert_eq!(
            run_cpu(&run, 1).unwrap().reason,
            Some("cpu_measurement_unavailable")
        );
        run["attempts"][0]["manifest"]["resource_usage"]["total_cpu_us"] = json!(1000);
        run["attempts"][0]["manifest"]["resource_usage"]["subprocesses"][1]["worker_sha256"] =
            json!("c".repeat(64));
        assert_eq!(run_cpu(&run, 1).unwrap().value, None);
        assert_eq!(
            Cpu::known(u64::MAX).add(Cpu::known(1)).reason,
            Some("cpu_total_overflow")
        );
        assert_eq!(
            Cpu::unknown("missing_execution_measurement")
                .add(Cpu::unknown("execution_in_progress"))
                .reason,
            Some("execution_in_progress")
        );
    }

    #[test]
    fn public_read_is_owner_scoped_idempotent_and_does_not_write() {
        let mut runs = Connection::open_in_memory().unwrap();
        runs.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let body = json!({"idempotency_key":"grid.w11","fixture":"factor_grid_11_v1",
            "question":"Count this fixed grid.","budget_units":1});
        research_runs::submit(&mut runs, "owner", &body).unwrap();
        research_runs::submit(&mut runs, "owner", &body).unwrap();
        let changes = runs.total_changes();
        runs.execute_batch("PRAGMA query_only=ON").unwrap();
        let request = br#"{"study_key":"grid"}"#;
        let report = read(&runs, None, "owner", request).unwrap();
        assert_eq!(read(&runs, None, "owner", request).unwrap(), report);
        assert_eq!(report["counts"]["registered_runs"], 1);
        assert_eq!(report["counts"]["charged_attempts"], 0);
        assert!(report["counts"]["http_submissions"].is_null());
        assert_eq!(report["slots"][0]["review"]["status"], "not_applicable");
        assert_eq!(
            read(&runs, None, "other", request).unwrap_err().to_string(),
            "not_found"
        );
        for invalid in [
            br#"["grid"]"#.as_slice(),
            br#"{"study_key":"grid","extra":1}"#,
            br#"{"study_key":"grid","study_key":"other"}"#,
        ] {
            assert!(read(&runs, None, "owner", invalid).is_err());
        }
        assert_eq!(runs.total_changes(), changes);
    }
}
