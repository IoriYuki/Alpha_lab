//! Read-only comparison of two immutable, owner-scoped historical attempts.
//! Comparability covers named synthetic software outputs, never investment performance.
pub(crate) mod optimizer;
mod paired;

use crate::{policy, research_factor_identity, research_fixtures, research_runs};
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use serde::{Deserialize, Deserializer};
use serde_json::{json, Value};

const VERSION: &str = "fixed-recipe-comparison-v1";
const MAX_BODY: usize = 2048;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AttemptRef {
    run_id: String,
    attempt: u64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    #[serde(deserialize_with = "object_reference")]
    left: AttemptRef,
    #[serde(deserialize_with = "object_reference")]
    right: AttemptRef,
}
fn object_reference<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> std::result::Result<AttemptRef, D::Error> {
    let raw = Box::<serde_json::value::RawValue>::deserialize(deserializer)?;
    crate::research_service::request_object(raw.get().as_bytes()).map_err(serde::de::Error::custom)
}

struct Attempt {
    summary: Value,
    definition: Value,
    selected: Value,
    query: Option<Value>,
    inputs_known: bool,
    history: Value,
}
impl Attempt {
    fn result(&self) -> &Value {
        &self.selected["result"]
    }
    fn fixture(&self) -> Option<&str> {
        self.definition["fixture"].as_str()
    }
    fn portfolio(&self) -> bool {
        self.fixture().is_some_and(research_fixtures::is_portfolio)
    }
    fn succeeded(&self) -> bool {
        self.selected["status"] == "succeeded" && self.result()["status"] == "computed"
    }
    fn receipt_bound(&self) -> bool {
        let Some(query) = &self.query else {
            return false;
        };
        let result = self.result();
        let scope = if self.portfolio() {
            "synthetic_portfolio_replay"
        } else {
            "synthetic_pit_ic"
        };
        let policy = if self.portfolio() {
            "synthetic-fixed-lots-top-k-v1"
        } else {
            "pit-ic-total-return-index-v1"
        };
        self.inputs_known
            && result["schema_version"] == 1
            && result["scope"] == scope
            && result["policy_version"] == policy
            && result["bindings"] == *query
            && result["query_sha256"] == self.definition["inputs"]["documents"][0]["sha256"]
            && result["synthetic_only"] == true
            && result["research_validated"] == false
            && result["deployment_permitted"] == false
    }
}

fn valid_ref(reference: &AttemptRef) -> bool {
    crate::workspace::valid_id(&reference.run_id) && (1..=30).contains(&reference.attempt)
}
fn hex(value: &Value) -> Option<String> {
    value
        .as_str()
        .filter(|s| {
            s.len() == 64
                && s.bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        })
        .map(str::to_owned)
}
fn wrapped_hash(value: &Value) -> Option<String> {
    let hash = hex(&value["sha256"])?;
    (value["manifest"].is_object() && policy::digest(&value["manifest"]) == hash).then_some(hash)
}
fn text(value: &Value) -> Option<String> {
    value.as_str().map(str::to_owned)
}

fn load(db: &Connection, owner: &str, reference: &AttemptRef) -> Result<Attempt> {
    // Reuse all existing owner, definition, approval, attempt, event-chain and result
    // digest checks. The caller holds a single read transaction for both sides.
    let run = research_runs::read_receipt(db, owner, &reference.run_id)?;
    let fixture = run["definition"]["fixture"]
        .as_str()
        .context("integrity_failed")?;
    ensure!(
        research_fixtures::FIXTURES.contains(&fixture)
            || crate::asof::portfolio::optimizer::case_id(fixture).is_some(),
        "unsupported_recipe"
    );
    let selected = run["attempts"]
        .as_array()
        .context("integrity_failed")?
        .iter()
        .find(|attempt| attempt["attempt"] == reference.attempt)
        .cloned()
        .context("not_found")?;
    ensure!(
        matches!(
            selected["status"].as_str(),
            Some("succeeded" | "blocked" | "failed" | "interrupted" | "cancelled")
        ),
        "integrity_failed"
    );
    let definition = run["definition"].clone();
    let inputs_known = research_fixtures::check_audit_inputs(&definition).is_ok();
    let query = if inputs_known {
        definition["inputs"]["documents"][0]["content"]
            .as_str()
            .and_then(|raw| serde_json::from_str(raw).ok())
    } else {
        None
    };
    Ok(Attempt {
        summary: json!({"run_id":reference.run_id,"attempt":reference.attempt,"fixture":definition["fixture"],
            "attempt_status":selected["status"],"definition_sha256":run["definition_sha256"],
            "manifest_sha256":selected["manifest_sha256"],"result_sha256":selected["manifest"]["result_sha256"]}),
        definition,
        selected,
        query,
        inputs_known,
        history: run,
    })
}

