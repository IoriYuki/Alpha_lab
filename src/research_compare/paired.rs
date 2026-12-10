//! Read-only candidate-minus-baseline projection for one frozen study instance.
use super::*;
use std::collections::BTreeMap;

const BASELINE: &str = "portfolio_study_baseline_v1";
const CANDIDATE: &str = "portfolio_study_candidate_v1";
const RESOURCE_METHOD: &str = "linux_rusage_thread_wait4";
const EXACT: i64 = 9_007_199_254_740_991;
const CHECKS: [&str; 14] = [
    "opposite_fixed_arms",
    "registered_originals",
    "study_instance",
    "study_question",
    "shared_plan_and_observations",
    "common_query",
    "frozen_code",
    "execution_policy",
    "declared_environment",
    "study_budget",
    "completed_attempts",
    "receipt_bindings",
    "ledger_accounting",
    "worker_identity",
];

pub(super) fn is_arm(fixture: Option<&str>) -> bool {
    matches!(fixture, Some(BASELINE | CANDIDATE))
}

fn check(id: &str, matched: bool, reason: &str) -> Value {
    json!({"id":id,"status":if matched {"matched"} else {"mismatch"},"reason":reason})
}

fn document(attempt: &Attempt, slot: &str) -> Option<Value> {
    let descriptor = attempt.definition["inputs"]["documents"]
        .as_array()?
        .iter()
        .find(|d| d["slot"] == slot)?;
    serde_json::from_str(descriptor["content"].as_str()?).ok()
}

fn document_sha(attempt: &Attempt, slot: &str) -> Option<String> {
    let descriptor = attempt.definition["inputs"]["documents"]
        .as_array()?
        .iter()
        .find(|d| d["slot"] == slot)?;
    hex(&descriptor["sha256"])
}

fn common_hash(left: Option<String>, right: Option<String>) -> Value {
    match (left, right) {
        (Some(left), Some(right)) if left == right => json!(left),
        _ => Value::Null,
    }
}

fn common_documents(attempt: &Attempt) -> Option<BTreeMap<String, Value>> {
    if !attempt.inputs_known {
        return None;
    }
    let docs = attempt.definition["inputs"]["documents"].as_array()?;
    if docs.len() != 8 {
        return None;
    }
    let mut common = BTreeMap::new();
    for document in docs {
        let slot = document["slot"].as_str()?;
        if slot != "query" {
            common.insert(slot.to_owned(), document.clone());
        }
    }
    let expected = [
        "observations",
        "plan",
        "quotes",
        "roster1",
        "roster2",
        "roster3",
        "scores",
    ];
    (common.keys().map(String::as_str).eq(expected)).then_some(common)
}

fn shared_policy(attempt: &Attempt) -> Option<String> {
    execution_policy(attempt)?;
    wrapped_hash(&attempt.definition["recipe"])?;
    let recipe = &attempt.definition["recipe"]["manifest"];
    if recipe["version"] != 1
        || recipe["calculator"] != "research_portfolio_study::evaluate"
        || recipe["inputs_sha256"] != attempt.definition["inputs"]["sha256"]
    {
        return None;
    }
    let mut policy = attempt.definition["policy"]["manifest"].clone();
    let object = policy.as_object_mut()?;
    for field in [
        "question_sha256",
        "budget_units",
        "fixture",
        "recipe_sha256",
    ] {
        object.remove(field);
    }
    Some(policy::canonical(&policy))
}

fn code_identity(attempt: &Attempt) -> Option<String> {
    let code = &attempt.definition["code"]["manifest"];
    if code["package"] != "alpha-lab"
        || !code["package_version"]
            .as_str()
            .is_some_and(|v| !v.is_empty() && v.len() <= 80)
        || code["executable"]["kind"] != "running_linux_executable_bytes"
        || hex(&code["executable"]["sha256"]).is_none()
    {
        return None;
    }
    wrapped_hash(&attempt.definition["code"])
}

fn equal_known(left: Option<String>, right: Option<String>) -> bool {
    matches!((left,right),(Some(left),Some(right)) if left==right)
}

