//! One bounded synthetic rebalance. Only predeclared interventions can vary.
pub mod depth;
mod sizing;
use super::{
    archived_targets, column, execution, ledger_proof, settlement::Calendar, Named, Portfolio,
    Query, Roster, Side, Snapshot,
};
use crate::{fixed_python, order_audit, policy, research_component, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};

pub(crate) const PROTOCOL: &str =
    include_str!("../../../examples/research/portfolio-optimizer/protocol.synthetic.json");
const PIN: &str = "82e7007c8eb570693342d237617f90132dc7d09eb92ed55fdf01346da57df287";
const BASE: &str =
    include_str!("../../../third_party/qlib/qlib/contrib/strategy/optimizer/base.py");
const SOURCE: &str =
    include_str!("../../../third_party/qlib/qlib/contrib/strategy/optimizer/optimizer.py");
const BASE_SHA: &str = "c299274d1343c3551306a71e1269ae2ee9c958f44d91c318262fe8dc35baa26c";
const SOURCE_SHA: &str = "283cb365211731a7a92487b80a0938c5229926dac6034033838fb0759c81edb5";
const BPS: u128 = 10_000;

pub(crate) fn case_id(fixture: &str) -> Option<&str> {
    let id = fixture.strip_prefix("optimizer_")?.strip_suffix("_v1")?;
    matches!(
        id,
        "gmv"
            | "mvo"
            | "tight_turnover"
            | "tight_concentration"
            | "fee_shortfall"
            | "zero_capacity"
            | "late_quote"
            | "infeasible"
    )
    .then_some(id)
}

fn scenario<'a>(plan: &'a Value, id: &str) -> Result<&'a Value> {
    plan["cases"]
        .as_array()
        .context("missing cases")?
        .iter()
        .find(|c| c["id"] == id)
        .context("unregistered optimization case")
}

/// Freeze exactly one named intervention without running either worker.
pub(crate) fn transformation(id: &str) -> Result<Value> {
    let checked = evaluate(None)?;
    let plan = &checked["plan"];
    Ok(
        json!({"kind":"preregistered_portfolio_optimizer","version":1,
        "protocol_sha256": PIN, "policy_version":plan["policy_version"],
        "scenario":scenario(plan, id)?, "worker_sha256":checked["worker_sha256"],
        "cpu_seconds":fixed_python::COMPONENT_CPU_SECONDS,
        "wall_seconds":fixed_python::COMPONENT_WALL_SECONDS}),
    )
}

/// Details for the owner's three preset choices. Read actual size and
/// price constraints from the pinned inputs without starting a worker.
pub(crate) fn choice(fixture: &str) -> Result<Value> {
    let id = case_id(fixture).context("unsupported_recipe")?;
    let (title, purpose) = match id {
        "gmv" => (
            "最小方差",
            "只考虑合成风险，观察以降低波动为目标的权重取整后还剩多少现金。",
        ),
        "mvo" => (
            "均值方差",
            "同时考虑评分和风险，检查连续权重变化是否真的需要买卖。评分没有收益预测含义。",
        ),
        "tight_turnover" => (
            "换手压力测试",
            "沿用最小方差方案并收紧换手上限，检查整手买卖是否突破预算。",
        ),
        _ => anyhow::bail!("unsupported_recipe"),
    };
    let checked = evaluate(None)?;
    let plan = &checked["plan"];
    let case = scenario(plan, id)?;
    let original = order_audit::sources(plan)?;
    let Named(query): Named<Query> = serde_json::from_slice(&original["query"])?;
    Ok(
        json!({"title":title, "purpose":purpose, "case":id, "method":case["method"],
        "instruments":plan["instruments"], "initial_cash_minor":query.initial_cash_minor,
        "lot_size":query.lot_size, "minimum_fee_minor":query.minimum_fee_minor,
        "decision_utc_s":query.periods[1].decision_utc_s, "execution_utc_s":query.periods[1].execution_utc_s,
        "turnover_limit_bps":case["turnover_limit_bps"], "name_limit_bps":case["name_limit_bps"],
        "protocol_sha256":PIN, "budget_units":1, "requires_owner_approval":true,
        "synthetic_only":true, "order_submission_permitted":false}),
    )
}