fn dimension(id: &str, left: Option<String>, right: Option<String>, same_reason: &str) -> Value {
    let (relation, reason) = match (&left, &right) {
        (Some(left), Some(right)) if left == right => ("same", same_reason.to_owned()),
        (Some(_), Some(_)) => ("different", format!("{id}_mismatch")),
        _ => ("unknown", format!("{id}_unavailable")),
    };
    json!({"id":id,"relation":relation,"left":left,"right":right,"reason":reason})
}
fn not_applicable(id: &str, reason: &str) -> Value {
    json!({"id":id,"relation":"not_applicable","left":null,"right":null,"reason":reason})
}
fn selection_summary(attempt: &Attempt, fields: &[&str]) -> Option<String> {
    let query = attempt.query.as_ref()?;
    let mut result = serde_json::Map::new();
    for field in fields {
        let value = query.get(*field)?;
        if value.is_null() {
            return None;
        };
        result.insert((*field).into(), value.clone());
    }
    Some(policy::canonical(&Value::Object(result)))
}
fn time_window(attempt: &Attempt) -> Option<String> {
    if attempt.portfolio() {
        selection_summary(
            attempt,
            &[
                "periods",
                "liquidation_utc_s",
                "rule_from_utc_s",
                "rule_until_utc_s",
            ],
        )
    } else {
        selection_summary(
            attempt,
            &[
                "score_period_end_utc_s",
                "decision_utc_s",
                "label_end_utc_s",
                "evaluation_utc_s",
            ],
        )
    }
}
fn costs(attempt: &Attempt) -> Option<String> {
    if !attempt.portfolio() {
        return attempt
            .inputs_known
            .then(|| "not_applicable_to_ic".to_owned());
    }
    selection_summary(
        attempt,
        &[
            "initial_cash_minor",
            "lot_size",
            "lots",
            "top_k",
            "buy_fee_bps",
            "sell_fee_bps",
            "minimum_fee_minor",
        ],
    )
}
fn execution_policy(attempt: &Attempt) -> Option<String> {
    wrapped_hash(&attempt.definition["policy"])?;
    let mut policy = attempt.definition["policy"]["manifest"].clone();
    if policy["version"] != "synthetic-research-recipes-v1"
        || policy["preflight_version"] != "research-preflight-v1"
        || policy["fixture"] != attempt.definition["fixture"]
        || policy["budget_units"] != attempt.definition["budget_units"]
        || policy["recipe_sha256"] != attempt.definition["recipe"]["sha256"]
        || policy["code_sha256"] != attempt.definition["code"]["sha256"]
        || policy["environment_sha256"] != attempt.definition["environment"]["sha256"]
        || policy["question_sha256"]
            != policy::hash(attempt.definition["question"].as_str()?.as_bytes())
    {
        return None;
    }
    let object = policy.as_object_mut()?;
    if object.len() != 12 {
        return None;
    }
    // Questions label a fixed recipe; invocation caps are compared separately below.
    object.remove("question_sha256");
    object.remove("budget_units");
    Some(policy::digest(&policy))
}
fn environment(attempt: &Attempt) -> Option<String> {
    let mut environment = attempt.definition["environment"].clone();
    let declared = environment.as_object_mut()?.remove("sha256")?;
    if declared != policy::digest(&environment) {
        return None;
    }
    let actual = if attempt.portfolio() {
        Value::Null
    } else {
        let runtime = &attempt.result()["calculation"]["runtime"];
        if runtime != &environment["declared_versions"] {
            return None;
        }
        runtime.clone()
    };
    Some(policy::canonical(
        &json!({"declared_sha256":declared,"reported_versions":actual}),
    ))
}
fn budget(attempt: &Attempt) -> Option<String> {
    let limit = attempt.definition["budget_units"].as_u64()?;
    let spent = attempt.selected["spent_units"].as_u64()?;
    let ordinal = attempt.selected["attempt"].as_u64()?;
    Some(policy::canonical(
        &json!({"limit_units":limit,"attempt_units":spent,"attempt_ordinal":ordinal}),
    ))
}