fn stats(attempt: &Attempt) -> Value {
    json!({"run_id":attempt.summary["run_id"],"selected_attempt":attempt.selected["attempt"],
        "attempt_count":attempt.history["attempt_number"],"spent_units":attempt.history["budget"]["spent_units"],
        "reserved_units":attempt.history["budget"]["reserved_units"],"active_attempt":attempt.history["active_attempt"]["attempt"]})
}

fn archived_resources(attempt: &Attempt) -> Option<(u64, Option<u64>)> {
    let usage = &attempt.selected["manifest"]["resource_usage"];
    if attempt.selected["spent_units"] != 1
        || attempt.selected["started_at"].as_u64().is_none()
        || !matches!(
            attempt.selected["status"].as_str(),
            Some("succeeded" | "blocked" | "failed")
        )
        || usage["schema_version"] != 1
        || usage["method"] != RESOURCE_METHOD
    {
        return None;
    }
    let cpu = match usage.get("total_cpu_us")? {
        Value::Null => None,
        value => Some(value.as_u64()?),
    };
    Some((usage["wall_ns"].as_u64()?, cpu))
}

fn resource_summary(attempt: &Attempt, observed: Option<(u64, Option<u64>)>) -> Value {
    let (wall_ns, total_cpu_us) = observed.unzip();
    json!({"run_id":attempt.summary["run_id"],"attempt":attempt.summary["attempt"],
        "manifest_sha256":attempt.summary["manifest_sha256"],
        "status":if observed.is_some() {"measured"} else {"unknown"},
        "method":observed.map(|_| RESOURCE_METHOD),"wall_ns":wall_ns,"total_cpu_us":total_cpu_us.flatten()})
}

fn singleton_charge(attempt: &Attempt) -> bool {
    attempt.definition["budget_units"] == 1
        && attempt.history["budget"]["limit_units"] == 1
        && attempt.history["budget"]["reserved_units"] == 0
        && attempt.history["budget"]["spent_units"] == 1
        && attempt.history["attempt_number"] == 1
        && attempt.history["active_attempt"].is_null()
        && attempt.history["attempts"]
            .as_array()
            .is_some_and(|a| a.len() == 1)
        && attempt.selected["attempt"] == 1
        && attempt.selected["spent_units"] == 1
        && attempt.selected["manifest"]["paid_api_cost_usd"] == 0
}

fn integer(value: &Value, positive: bool) -> Option<i64> {
    value
        .as_i64()
        .filter(|n| (-EXACT..=EXACT).contains(n) && (!positive || *n >= 0))
}

fn exact_return(value: &Value, pnl: i64, capital: i64) -> bool {
    value.as_f64().is_some_and(|value| {
        value.is_finite()
            && (value - pnl as f64 / capital as f64).abs()
                <= 1e-12 + 1e-15 * (pnl as f64 / capital as f64).abs()
    })
}