fn worker() -> Result<String> {
    ensure!(
        policy::hash(BASE.as_bytes()) == BASE_SHA && policy::hash(SOURCE.as_bytes()) == SOURCE_SHA,
        "Qlib optimizer source drift"
    );
    // Resolve only the relative base-class import. Keep the actual upstream
    // class bodies, including the SciPy objective and constraints, unchanged.
    let module = SOURCE.replacen("from .base import BaseOptimizer", BASE, 1);
    Ok(format!(
        "\"\"\"{}\"\"\"\n{module}\n{}",
        include_str!("../../../third_party/qlib/LICENSE"),
        include_str!("../../../workers/qlib_optimizer/adapter.py")
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Solution {
    weights: Option<[f64; 3]>,
    runtime: Value,
}

fn checked_solution(raw: Value) -> Result<Solution> {
    let solution: Solution = serde_json::from_value(raw)?;
    ensure!(
        solution.runtime == research_component::runtime(),
        "optimizer runtime mismatch"
    );
    Ok(solution)
}

// Preserve the opening market. Form a separate, frozen synthetic snapshot,
// never copying later marks or offers into the sizing inputs.
fn market(
    original: &[u8],
    plan: &Value,
    case: &Value,
    start: u64,
    tick: u64,
) -> Result<(Snapshot, String)> {
    let mut snapshot: Value = serde_json::from_slice(original)?;
    let source = "SYNTHETIC_OPTIMIZER_QUOTES";
    snapshot["source_id"] = json!(source);
    let rows = snapshot["records"]
        .as_array_mut()
        .context("missing quotes")?;
    rows.retain(|row| row["key"]["period_end_utc_s"] == start);
    let mut append = |index: usize, field: &str, time: u64, value: &Value, delay: u64| {
        rows.push(json!({"key":{"instrument":plan["instruments"][index],"field":field,"period_end_utc_s":time},
            "revision":1,"published_at_utc_s":time,"received_at_utc_s":time+delay,"state":"value","value":value}));
    };
    append(2, "mark_minor", start, &plan["reference_marks_minor"][2], 0);
    append(0, "bid_minor", tick, &plan["execution_a_bid_minor"], 0);
    append(0, "bid_lots", tick, &json!(1), 0);
    append(0, "mark_minor", tick, &plan["execution_a_bid_minor"], 0);
    append(1, "mark_minor", tick, &plan["execution_b_mark_minor"], 0);
    append(
        2,
        "ask_minor",
        tick,
        &case["c_ask_and_mark_minor"],
        integer(&case["c_ask_delay_s"])?,
    );
    append(2, "ask_lots", tick, &case["c_ask_lots"], 0);
    append(2, "mark_minor", tick, &case["c_ask_and_mark_minor"], 0);
    let bytes = serde_json::to_vec(&snapshot)?;
    let sha = policy::hash(&bytes);
    Ok((Snapshot::read_pinned(&bytes, &sha, source)?, sha))
}

fn integer(value: &Value) -> Result<u64> {
    value.as_u64().context("invalid frozen optimizer input")
}

fn prices(names: &[String], time: u64, cutoff: u64, snapshot: &Snapshot) -> Result<Vec<u64>> {
    column(names, "mark_minor", time, cutoff, snapshot)?
        .panel
        .context("unavailable synthetic mark")?
        .into_iter()
        .map(|r| r.value.as_u64().filter(|v| *v > 0).context("invalid mark"))
        .collect()
}

fn amounts(book: &Portfolio<'_>, names: &[String], marks: &[u64]) -> [u64; 3] {
    std::array::from_fn(|i| book.positions.get(&names[i]).copied().unwrap_or(0) * marks[i])
}

fn weight_change(weights: &[f64; 3], positions: &[u64; 3], nav: u64) -> f64 {
    weights
        .iter()
        .zip(positions)
        .map(|(w, p)| (w - *p as f64 / nav as f64).abs())
        .sum()
}

fn continuous_check(
    weights: &[f64; 3],
    positions: &[u64; 3],
    nav: u64,
    limit: u64,
    cap: u64,
) -> Option<&'static str> {
    if !weights.iter().all(|w| (0.0..=1.0).contains(w))
        || (weights.iter().sum::<f64>() - 1.0).abs() > 1e-9
    {
        return Some("invalid_weights");
    }
    if weights.iter().any(|w| w * 10_000.0 > cap as f64) {
        return Some("continuous_concentration");
    }
    let l1 = weight_change(weights, positions, nav);
    (l1 * 10_000.0 > limit as f64).then_some("continuous_turnover")
}

// Use integer comparisons for the actual cash flows and post-fee exposures.
// The gross notional limit and the change in stock weights are distinct.
fn final_check(
    before: &[u64; 3],
    pre: u64,
    after: &[u64; 3],
    post: u64,
    gross: u64,
    limit: u64,
    cap: u64,
) -> Option<&'static str> {
    let (pre, post) = (u128::from(pre), u128::from(post));
    if post == 0 || after.iter().map(|p| u128::from(*p)).sum::<u128>() > post {
        return Some("invalid_net_assets");
    }
    if after
        .iter()
        .any(|p| u128::from(*p) * BPS > post * u128::from(cap))
    {
        return Some("post_fee_concentration");
    }
    if u128::from(gross) * BPS > pre * u128::from(limit) {
        return Some("executed_turnover");
    }
    let l1 = before
        .iter()
        .zip(after)
        .map(|(a, b)| (u128::from(*a) * post).abs_diff(u128::from(*b) * pre))
        .sum::<u128>();
    (l1 * BPS > pre * post * u128::from(limit)).then_some("post_fee_weight_change")
}

fn finish(mut out: Value, book: &Portfolio<'_>, reason: Option<&str>) -> Result<Value> {
    let proof = execution::verify_path(
        book.query.initial_cash_minor,
        &book.worker_fills,
        &book.expected_ledger,
    )?;
    out["ledger"] = ledger_proof(&proof, book.executions.len());
    out["simulated_fills"] = json!(book.executions);
    out["reason"] = json!(reason);
    if reason.is_none() {
        out["status"] = json!("computed");
        out["result"] = out["post_fee"].clone();
    }
    Ok(out)
}

/// Size a separate cash-only illustration from a checked Qlib proposal.
/// The preregistered replay and its execution permissions stay unchanged.
pub fn with_capital(id: &str, capital_minor: u64) -> Result<Value> {
    ensure!(
        matches!(id, "gmv" | "mvo") && (1..=1_000_000_000).contains(&capital_minor),
        "capital preview requires gmv or mvo and 1 to 1000000000 minor units"
    );
    let mut receipt = evaluate(Some(id))?;
    ensure!(receipt["status"] == "computed", "Qlib proposal unavailable");
    receipt["capital_preview"] = sizing::preview(&receipt, capital_minor)?;
    Ok(receipt)
}

/// Inspect the fixed plan without any workers, or execute one named synthetic case.
pub fn evaluate(case_id: Option<&str>) -> Result<Value> {
    ensure!(
        policy::hash(PROTOCOL.as_bytes()) == PIN,
        "optimizer protocol drift"
    );
    let plan: Value = serde_json::from_str(PROTOCOL)?;
    let originals = order_audit::sources(&plan)?;
    let program = worker()?;
    let mut out = json!({
        "schema_version":1, "provenance":PROVENANCE, "scope":plan["scope"],
        "policy_version":plan["policy_version"], "protocol_sha256":PIN,
        "engine":"qlib.contrib.strategy.optimizer.PortfolioOptimizer","engine_commit":plan["engine_commit"],
        "base_sha256":BASE_SHA,"source_sha256":SOURCE_SHA,"worker_sha256":policy::hash(program.as_bytes()),
        "status":"blocked","result":null,"post_fee":null,"proposal":null,"failure":null,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,
        "order_submission_permitted":false,"out_of_sample_metrics":null
    });
    let Some(id) = case_id else {
        out["status"] = json!("planned");
        out["plan"] = plan;
        return Ok(out);
    };
    let case = scenario(&plan, id)?;
    out["case"] = case.clone();
    let limit = integer(&case["turnover_limit_bps"])?;
    let cap = integer(&case["name_limit_bps"])?;
    let Named(query): Named<Query> = serde_json::from_slice(&originals["query"])?;
    let quantity = query.validate(query.periods.len())?;
    let first = &query.periods[0];
    let second = &query.periods[1];
    let start = first.execution_utc_s;
    let decision = second.decision_utc_s;
    let tick = second.execution_utc_s;
    ensure!(
        query.lots == 1
            && query.rule_from_utc_s <= first.decision_utc_s
            && tick < query.rule_until_utc_s
            && integer(&plan["model"]["available_at_utc_s"])? <= decision,
        "invalid frozen clock or rule"
    );
    let calendar = Calendar::read_pinned(
        &originals["settlement"],
        plan["source_sha256"]["settlement"]
            .as_str()
            .context("calendar pin")?,
        &query.universe_id,
    )?;
    let opened = calendar.acquisition_at(start).map_err(anyhow::Error::msg)?;
    let current = calendar.acquisition_at(tick).map_err(anyhow::Error::msg)?;
    let roster = Roster::read_pinned(
        &originals["roster2"],
        &second.roster_sha256,
        &query.roster_source_id,
        &query.universe_id,
    )?;
    let names = &roster.members;
    ensure!(
        roster.availability(decision) == "eligible"
            && names.len() == 3
            && json!(names) == plan["instruments"],
        "unavailable roster or model order mismatch"
    );
    let scores = Snapshot::read_pinned(
        &originals["scores"],
        &query.score_snapshot_sha256,
        &query.score_source_id,
    )?;
    let signals = column(
        names,
        &query.score_field,
        second.score_period_end_utc_s,
        decision,
        &scores,
    )?;
    let values: Vec<_> = signals
        .panel
        .context("missing decision scores")?
        .into_iter()
        .map(|r| r.value)
        .collect();
    let (quotes, quote_sha) = market(&originals["quotes"], &plan, case, start, tick)?;
    let marks = prices(names, start, decision, &quotes)?;
    ensure!(
        json!(marks) == plan["reference_marks_minor"],
        "opening price mismatch"
    );
    let mut book = Portfolio::new(&query, &quotes, quantity, None);
    let opening = archived_targets(
        &originals["query"],
        &originals["roster1"],
        &originals["scores"],
        0,
    )?;
    for name in opening {
        ensure!(
            book.trade(&name, Side::Buy, start, Some(1), Some(opened))?
                .is_none(),
            "blocked opening trade"
        );
    }
    let previous = amounts(&book, names, &marks);
    let nav = book.cash + previous.iter().sum::<u64>();
    let job = json!({"method":case["method"],"model":plan["model"],"scores":values,
                  "positions_minor":previous,"nav_minor":nav,"turnover_limit_bps":limit});
    let input = serde_json::to_vec(&job)?;
    out["inputs"] = json!({"decision_utc_s":decision,"execution_utc_s":tick,"instruments":names,
        "lot_size":quantity,"reference_marks_minor":marks,"pre_cash_minor":book.cash,
        "score_panel_sha256":signals.panel_sha256,"derived_quotes_sha256":quote_sha,
        "solver_input":job,"solver_input_sha256":policy::hash(&input)});
    // For a fully invested long-only target, L1 change is at least the
    // starting cash fraction. Never retry with a wider constraint.
    if u128::from(book.cash) * BPS > u128::from(nav) * u128::from(limit) {
        return finish(out, &book, Some("turnover_infeasible"));
    }
    let solution = checked_solution(fixed_python::run_component(&program, &input)?)?;
    out["runtime"] = solution.runtime;
    let Some(weights) = solution.weights else {
        return finish(out, &book, Some("solver_warning"));
    };
    if let Some(reason) = continuous_check(&weights, &previous, nav, limit, cap) {
        return finish(out, &book, Some(reason));
    }
    let lots: [u64; 3] = std::array::from_fn(|i| {
        (weights[i] * nav as f64 / (quantity * marks[i]) as f64).floor() as u64
    });
    out["proposal"] = json!({"weights":weights,"whole_lots":lots,
        "stock_weight_change":weight_change(&weights,&previous,nav)});
    if lots.iter().any(|v| *v > 1) || lots == [0; 3] {
        return finish(out, &book, Some("unsupported_lot_target"));
    }
    let prior_fills = book.executions.len();
    let prior_fees = book.total_fees;
    // The existing policy holds zero or one whole lot per name. Sell first;
    // retain unchanged positions without charging a second fee.
    for side in [Side::Sell, Side::Buy] {
        for (name, target) in names.iter().zip(lots) {
            let held = book.positions.contains_key(name);
            let needed = match side {
                Side::Sell => held && target == 0,
                Side::Buy => !held && target == 1,
            };
            if !needed {
                continue;
            }
            if let Some(failure) = book.trade(name, side, tick, Some(2), Some(current))? {
                let reason = failure["reason"]
                    .as_str()
                    .context("missing trade rejection")?
                    .to_owned();
                out["failure"] = failure;
                return finish(out, &book, Some(&reason));
            }
        }
    }
    ensure!(
        names
            .iter()
            .zip(lots)
            .all(|(n, k)| book.positions.get(n).copied().unwrap_or(0) == k * quantity),
        "executed lots differ from proposal"
    );
    let final_marks = prices(names, tick, tick, &quotes)?;
    let after = amounts(&book, names, &final_marks);
    let post = book.cash + after.iter().sum::<u64>();
    let gross = book.executions[prior_fills..]
        .iter()
        .try_fold(0u64, |total, row| {
            total
                .checked_add(integer(&row["notional_minor"])?)
                .context("rebalance amount overflow")
        })?;
    let reason = final_check(&previous, nav, &after, post, gross, limit, cap);
    if reason == Some("invalid_net_assets") {
        return finish(out, &book, reason);
    }
    let actual = after.map(|amount| amount as f64 / post as f64);
    out["post_fee"] = json!({"cash_minor":book.cash,"positions_minor":after,"nav_minor":post,
        "weights":actual,"gross_turnover":gross as f64 / nav as f64,
        "stock_weight_change":weight_change(&actual,&previous,nav),
        "marks_minor":final_marks,"rebalance_notional_minor":gross,
        "rebalance_fees_minor":book.total_fees-prior_fees,"cumulative_fees_minor":book.total_fees});
    finish(out, &book, reason)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::attempt_usage::measure;

    #[test]
    fn definitions_bind_each_case_to_one_unit_without_solving() {
        use crate::research_fixtures::definition;
        let (_, usage) = measure(|| {
            let plan = evaluate(None).unwrap();
            for case in plan["plan"]["cases"].as_array().unwrap() {
                let id = case["id"].as_str().unwrap();
                let fixture = format!("optimizer_{id}_v1");
                let def = definition("Check the fixed rebalance", &fixture, 1).unwrap();
                let frozen = &def["recipe"]["manifest"]["transformation"];
                assert_eq!(frozen["scenario"], *case);
                assert_eq!(frozen["worker_sha256"], plan["worker_sha256"]);
                assert_eq!(def["inputs"]["documents"][7]["sha256"], PIN);
                assert_eq!(
                    def["preflight"]["request"]["profile"]["strategy"],
                    "portfolio_long_only"
                );
                assert_eq!(
                    def["execution_admission"]["scientific_execution_permitted"],
                    false
                );
                assert!(definition("Invalid budget", &fixture, 2).is_err());
            }
            for fixture in ["optimizer_v1", "optimizer_other_v1", "optimizer_gmv_v2"] {
                assert!(definition("Invalid case", fixture, 1).is_err());
            }
        });
        assert_eq!(usage["subprocesses"], json!([]));
    }

    #[test]
    fn plan_and_unknown_case_cannot_launch_workers() {
        let (_, usage) = measure(|| {
            let plan = evaluate(None).unwrap();
            assert_eq!(plan["plan"]["cases"].as_array().unwrap().len(), 8);
            assert_eq!(plan["status"], "planned");
            assert!(evaluate(Some("other")).is_err());
        });
        assert_eq!(usage["subprocesses"], json!([]));
    }

    #[test]
    fn refuse_runtime_drift_before_sizing() {
        let mut raw = json!({"weights":[0.4,0.3,0.3],"runtime":research_component::runtime()});
        assert!(checked_solution(raw.clone()).is_ok());
        for dependency in ["python", "numpy", "pandas", "scipy"] {
            let mut changed = raw.clone();
            changed["runtime"][dependency] = json!("unverified");
            assert!(checked_solution(changed).is_err());
        }
        raw["runtime"] = Value::Null;
        assert!(checked_solution(raw).is_err());
    }

    #[test]
    fn never_repair_relaxed_continuous_output() {
        let check =
            |weights, limit, cap| continuous_check(&weights, &[40, 30, 30], 100, limit, cap);
        for row in [[-0.01, 0.5, 0.51], [0.3, 0.4, 0.4], [0.3, 0.4, f64::NAN]] {
            assert_eq!(check(row, 9000, 6000), Some("invalid_weights"));
        }
        assert_eq!(
            check([0.7, 0.2, 0.1], 9000, 6000),
            Some("continuous_concentration")
        );
        assert_eq!(
            check([0.3, 0.4, 0.3], 1000, 6000),
            Some("continuous_turnover")
        );
        assert_eq!(check([0.4, 0.3, 0.3], 0, 4000), None);
    }

    #[test]
    fn integer_guards_apply_to_the_actual_marked_portfolio() {
        let check = |values, nav, amount, limit, cap| {
            final_check(&[50, 30, 0], 100, &values, nav, amount, limit, cap)
        };
        assert_eq!(check([50, 30, 0], 100, 20, 2000, 5000), None);
        assert_eq!(
            check([50, 30, 0], 99, 20, 2000, 5000),
            Some("post_fee_concentration")
        );
        assert_eq!(
            check([50, 30, 0], 100, 21, 2000, 5000),
            Some("executed_turnover")
        );
        assert_eq!(
            check([45, 46, 0], 100, 20, 2000, 5000),
            Some("post_fee_weight_change")
        );
        assert_eq!(
            check([60, 41, 0], 100, 0, 0, 10000),
            Some("invalid_net_assets")
        );
        assert_eq!(check([0, 0, 0], 0, 0, 0, 10000), Some("invalid_net_assets"));
    }

    #[test]
    fn precheck_rejects_infeasible_limit_before_solving() {
        let (result, usage) = measure(|| evaluate(Some("infeasible")).unwrap());
        assert_eq!(result["reason"], "turnover_infeasible");
        assert!(result["proposal"].is_null() && result["result"].is_null());
        let processes = usage["subprocesses"].as_array().unwrap();
        assert_eq!(processes.len(), 1);
        assert_eq!(
            processes[0]["worker_sha256"],
            result["ledger"]["worker_sha256"]
        );
    }
}