fn generating_expression(attempt: &Attempt) -> Option<String> {
    if !attempt.inputs_known {
        return None;
    }
    research_factor_identity::fixed_expression_weights(attempt.fixture()?)?;
    let identity = research_factor_identity::identity(&attempt.definition).ok()?;
    (identity["formula_status"] == "known_fixed_expression").then(|| {
        policy::canonical(&json!({
            "version":identity["canonicalization_version"],"ast":identity["factor_ast"],
            "parameters":identity["parameters"],"factor_sha256":identity["factor_sha256"]
        }))
    })
}

struct Metric {
    name: &'static str,
    unit: &'static str,
    portfolio: bool,
    integer: bool,
}
const METRICS: &[Metric] = &[
    Metric {
        name: "member_count",
        unit: "observations",
        portfolio: false,
        integer: true,
    },
    Metric {
        name: "observation_count",
        unit: "observations",
        portfolio: false,
        integer: true,
    },
    Metric {
        name: "sample_size",
        unit: "observations",
        portfolio: false,
        integer: true,
    },
    Metric {
        name: "pearson_ic",
        unit: "unitless_correlation",
        portfolio: false,
        integer: false,
    },
    Metric {
        name: "rank_ic",
        unit: "unitless_correlation",
        portfolio: false,
        integer: false,
    },
    Metric {
        name: "ending_cash_minor",
        unit: "synthetic_minor_units",
        portfolio: true,
        integer: true,
    },
    Metric {
        name: "total_fees_minor",
        unit: "synthetic_minor_units",
        portfolio: true,
        integer: true,
    },
    Metric {
        name: "gross_pnl_minor",
        unit: "synthetic_minor_units",
        portfolio: true,
        integer: true,
    },
    Metric {
        name: "net_pnl_minor",
        unit: "synthetic_minor_units",
        portfolio: true,
        integer: true,
    },
    Metric {
        name: "gross_return",
        unit: "unannualized_fraction",
        portfolio: true,
        integer: false,
    },
    Metric {
        name: "net_return",
        unit: "unannualized_fraction",
        portfolio: true,
        integer: false,
    },
    Metric {
        name: "max_drawdown",
        unit: "unannualized_fraction",
        portfolio: true,
        integer: false,
    },
];
fn metric_value(attempt: &Attempt, metric: &Metric) -> Option<Value> {
    if !attempt.succeeded() || !attempt.receipt_bound() || attempt.portfolio() != metric.portfolio {
        return None;
    }
    let result = attempt.result();
    let value = if metric.portfolio {
        &result["result"][metric.name]
    } else {
        let periods = result["calculation"]["periods"].as_array()?;
        let query = attempt.query.as_ref()?;
        if periods.len() != 1
            || periods[0]["decision_utc_s"] != query["decision_utc_s"]
            || periods[0]["label_end_utc_s"] != query["label_end_utc_s"]
        {
            return None;
        }
        match metric.name {
            "member_count" => &result["member_count"],
            "observation_count" => &result["calculation"]["observation_count"],
            _ => &periods[0][metric.name],
        }
    };
    let number = value.as_f64().filter(|n| n.is_finite())?;
    if metric.integer
        && (!value.is_i64() && !value.is_u64() || number.abs() > 9_007_199_254_740_991.0)
    {
        return None;
    }
    if [
        "member_count",
        "observation_count",
        "sample_size",
        "ending_cash_minor",
        "total_fees_minor",
    ]
    .contains(&metric.name)
        && number < 0.0
    {
        return None;
    }
    if ["pearson_ic", "rank_ic"].contains(&metric.name) && !(-1.0..=1.0).contains(&number) {
        return None;
    }
    if metric.name == "max_drawdown" && !(0.0..=1.0).contains(&number) {
        return None;
    }
    Some(value.clone())
}