/// Match the established offline projection. These checks inspect stored artifacts;
/// they neither invoke Qlib again nor constitute an independent performance audit.
fn metrics(attempt: &Attempt) -> Option<Value> {
    if !attempt.succeeded() || !attempt.receipt_bound() {
        return None;
    }
    let query = attempt.query.as_ref()?;
    let result = &attempt.result()["result"];
    if result["ledger_verified"] != true
        || result["engine"] != "qlib.backtest.position.Position.update_order"
        || result["engine_commit"] != "8a165037314818e6d6b93dc165841e5582063a74"
    {
        return None;
    }
    let worker = hex(&result["worker_sha256"])?;
    if result["input_sha256"] != policy::digest(&result["worker_input"]) {
        return None;
    }
    let capital = integer(&query["initial_cash_minor"], true).filter(|n| *n > 0)?;
    let gross = integer(&result["gross_pnl_minor"], false)?;
    let net = integer(&result["net_pnl_minor"], false)?;
    let fees = integer(&result["total_fees_minor"], true)?;
    let ending = integer(&result["ending_cash_minor"], true)?;
    let drawdown = result["max_drawdown"]
        .as_f64()
        .filter(|n| n.is_finite() && (0.0..=1.0).contains(n))?;
    if net != gross.checked_sub(fees)?
        || net != ending.checked_sub(capital)?
        || !exact_return(&result["net_return"], net, capital)
        || !exact_return(&result["gross_return"], gross, capital)
    {
        return None;
    }
    let periods = result["periods"].as_array()?;
    let requested = query["periods"].as_array()?;
    if periods.len() != requested.len()
        || !periods.iter().zip(requested).all(|(actual, wanted)| {
            actual["decision_utc_s"] == wanted["decision_utc_s"]
                && actual["execution_utc_s"] == wanted["execution_utc_s"]
        })
    {
        return None;
    }
    let fills = result["executions"].as_array()?;
    let ledger = result["ledger"].as_array()?;
    if !(1..=64).contains(&fills.len()) || ledger.len() != fills.len() {
        return None;
    }
    let mut fee_sum = 0_i64;
    let mut turnover = 0_i64;
    for fill in fills {
        let notional = integer(&fill["notional_minor"], true).filter(|n| *n > 0)?;
        let fee = integer(&fill["fee_minor"], true)?;
        turnover = turnover.checked_add(notional).filter(|n| *n <= EXACT)?;
        fee_sum = fee_sum.checked_add(fee).filter(|n| *n <= EXACT)?;
    }
    let last = ledger.last()?;
    if fee_sum != fees
        || last["positions"] != json!({})
        || last["cash"].as_f64() != Some(ending as f64)
    {
        return None;
    }
    Some(
        json!({"net_pnl_minor":net,"gross_pnl_minor":gross,"fees_minor":fees,"ending_cash_minor":ending,
        "net_return":result["net_return"],"gross_return":result["gross_return"],"max_drawdown":drawdown,
        "gross_traded_notional_minor":turnover,"gross_turnover_of_initial_cash":turnover as f64/capital as f64,
        "worker_sha256":worker}),
    )
}

