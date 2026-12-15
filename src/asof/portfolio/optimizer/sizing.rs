//! Multi-lot planning from a fixed, checked continuous target. No new fills.
use super::{
    execution, fixed_python, integer, order_audit, policy, research_component, Named, Query,
    PROTOCOL,
};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};

const SOURCE: &str =
    include_str!("../../../../third_party/pyportfolioopt/pypfopt/discrete_allocation.py");
const LICENSE: &str = include_str!("../../../../third_party/pyportfolioopt/LICENSE");
const SHA: &str = "7b8204525ed2283dee7dd988f3912328b2ccd294e331652f0b28e08e4f81913f";
const COMMIT: &str = "a6638d2e06dae6f444fd022cfd4b3c528902a85b";

fn worker() -> Result<String> {
    ensure!(
        policy::hash(SOURCE.as_bytes()) == SHA
            && policy::hash(LICENSE.as_bytes())
                == "0e401d63a7b31bde363ca577a2537af1c345fccbf532edc55cb589f568b2a883",
        "PyPortfolioOpt source drift"
    );
    let body = SOURCE
        .lines()
        .enumerate()
        .filter_map(|(i, line)| matches!(i + 1, 6 | 7 | 10 | 11 | 42..=285).then_some(line))
        .collect::<Vec<_>>()
        .join("\n");
    ensure!(
        policy::hash(body.as_bytes())
            == "ed84bbf21f41e8afc6512c4616dc0958c627e6150abcd7af7d94d9aced444fe1",
        "PyPortfolioOpt greedy implementation drift"
    );
    Ok(format!(
        "\"\"\"{LICENSE}\"\"\"\n{body}\n{}",
        include_str!("../../../../workers/pyportfolioopt/adapter.py")
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Sizing {
    lots: Option<[u64; 3]>,
    unspent_minor: Option<u64>,
    runtime: Value,
}

pub(super) fn preview(receipt: &Value, capital: u64) -> Result<Value> {
    let originals = order_audit::sources(&serde_json::from_str(PROTOCOL)?)?;
    let Named(query): Named<Query> = serde_json::from_slice(&originals["query"])?;
    let inputs = &receipt["inputs"];
    let marks: [u64; 3] = serde_json::from_value(inputs["reference_marks_minor"].clone())?;
    let prices = marks.map(|p| p * query.lot_size);
    // At most three buy tickets. The spare reserve is returned as cash.
    let reserve =
        (3 * query.minimum_fee_minor + (capital * query.buy_fee_bps).div_ceil(10000)).min(capital);
    let investable = capital - reserve;
    let job = json!({"instruments":inputs["instruments"], "weights":receipt["proposal"]["weights"],
        "lot_prices_minor":prices, "investable_minor":investable});
    let bytes = serde_json::to_vec(&job)?;
    let program = worker()?;
    let allocation: Sizing =
        serde_json::from_value(fixed_python::run_component(&program, &bytes)?)?;
    let mut runtime = research_component::runtime();
    runtime
        .as_object_mut()
        .context("runtime contract")?
        .remove("scipy");
    ensure!(allocation.runtime == runtime, "sizing runtime mismatch");
    let mut out = json!({"scope":"synthetic_cash_only_sizing","schema_version":1,
        "engine":"PyPortfolioOpt.DiscreteAllocation.greedy_portfolio","engine_commit":COMMIT,
        "source_sha256":SHA,"worker_sha256":policy::hash(program.as_bytes()),
        "runtime":runtime,"worker_input_sha256":policy::hash(&bytes),"capital_minor":capital,
        "fee_reserve_minor":reserve,"lot_size":query.lot_size,"lot_prices_minor":prices,
        "buy_fee_bps":query.buy_fee_bps,"minimum_fee_minor":query.minimum_fee_minor,
        "status":"blocked","reason":null,"proposed_lots":allocation.lots,"estimate":null,
        "synthetic_only":true,"execution_checked":false,"capacity_checked":false,
        "turnover_checked":false,"order_submission_permitted":false,
        "research_validated":false,"deployment_permitted":false});
    let Some(lots) = allocation.lots else {
        ensure!(
            allocation.unspent_minor.is_none(),
            "unbound sizing remainder"
        );
        out["reason"] = json!("no_initial_whole_lot");
        return Ok(out);
    };
    ensure!(
        lots.iter().any(|k| *k > 0) && lots.iter().all(|k| *k <= investable),
        "invalid lot count"
    );
    let amounts: [u64; 3] = std::array::from_fn(|i| lots[i] * prices[i]);
    let total = amounts.iter().sum::<u64>();
    ensure!(
        total <= investable && allocation.unspent_minor == Some(investable - total),
        "discrete allocation does not reconcile"
    );
    let charges = amounts.map(|amount| {
        if amount == 0 {
            0
        } else {
            execution::commission(amount, query.buy_fee_bps, query.minimum_fee_minor)
        }
    });
    let fees = charges.iter().sum::<u64>();
    ensure!(
        fees <= reserve && total + fees <= capital,
        "fee reserve exceeded"
    );
    let nav = capital - fees;
    let cap = integer(&receipt["case"]["name_limit_bps"])?;
    if amounts.iter().any(|v| *v * 10_000 > nav * cap) {
        out["reason"] = json!("post_fee_concentration");
        return Ok(out);
    }
    out["estimate"] = json!({"instruments":inputs["instruments"], "whole_lots":lots,
        "quantities":lots.map(|k| k*query.lot_size),"positions_minor":amounts, "fees_minor":charges,
        "total_fees_minor":fees,"notional_minor":total,"cash_minor":nav-total,"nav_minor":nav});
    out["status"] = json!("estimated");
    Ok(out)
}