fn project(left: Attempt, right: Attempt) -> Value {
    let mut dimensions = vec![dimension(
        "recipe",
        left.inputs_known
            .then(|| left.fixture().unwrap().to_owned()),
        right
            .inputs_known
            .then(|| right.fixture().unwrap().to_owned()),
        "same_fixed_recipe",
    )];
    if [left.fixture(), right.fixture()]
        .into_iter()
        .flatten()
        .any(|fixture| research_factor_identity::fixed_expression_weights(fixture).is_some())
    {
        dimensions.push(dimension(
            "generating_expression",
            generating_expression(&left),
            generating_expression(&right),
            "same_archived_generating_expression_and_parameters",
        ));
    }
    let mut outcome = dimension(
        "attempt_outcome",
        text(&left.selected["status"]),
        text(&right.selected["status"]),
        "both_attempts_succeeded",
    );
    if !left.succeeded() || !right.succeeded() {
        outcome["relation"] = json!("unknown");
        outcome["reason"] = json!("completed_metrics_unavailable");
    }
    dimensions.push(outcome);
    dimensions.extend([
        dimension(
            "input_documents",
            left.inputs_known.then(|| {
                left.definition["inputs"]["sha256"]
                    .as_str()
                    .unwrap()
                    .to_owned()
            }),
            right.inputs_known.then(|| {
                right.definition["inputs"]["sha256"]
                    .as_str()
                    .unwrap()
                    .to_owned()
            }),
            "identical_original_document_bytes",
        ),
        dimension(
            "universe",
            left.query.as_ref().and_then(|q| text(&q["universe_id"])),
            right.query.as_ref().and_then(|q| text(&q["universe_id"])),
            "same_synthetic_universe",
        ),
        dimension(
            "time_window",
            time_window(&left),
            time_window(&right),
            "same_synthetic_clock_and_valuation_window",
        ),
    ]);
    let mut cost_dimension =
        if !left.portfolio() && !right.portfolio() && left.inputs_known && right.inputs_known {
            not_applicable("costs", "not_applicable_to_ic_statistic")
        } else {
            dimension(
                "costs",
                costs(&left),
                costs(&right),
                "same_declared_synthetic_cash_lot_and_fee_rules",
            )
        };
    if cost_dimension["relation"] == "different" {
        cost_dimension["reason"] = json!("cost_basis_mismatch");
    }
    dimensions.push(cost_dimension);
    dimensions.extend([
        dimension(
            "code",
            wrapped_hash(&left.definition["code"]),
            wrapped_hash(&right.definition["code"]),
            "same_frozen_executable_and_source_declaration",
        ),
        dimension(
            "execution_policy",
            execution_policy(&left),
            execution_policy(&right),
            "same_execution_policy_excluding_question_and_separately_compared_budget",
        ),
        dimension(
            "environment",
            environment(&left),
            environment(&right),
            if left.portfolio() && right.portfolio() {
                "same_declared_environment_worker_versions_unreported"
            } else {
                "same_declared_and_reported_versions"
            },
        ),
        dimension(
            "budget",
            budget(&left),
            budget(&right),
            "same_frozen_cap_attempt_charge_and_attempt_ordinal",
        ),
        dimension(
            "receipt_binding",
            left.receipt_bound()
                .then(|| "bound_to_original_query".into()),
            right
                .receipt_bound()
                .then(|| "bound_to_original_query".into()),
            "both_receipts_bound_to_original_queries",
        ),
        not_applicable(
            "benchmark",
            "no_benchmark_provided_no_relative_performance_comparison",
        ),
        not_applicable(
            "annualization",
            "no_annualization_provided_only_nonannualized_software_metrics",
        ),
        not_applicable(
            "out_of_sample",
            "no_out_of_sample_evidence_provided_or_compared",
        ),
    ]);
    let mut metrics = Vec::new();
    let mut missing = Vec::new();
    for metric in METRICS
        .iter()
        .filter(|m| m.portfolio == left.portfolio() || m.portfolio == right.portfolio())
    {
        let a = metric_value(&left, metric);
        let b = metric_value(&right, metric);
        let reason = match (a.is_some(), b.is_some()) {
            (true, true) => None,
            (false, true) => Some("left_metric_unavailable"),
            (true, false) => Some("right_metric_unavailable"),
            (false, false) => Some("both_metrics_unavailable"),
        };
        if reason.is_some() {
            missing.push(metric.name)
        }
        metrics.push(json!({"name":metric.name,"unit":metric.unit,"left":a,"right":b,"comparable":false,"reason":reason}));
    }
    dimensions.push(if missing.is_empty() && !metrics.is_empty() {
        dimension("metric_availability",Some("all_selected_metrics_present".into()),Some("all_selected_metrics_present".into()),"all_selected_metrics_present")
    } else {json!({"id":"metric_availability","relation":"unknown","left":null,"right":null,"reason":"selected_metrics_unavailable"})});
    let differences: Vec<_> = dimensions
        .iter()
        .filter(|d| matches!(d["relation"].as_str(), Some("different" | "unknown")))
        .cloned()
        .collect();
    let comparable = differences.is_empty();
    for metric in &mut metrics {
        metric["comparable"] = json!(comparable);
        if metric["reason"].is_null() && !comparable {
            metric["reason"] = json!("comparison_basis_mismatch")
        }
    }
    json!({"schema_version":1,"scope":"synthetic_attempt_comparison","comparison_version":VERSION,
        "status":if comparable{"comparable"}else{"not_comparable"},"basis":"same_scope_synthetic_software_metrics_only",
        "left":left.summary,"right":right.summary,"dimensions":dimensions,"differences":differences,"metrics":metrics,
        "ranking":null,"benchmark_comparison":null,"annualized_metrics":null,"out_of_sample_metrics":null,
        "limitations":[
            "This is a read-only comparison of stored synthetic software outputs, not a new calculation or independent verification.",
            "Identical inputs and declared execution conditions are required. Different questions are provenance labels and do not change a fixed recipe.",
            "Budget comparison uses the frozen run cap, this attempt's charge and ordinal, not mutable current owner usage.",
            "No benchmark, annualization, out-of-sample, real holding-period, data-license, capacity or market-performance evidence is supplied.",
            "Portfolio drawdown covers only the recipe's specified valuation observations. The portfolio worker's actual dependency versions are unreported.",
            "The two references may identify the same attempt; this does not establish two independent experiments. No ranking, winner, deployment or investment conclusion is produced."
        ],"synthetic_only":true,"research_validated":false,"deployment_permitted":false})
}