pub(super) fn project(left: Attempt, right: Attempt) -> Value {
    let mut response = json!({"schema_version":1,"scope":"synthetic_paired_portfolio_comparison",
        "comparison_version":"fixed-paired-portfolio-study-v1","status":"not_comparable",
        "left":left.summary,"right":right.summary,
        "study_instance_sha256":common_hash(hex(&left.definition["execution_admission"]["study_instance_sha256"]),hex(&right.definition["execution_admission"]["study_instance_sha256"])),
        "plan_sha256":common_hash(document_sha(&left,"plan"),document_sha(&right,"plan")),
        "observations_sha256":common_hash(document_sha(&left,"observations"),document_sha(&right,"observations")),
        "checks":[],"usage":{"scope":"selected_study_instance_all_attempts","baseline":null,"candidate":null,
            "replay_invocations":null,"retries":null,"max_replay_invocations":2,"max_retries":0},
        "comparison":null,"net_improved":null,"after_cost_reversal":null,
        "split_evidence":{"clock_source":"declared_synthetic_clocks","historical_preregistration_verified":false,"independently_sealed_holdout_verified":false},
        "ranking":null,"limitations":[
            "This read-only projection compares the two archived synthetic arms; no replay or independent metric verification is performed.",
            "Only one owner-bound study instance with one charged attempt per arm and no retry can yield a paired effect. All approvals and attempts of both runs participate.",
            "The plan declares a synthetic holdout and freeze clock; neither historical preregistration nor an independently sealed market holdout is established.",
            "Drawdown covers initial cash, the declared execution marks and terminal cash only. Dependency binary hashes and real-market validity are not verified.",
            "Candidate-minus-baseline differences are bounded software measurements, not ranking, financial adoption or deployment permission."
        ],"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    let pair = match (left.fixture(), right.fixture()) {
        (Some(BASELINE), Some(CANDIDATE)) => Some((&left, &right)),
        (Some(CANDIDATE), Some(BASELINE)) => Some((&right, &left)),
        _ => None,
    };
    let Some((baseline, candidate)) = pair else {
        response["checks"]=json!(CHECKS.iter().enumerate().map(|(i,id)|json!({"id":id,"status":if i==0 {"mismatch"} else {"blocked"},"reason":"opposite_arms_required"})).collect::<Vec<_>>());
        return response;
    };
    if !response["study_instance_sha256"].is_null() {
        let baseline_usage = archived_resources(baseline);
        let candidate_usage = archived_resources(candidate);
        if baseline_usage.is_some() || candidate_usage.is_some() {
            response["resource_usage"] = json!({"scope":"selected_archived_portfolio_attempts",
                "baseline":resource_summary(baseline, baseline_usage),
                "candidate":resource_summary(candidate, candidate_usage)});
        }
    }
    let mut checks = vec![check(
        CHECKS[0],
        true,
        "opposite_baseline_and_candidate_arms",
    )];
    checks.push(check(
        CHECKS[1],
        baseline.inputs_known && candidate.inputs_known,
        "exact_registered_original_documents_required",
    ));
    checks.push(check(
        CHECKS[2],
        !response["study_instance_sha256"].is_null(),
        "same_verified_owner_bound_study_instance_required",
    ));
    checks.push(check(
        CHECKS[3],
        baseline.definition["question"].as_str().is_some()
            && baseline.definition["question"] == candidate.definition["question"],
        "same_frozen_question_required",
    ));
    let common = match (common_documents(baseline), common_documents(candidate)) {
        (Some(a), Some(b)) => a == b,
        _ => false,
    };
    let plan = document(baseline, "plan").unwrap_or(Value::Null);
    let expected_budget = json!({"max_replay_invocations":2,"max_retries":0,"max_model_calls":0,"max_paid_api_cost_usd":0});
    let plan_valid = plan["schema_version"] == 1
        && plan["mode"] == "synthetic_portfolio_marginal_study"
        && plan["plan_id"] == "fixed-synthetic-portfolio-overlay-v1"
        && plan["budget"] == expected_budget
        && plan["observations_sha256"] == response["observations_sha256"];
    checks.push(check(
        CHECKS[4],
        common && plan_valid,
        "same_pinned_plan_observations_and_all_shared_originals_required",
    ));
    let query_match = match (&baseline.query, &candidate.query) {
        (Some(base), Some(candidate)) => {
            let mut a = base.clone();
            let mut b = candidate.clone();
            let a_field = a.as_object_mut().and_then(|o| o.remove("score_field"));
            let b_field = b.as_object_mut().and_then(|o| o.remove("score_field"));
            a_field == Some(json!("baseline"))
                && b_field == Some(json!("baseline_plus_fixed_overlay"))
                && a == b
                && plan["selection"]["baseline_score"] == "baseline"
                && plan["selection"]["candidate_score"] == "baseline_plus_fixed_overlay"
        }
        _ => false,
    };
    checks.push(check(
        CHECKS[5],
        query_match,
        "queries_must_differ_only_in_the_two_declared_score_fields",
    ));
    checks.push(check(
        CHECKS[6],
        equal_known(code_identity(baseline), code_identity(candidate)),
        "same_archived_executable_and_source_manifest_required",
    ));
    checks.push(check(
        CHECKS[7],
        equal_known(shared_policy(baseline), shared_policy(candidate)),
        "same_bound_execution_policy_except_fixed_arm_recipe_required",
    ));
    checks.push(check(
        CHECKS[8],
        equal_known(environment(baseline), environment(candidate)),
        "same_declared_environment_required_not_binary_attestation",
    ));
    let base_stats = stats(baseline);
    let candidate_stats = stats(candidate);
    let calls = base_stats["spent_units"]
        .as_u64()
        .zip(candidate_stats["spent_units"].as_u64())
        .and_then(|(a, b)| a.checked_add(b));
    let retries = base_stats["attempt_count"]
        .as_u64()
        .zip(candidate_stats["attempt_count"].as_u64())
        .and_then(|(a, b)| a.saturating_sub(1).checked_add(b.saturating_sub(1)));
    response["usage"]["baseline"] = base_stats;
    response["usage"]["candidate"] = candidate_stats;
    response["usage"]["replay_invocations"] = json!(calls);
    response["usage"]["retries"] = json!(retries);
    checks.push(check(
        CHECKS[9],
        plan_valid
            && singleton_charge(baseline)
            && singleton_charge(candidate)
            && calls == Some(2)
            && retries == Some(0),
        "two_single_charged_attempts_and_zero_retries_required",
    ));
    checks.push(check(
        CHECKS[10],
        baseline.succeeded()
            && candidate.succeeded()
            && baseline.history["status"] == "succeeded"
            && candidate.history["status"] == "succeeded",
        "both_selected_and_current_terminal_attempts_must_succeed",
    ));
    checks.push(check(
        CHECKS[11],
        baseline.receipt_bound() && candidate.receipt_bound(),
        "each_receipt_must_bind_its_exact_archived_query",
    ));
    let base_metrics = metrics(baseline);
    let candidate_metrics = metrics(candidate);
    checks.push(check(
        CHECKS[12],
        base_metrics.is_some() && candidate_metrics.is_some(),
        "complete_finite_reconciled_accounting_and_fill_artifacts_required",
    ));
    checks.push(check(
        CHECKS[13],
        base_metrics
            .as_ref()
            .zip(candidate_metrics.as_ref())
            .is_some_and(|(a, b)| a["worker_sha256"] == b["worker_sha256"]),
        "same_qlib_engine_commit_and_worker_source_hash_required",
    ));
    let comparable = checks.iter().all(|c| c["status"] == "matched");
    response["checks"] = json!(checks);
    if !comparable {
        return response;
    }
    let (base_metrics, candidate_metrics) = (base_metrics.unwrap(), candidate_metrics.unwrap());
    let net = candidate_metrics["net_pnl_minor"].as_i64().unwrap()
        - base_metrics["net_pnl_minor"].as_i64().unwrap();
    let gross = candidate_metrics["gross_pnl_minor"].as_i64().unwrap()
        - base_metrics["gross_pnl_minor"].as_i64().unwrap();
    let capital = baseline.query.as_ref().unwrap()["initial_cash_minor"]
        .as_i64()
        .unwrap();
    response["comparison"] = json!({"arms":{"baseline":{"attempt":baseline.summary,"metrics":base_metrics},"candidate":{"attempt":candidate.summary,"metrics":candidate_metrics}},
        "contribution":{"orientation":"candidate_minus_baseline","scope":"paired_holdout_account_path_with_fixed_overlay_and_common_execution_costs",
            "net_pnl_minor":net,"net_return":net as f64/capital as f64,"gross_pnl_minor":gross,
            "fees_minor":candidate_metrics["fees_minor"].as_i64().unwrap()-base_metrics["fees_minor"].as_i64().unwrap(),
            "max_drawdown":candidate_metrics["max_drawdown"].as_f64().unwrap()-base_metrics["max_drawdown"].as_f64().unwrap(),
            "gross_turnover_of_initial_cash":candidate_metrics["gross_turnover_of_initial_cash"].as_f64().unwrap()-base_metrics["gross_turnover_of_initial_cash"].as_f64().unwrap()},
        "drawdown_observations":"initial_cash_then_period_execution_marks_then_final_liquidation_cash",
        "engine_evidence":"same_ledger_verified_worker_source_sha256","runtime_dependency_hashes_verified":false,"uncertainty":null});
    response["status"] = json!("comparable");
    response["net_improved"] = json!(net > 0);
    response["after_cost_reversal"] = json!(gross > 0 && net < 0);
    response
}

#[cfg(test)]
mod tests {
    use super::*;

    fn completed(db: &mut Connection, key: &str, fixture: &str) -> String {
        let run=research_runs::submit(db,"owner",&json!({"idempotency_key":key,"question":"A fixed paired holdout question","fixture":fixture,"budget_units":1})).unwrap();
        let id = run["run_id"].as_str().unwrap().to_owned();
        research_runs::approve(db, "owner", &id, run["definition_sha256"].as_str().unwrap())
            .unwrap();
        assert!(research_runs::perform_next(db).unwrap());
        assert_eq!(
            research_runs::status(db, "owner", &id).unwrap()["status"],
            "succeeded"
        );
        id
    }
    fn pair() -> (Connection, String, String) {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        let baseline = completed(&mut db, "pair.baseline", BASELINE);
        let candidate = completed(&mut db, "pair.candidate", CANDIDATE);
        (db, baseline, candidate)
    }
    fn request(left: &str, right: &str) -> Vec<u8> {
        serde_json::to_vec(
            &json!({"left":{"run_id":left,"attempt":1},"right":{"run_id":right,"attempt":1}}),
        )
        .unwrap()
    }
    fn selected(db: &Connection, id: &str) -> Attempt {
        load(
            db,
            "owner",
            &AttemptRef {
                run_id: id.to_owned(),
                attempt: 1,
            },
        )
        .unwrap()
    }
    fn legacy_selected(db: &Connection, id: &str) -> Attempt {
        let mut attempt = selected(db, id);
        let manifest = &mut attempt.selected["manifest"];
        manifest.as_object_mut().unwrap().remove("resource_usage");
        let sha = json!(policy::digest(manifest));
        attempt.selected["manifest_sha256"] = sha.clone();
        attempt.summary["manifest_sha256"] = sha;
        attempt
    }
    fn rejected(value: &Value, id: &str) {
        assert_eq!(value["scope"], "synthetic_paired_portfolio_comparison");
        assert_eq!(value["status"], "not_comparable");
        assert!(value["comparison"].is_null());
        assert!(value["net_improved"].is_null());
        assert!(value["after_cost_reversal"].is_null());
        assert!(
            value["checks"]
                .as_array()
                .unwrap()
                .iter()
                .any(|c| c["id"] == id && c["status"] != "matched"),
            "{value:#}"
        );
    }

    #[test]
    fn paired_real_runs_report_cost_reversal_in_fixed_orientation_without_writes() {
        let (db, baseline, candidate) = pair();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let changes = db.total_changes();
        let report = compare(&db, "owner", &request(&baseline, &candidate)).unwrap();
        assert_eq!(report["status"], "comparable", "{report:#}");
        assert!(report["checks"]
            .as_array()
            .unwrap()
            .iter()
            .all(|c| c["status"] == "matched"));
        assert_eq!(report["usage"]["replay_invocations"], 2);
        assert_eq!(report["usage"]["retries"], 0);
        assert_eq!(
            report["resource_usage"]["scope"],
            "selected_archived_portfolio_attempts"
        );
        for (member, id) in [("baseline", &baseline), ("candidate", &candidate)] {
            let attempt = selected(&db, id);
            let archived = &attempt.selected["manifest"]["resource_usage"];
            assert_eq!(
                report["resource_usage"][member],
                json!({
                "run_id":id,"attempt":1,"manifest_sha256":attempt.selected["manifest_sha256"],
                "status":"measured","method":archived["method"],"wall_ns":archived["wall_ns"],
                "total_cpu_us":archived["total_cpu_us"]})
            );
        }
        let effects = &report["comparison"]["contribution"];
        assert_eq!(effects["orientation"], "candidate_minus_baseline");
        assert_eq!(effects["net_pnl_minor"], -10);
        assert_eq!(effects["gross_pnl_minor"], 10);
        assert_eq!(effects["fees_minor"], 20);
        assert!((effects["net_return"].as_f64().unwrap() + 0.005).abs() < 1e-12);
        assert!((effects["max_drawdown"].as_f64().unwrap() - 0.01).abs() < 1e-12);
        assert_eq!(report["net_improved"], false);
        assert_eq!(report["after_cost_reversal"], true);
        let reverse = compare(&db, "owner", &request(&candidate, &baseline)).unwrap();
        assert_eq!(report["comparison"], reverse["comparison"]);
        assert_eq!(report["usage"], reverse["usage"]);
        assert_eq!(report["resource_usage"], reverse["resource_usage"]);

        let legacy = project(
            legacy_selected(&db, &baseline),
            legacy_selected(&db, &candidate),
        );
        assert!(legacy.get("resource_usage").is_none());
        assert_eq!(
            legacy["comparison"]["contribution"],
            report["comparison"]["contribution"]
        );
        let old_candidate = legacy_selected(&db, &candidate);
        let old_manifest_sha = old_candidate.summary["manifest_sha256"].clone();
        let mixed = project(old_candidate, selected(&db, &baseline));
        assert_eq!(
            mixed["resource_usage"]["baseline"],
            report["resource_usage"]["baseline"]
        );
        assert_eq!(
            mixed["resource_usage"]["candidate"],
            json!({
            "run_id":candidate,"attempt":1,"manifest_sha256":old_manifest_sha,
            "status":"unknown","method":null,"wall_ns":null,"total_cpu_us":null})
        );
        assert_eq!(db.total_changes(), changes);
        assert_eq!(
            compare(&db, "other", &request(&baseline, &candidate))
                .unwrap_err()
                .to_string(),
            "not_found"
        );
        // Self-comparison remains visible but cannot masquerade as two study arms.
        rejected(
            &compare(&db, "owner", &request(&baseline, &baseline)).unwrap(),
            "opposite_fixed_arms",
        );
    }

    #[test]
    fn paired_guard_rejects_cross_instance_failures_and_hidden_retries() {
        let (mut db, baseline, candidate) = pair();
        let elsewhere = completed(&mut db, "different.candidate", CANDIDATE);
        let cross_instance = compare(&db, "owner", &request(&baseline, &elsewhere)).unwrap();
        rejected(&cross_instance, "study_instance");
        assert!(cross_instance.get("resource_usage").is_none());
        let mut failed = selected(&db, &candidate);
        failed.selected["status"] = json!("failed");
        failed.selected["result"] = Value::Null;
        failed.selected["manifest"]["status"] = json!("failed");
        failed.selected["manifest"]["result_sha256"] = Value::Null;
        failed.selected["manifest"]["resource_usage"]["total_cpu_us"] = Value::Null;
        let manifest_sha = policy::digest(&failed.selected["manifest"]);
        failed.summary["manifest_sha256"] = json!(manifest_sha);
        failed.summary["attempt_status"] = json!("failed");
        failed.summary["result_sha256"] = Value::Null;
        failed.history["status"] = json!("failed");
        let measured_failure = project(selected(&db, &baseline), failed);
        rejected(&measured_failure, "completed_attempts");
        let failure_usage = &measured_failure["resource_usage"]["candidate"];
        assert_eq!(failure_usage["manifest_sha256"], manifest_sha);
        assert_eq!(failure_usage["status"], "measured");
        assert!(failure_usage["wall_ns"].is_u64());
        assert!(failure_usage["total_cpu_us"].is_null());
        // The projection must inspect all approvals/attempts, even if a future
        // archive contains a selected later success whose own cost is only one.
        let mut retried = selected(&db, &candidate);
        retried.history["attempt_number"] = json!(2);
        let previous = retried.history["attempts"][0].clone();
        retried.history["attempts"]
            .as_array_mut()
            .unwrap()
            .push(previous);
        retried.selected["attempt"] = json!(2);
        retried.history["budget"]["spent_units"] = json!(2);
        let blocked = project(selected(&db, &baseline), retried);
        rejected(&blocked, "study_budget");
        assert_eq!(blocked["usage"]["replay_invocations"], 3);
        assert_eq!(blocked["usage"]["retries"], 1);
        let mut wrong_cap = selected(&db, &candidate);
        wrong_cap.definition["budget_units"] = json!(2);
        rejected(
            &project(selected(&db, &baseline), wrong_cap),
            "study_budget",
        );
    }

    #[test]
    fn paired_guard_checks_originals_common_question_code_and_accounting() {
        let (db, baseline, candidate) = pair();
        let mut missing = selected(&db, &candidate);
        missing.inputs_known = false;
        rejected(
            &project(selected(&db, &baseline), missing),
            "registered_originals",
        );
        let mut renamed = selected(&db, &candidate);
        renamed.definition["question"] = json!("A different study question");
        rejected(
            &project(selected(&db, &baseline), renamed),
            "study_question",
        );
        let mut accounting = selected(&db, &candidate);
        accounting.selected["result"]["result"]["net_pnl_minor"] = json!(999);
        rejected(
            &project(selected(&db, &baseline), accounting),
            "ledger_accounting",
        );
        let mut artifact = selected(&db, &candidate);
        artifact.selected["result"]["result"]["input_sha256"] = json!("0".repeat(64));
        rejected(
            &project(selected(&db, &baseline), artifact),
            "ledger_accounting",
        );
        let mut worker = selected(&db, &candidate);
        worker.selected["result"]["result"]["worker_sha256"] = json!("0".repeat(64));
        rejected(
            &project(selected(&db, &baseline), worker),
            "worker_identity",
        );
        let mut changed = selected(&db, &candidate);
        changed.definition["code"]["manifest"]["package_version"] = json!("0.2.0");
        changed.definition["code"]["sha256"] =
            json!(policy::digest(&changed.definition["code"]["manifest"]));
        assert!(
            code_identity(&changed).is_some(),
            "A valid new package version need not be rejected outright"
        );
        rejected(&project(selected(&db, &baseline), changed), "frozen_code");
    }
}