pub(crate) fn compare(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(body.len() <= MAX_BODY, "invalid_input");
    let request: Request = crate::research_service::request_object(body)?;
    ensure!(
        valid_ref(&request.left) && valid_ref(&request.right),
        "invalid_input"
    );
    ensure!(crate::workspace::owner_valid(owner), "not_found");
    let transaction = db.unchecked_transaction()?;
    let left = load(&transaction, owner, &request.left)?;
    let right = load(&transaction, owner, &request.right)?;
    let result = if optimizer::is_case(&left) || optimizer::is_case(&right) {
        ensure!(
            optimizer::is_case(&left) && optimizer::is_case(&right),
            "unsupported_recipe"
        );
        ensure!(request.left.run_id != request.right.run_id, "invalid_input");
        optimizer::compare(&left, &right)?
    } else if paired::is_arm(left.fixture()) || paired::is_arm(right.fixture()) {
        paired::project(left, right)
    } else {
        project(left, right)
    };
    transaction.commit()?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grid_comparison_reports_archived_formula_weights_and_preserves_comparability_checks() {
        let mut db = database();
        let original = completed(
            &mut db,
            "standalone",
            "Reference",
            "weighted_difference_v1",
            1,
        );
        let [w11, w22, w12] =
            crate::research_weighted_difference::GRID_MEMBERS.map(|(fixture, key)| {
                completed(
                    &mut db,
                    &format!("comparison-grid.{key}"),
                    "Synthetic grid comparison",
                    fixture,
                    1,
                )
            });
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let before = db.total_changes();
        for (right, relation, left_weight, right_weight) in [
            (&original, "same", 1, 1),
            (&w22, "different", 2, 2),
            (&w12, "different", 1, 2),
        ] {
            let receipt = compare(&db, "owner", &body(&w11, 1, right, 1)).unwrap();
            assert_eq!(receipt["status"], "not_comparable");
            assert_eq!(receipt["left"]["attempt_status"], "succeeded");
            assert_eq!(receipt["right"]["attempt_status"], "succeeded");
            assert!(receipt["ranking"].is_null());
            assert_eq!(receipt["research_validated"], false);
            let expression = receipt["dimensions"]
                .as_array()
                .unwrap()
                .iter()
                .find(|dimension| dimension["id"] == "generating_expression")
                .unwrap();
            assert_eq!(expression["relation"], relation);
            let left: Value = serde_json::from_str(expression["left"].as_str().unwrap()).unwrap();
            let right: Value = serde_json::from_str(expression["right"].as_str().unwrap()).unwrap();
            assert_eq!(
                left["parameters"],
                json!({"left_weight":1,"right_weight":1})
            );
            assert_eq!(
                right["parameters"],
                json!({"left_weight":left_weight,"right_weight":right_weight})
            );
        }
        assert_eq!(db.total_changes(), before);
    }

    #[test]
    fn weighted_comparison_binds_known_expression_and_does_not_invent_legacy_formula() {
        let mut db = database();
        let first = completed(
            &mut db,
            "weighted-a",
            "First purpose",
            "weighted_difference_v1",
            1,
        );
        let second = completed(
            &mut db,
            "weighted-b",
            "Other purpose",
            "weighted_difference_v1",
            1,
        );
        let old = completed(&mut db, "stored-input", "Stored input", "pit_ic_v1", 1);
        let request = |a: &str, b: &str| {
            policy::canonical(
                &json!({"left":{"run_id":a,"attempt":1},"right":{"run_id":b,"attempt":1}}),
            )
        };
        let same = compare(&db, "owner", request(&first, &second).as_bytes()).unwrap();
        assert_eq!(same["status"], "comparable", "{same:#}");
        let formula = same["dimensions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|d| d["id"] == "generating_expression")
            .unwrap();
        assert_eq!(formula["relation"], "same");
        let archived: Value = serde_json::from_str(formula["left"].as_str().unwrap()).unwrap();
        assert_eq!(
            archived["parameters"],
            json!({"left_weight":1,"right_weight":1})
        );
        let different = compare(&db, "owner", request(&first, &old).as_bytes()).unwrap();
        assert_eq!(different["status"], "not_comparable");
        let formula = different["dimensions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|d| d["id"] == "generating_expression")
            .unwrap();
        assert_eq!(formula["relation"], "unknown");
        assert_eq!(formula["reason"], "generating_expression_unavailable");
        assert!(formula["right"].is_null());
    }
    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("PRAGMA foreign_keys=ON;").unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        db
    }
    fn completed(
        db: &mut Connection,
        key: &str,
        question: &str,
        fixture: &str,
        budget: u64,
    ) -> String {
        let run=research_runs::submit(db,"owner",&json!({"idempotency_key":key,"question":question,"fixture":fixture,"budget_units":budget})).unwrap();
        let id = run["run_id"].as_str().unwrap().to_owned();
        research_runs::approve(db, "owner", &id, run["definition_sha256"].as_str().unwrap())
            .unwrap();
        assert!(research_runs::perform_next(db).unwrap());
        id
    }
    fn body(left: &str, a: u64, right: &str, b: u64) -> Vec<u8> {
        serde_json::to_vec(
            &json!({"left":{"run_id":left,"attempt":a},"right":{"run_id":right,"attempt":b}}),
        )
        .unwrap()
    }
    #[test]
    fn equal_scope_different_questions_are_comparable_without_writes_or_ranking() {
        let mut db = database();
        let left = completed(&mut db, "a", "First purpose", "pit_ic_v1", 1);
        let right = completed(&mut db, "b", "Different purpose", "pit_ic_v1", 1);
        let before = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let value = compare(&db, "owner", &body(&left, 1, &right, 1)).unwrap();
        assert_eq!(value["status"], "comparable");
        assert_eq!(value["differences"], json!([]));
        assert_eq!(db.total_changes(), before);
        assert_eq!(value["ranking"], Value::Null);
        assert_eq!(value["out_of_sample_metrics"], Value::Null);
        assert!(value["metrics"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["comparable"] == true));
        assert_eq!(
            compare(&db, "owner", &body(&left, 1, &left, 1)).unwrap()["status"],
            "comparable"
        );
    }
    #[test]
    fn differing_caps_scope_and_blocked_evidence_do_not_rank() {
        let mut db = database();
        let left = completed(&mut db, "a", "q", "pit_ic_v1", 1);
        let right = completed(&mut db, "b", "q", "pit_ic_v1", 2);
        let value = compare(&db, "owner", &body(&left, 1, &right, 1)).unwrap();
        assert_eq!(value["status"], "not_comparable");
        assert!(value["differences"]
            .as_array()
            .unwrap()
            .iter()
            .any(|d| d["id"] == "budget"));
        let late = completed(&mut db, "late", "q", "pit_ic_late_v1", 1);
        let value = compare(&db, "owner", &body(&left, 1, &late, 1)).unwrap();
        assert_eq!(value["right"]["attempt_status"], "blocked");
        assert!(value["metrics"]
            .as_array()
            .unwrap()
            .iter()
            .all(|m| m["comparable"] == false && m["right"].is_null()));
        let portfolio = completed(&mut db, "portfolio", "q", "portfolio_v1", 1);
        let cross_scope = compare(&db, "owner", &body(&left, 1, &portfolio, 1)).unwrap();
        assert_eq!(cross_scope["status"], "not_comparable");
        let costs = cross_scope["differences"]
            .as_array()
            .unwrap()
            .iter()
            .find(|dimension| dimension["id"] == "costs")
            .unwrap();
        assert_eq!(costs["relation"], "different");
        assert_eq!(costs["reason"], "cost_basis_mismatch");
        assert_eq!(costs["left"], "not_applicable_to_ic");
        assert_eq!(
            compare(&db, "owner", &body(&portfolio, 1, &portfolio, 1)).unwrap()["status"],
            "comparable"
        );
    }
    #[test]
    fn strict_request_and_owner_visibility_fail_closed() {
        let mut db = database();
        let id = completed(&mut db, "a", "q", "pit_ic_v1", 1);
        for raw in [b"{}".to_vec(),vec![b' ';2049],body(&id,0,&id,1),body(&id,31,&id,1),
            format!(r#"[{{"run_id":"{id}","attempt":1}},{{"run_id":"{id}","attempt":1}}]"#).into_bytes(),
            format!(r#"{{"left":["{id}",1],"right":{{"run_id":"{id}","attempt":1}}}}"#).into_bytes(),
            format!(r#"{{"left":{{"run_id":"{id}","attempt":1,"attempt":2}},"right":{{"run_id":"{id}","attempt":1}}}}"#).into_bytes()] {
            assert_eq!(compare(&db,"owner",&raw).unwrap_err().to_string(),"invalid_input");
        }
        assert_eq!(
            compare(&db, "other", &body(&id, 1, &id, 1))
                .unwrap_err()
                .to_string(),
            "not_found"
        );
        assert_eq!(
            compare(&db, "owner", &body(&id, 2, &id, 1))
                .unwrap_err()
                .to_string(),
            "not_found"
        );
    }
    #[test]
    fn tampered_historical_result_is_rejected_by_existing_integrity_checks() {
        let mut db = database();
        let id = completed(&mut db, "a", "q", "pit_ic_v1", 1);
        db.execute_batch("DROP TRIGGER attempts_no_update;")
            .unwrap();
        db.execute("UPDATE run_attempts SET result='{}' WHERE run_id=?", [&id])
            .unwrap();
        assert_eq!(
            compare(&db, "owner", &body(&id, 1, &id, 1))
                .unwrap_err()
                .to_string(),
            "integrity_failed"
        );
    }

    #[test]
    fn earlier_interrupted_attempt_is_not_replaced_by_latest_success() {
        let mut db = database();
        let run = research_runs::submit(
            &mut db,
            "owner",
            &json!({
                "idempotency_key":"retry", "question":"q", "fixture":"pit_ic_v1", "budget_units":2
            }),
        )
        .unwrap();
        let id = run["run_id"].as_str().unwrap();
        let digest = run["definition_sha256"].as_str().unwrap();
        research_runs::approve(&mut db, "owner", id, digest).unwrap();
        // Construct only this test's in-memory active lease, then use the real
        // recovery path to seal immutable attempt 1 before explicitly retrying.
        let started = policy::now() as u64;
        db.execute("UPDATE runs SET status='running',lease='synthetic-test-lease',started=?,deadline=? WHERE id=?",
            rusqlite::params![started, started + 60, id]).unwrap();
        research_runs::recover(&mut db).unwrap();
        research_runs::retry(&mut db, "owner", id, digest, 1).unwrap();
        assert!(research_runs::perform_next(&mut db).unwrap());
        let before = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON;").unwrap();
        let comparison = compare(&db, "owner", &body(id, 1, id, 2)).unwrap();
        assert_eq!(comparison["status"], "not_comparable");
        assert_eq!(comparison["left"]["attempt_status"], "interrupted");
        assert_eq!(comparison["right"]["attempt_status"], "succeeded");
        assert_eq!(comparison["left"]["result_sha256"], Value::Null);
        assert!(comparison["metrics"]
            .as_array()
            .unwrap()
            .iter()
            .all(|metric| metric["left"].is_null()
                && metric["right"].is_number()
                && metric["comparable"] == false));
        assert_eq!(db.total_changes(), before);
    }
}
