//! Optional report on a fresh, ledger-checked synthetic replay.
use crate::{fixed_python, policy, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};

const UPSTREAM: &str = include_str!("../third_party/qlib/qlib/contrib/evaluate.py");
const SOURCE_SHA: &str = "f4440ebaab095d7f239f5ea53fc8d9f686a304262a10223afb07d93b9d1da636";
const FUNCTION_SHA: &str = "858ff3db9498c8fd70e40f720525267374432ae8cde2af90da4595032e1ee909";
const COMMIT: &str = "8a165037314818e6d6b93dc165841e5582063a74";

fn worker() -> Result<String> {
    // Importing the whole module would also load data providers and exchange
    // code. Only the unchanged risk_analysis definition is needed.
    ensure!(
        policy::hash(UPSTREAM.as_bytes()) == SOURCE_SHA,
        "Qlib source changed"
    );
    let body = UPSTREAM
        .lines()
        .skip(25)
        .take(68)
        .collect::<Vec<_>>()
        .join("\n");
    ensure!(
        policy::hash(body.as_bytes()) == FUNCTION_SHA,
        "Qlib function changed"
    );
    Ok(format!(
        "\"\"\"{}\"\"\"\nfrom typing import Literal\n{body}\n{}",
        include_str!("../third_party/qlib/LICENSE"),
        include_str!("../workers/qlib_risk/adapter.py")
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Measurement {
    geometric_mean_per_interval: f64,
    sample_log_return_std: f64,
    max_drawdown: f64,
    numpy: String,
    pandas: String,
}

/// Always run the original evaluator. Callers cannot supply their own
/// valuations, ledger verification flag or previously archived receipt.
pub fn evaluate(
    query: &[u8],
    rosters: &[Vec<u8>],
    scores: &[u8],
    quotes: &[u8],
    settlement: Option<&[u8]>,
) -> Result<Value> {
    let mut replay = crate::asof::portfolio::evaluate_with_settlement(
        query, rosters, scores, quotes, settlement,
    )?;
    replay["qlib_risk"] = report(&replay)?;
    Ok(replay)
}

fn report(replay: &Value) -> Result<Value> {
    ensure!(
        replay["scope"] == "synthetic_portfolio_replay"
            && replay["synthetic_only"] == true
            && replay["research_validated"] == false
            && replay["deployment_permitted"] == false,
        "risk scope mismatch"
    );
    let mut out = json!({
        "schema_version":1,"scope":"synthetic_qlib_portfolio_risk","provenance":PROVENANCE,
        "engine":"qlib.contrib.evaluate.risk_analysis","engine_commit":COMMIT,
        "source_sha256":SOURCE_SHA,"function_sha256":FUNCTION_SHA,"mode":"product",
        "query_sha256":replay["query_sha256"],"status":"blocked","reason":"portfolio_blocked",
        "metrics":null,"annualized_metrics":null,"out_of_sample_metrics":null,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false
    });
    let result = &replay["result"];
    if replay["status"] == "blocked" && result.is_null() {
        return Ok(out);
    }
    ensure!(
        replay["status"] == "computed"
            && result["ledger_verified"] == true
            && result["engine_commit"] == COMMIT,
        "verified Qlib ledger required"
    );
    let bindings = &replay["bindings"];
    let periods = result["periods"].as_array().context("missing valuations")?;
    let schedule = bindings["periods"].as_array().context("missing schedule")?;
    ensure!(
        (1..=8).contains(&periods.len()) && periods.len() == schedule.len(),
        "incomplete NAV path"
    );
    let mut nav = vec![bindings["initial_cash_minor"]
        .as_u64()
        .context("missing initial capital")?];
    for (row, point) in periods.iter().zip(schedule) {
        ensure!(
            row["execution_utc_s"] == point["execution_utc_s"] && row["execution_utc_s"].is_u64(),
            "valuation clock mismatch"
        );
        nav.push(row["nav_minor"].as_u64().context("missing portfolio NAV")?);
    }
    nav.push(
        result["ending_cash_minor"]
            .as_u64()
            .context("missing liquidation cash")?,
    );
    if nav.contains(&0) {
        out["reason"] = json!("nonpositive_nav");
        return Ok(out);
    }
    let program = worker()?;
    let input = serde_json::to_vec(&nav)?;
    let metrics: Measurement =
        serde_json::from_value(fixed_python::run_component(&program, &input)?)?;
    let drawdown = result["max_drawdown"]
        .as_f64()
        .context("missing drawdown")?;
    ensure!(
        (0.0..=1.0).contains(&metrics.max_drawdown)
            && (metrics.max_drawdown - drawdown).abs() <= 1e-12
            && metrics.sample_log_return_std >= 0.0
            && metrics.geometric_mean_per_interval >= -1.0,
        "Qlib risk output disagrees with the replay"
    );
    out["status"] = json!("computed");
    out["reason"] = Value::Null;
    out["worker_sha256"] = json!(policy::hash(program.as_bytes()));
    out["input_sha256"] = json!(policy::hash(&input));
    out["runtime"] = json!({"numpy":metrics.numpy,"pandas":metrics.pandas});
    out["interval_count"] = json!(nav.len() - 1);
    out["nav_minor"] = json!(nav);
    out["valuation_basis"] =
        json!("initial_capital_then_execution_marks_then_liquidation_after_fees");
    out["metrics"] = json!({"max_drawdown":metrics.max_drawdown,
        "geometric_mean_per_interval":metrics.geometric_mean_per_interval,
        "sample_log_return_std":metrics.sample_log_return_std});
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::attempt_usage::measure;

    fn replay(mark: u64, cash: u64, drawdown: f64) -> Value {
        json!({
            "scope":"synthetic_portfolio_replay","status":"computed","synthetic_only":true,
            "research_validated":false,"deployment_permitted":false,
            "bindings":{"initial_cash_minor":100,"periods":[{"execution_utc_s":9}]},
            "result":{"ledger_verified":true,"engine_commit":COMMIT,
                "periods":[{"execution_utc_s":9,"nav_minor":mark}],
                "ending_cash_minor":cash,"max_drawdown":drawdown}
        })
    }

    #[test]
    fn no_risk_process_for_missing_ledger_marks_or_nonpositive_nav() {
        let (_, usage) = measure(|| {
            let mut damaged = replay(100, 100, 0.0);
            for (pointer, value) in [
                ("/result/ledger_verified", json!(false)),
                ("/result/periods/0/execution_utc_s", json!(10)),
                ("/result/periods/0/nav_minor", Value::Null),
                ("/bindings/periods", json!([])),
                ("/deployment_permitted", json!(true)),
            ] {
                let mut copy = damaged.clone();
                *copy.pointer_mut(pointer).unwrap() = value;
                assert!(report(&copy).is_err());
            }
            damaged["status"] = json!("blocked");
            damaged["result"] = Value::Null;
            let blocked = report(&damaged).unwrap();
            assert_eq!(blocked["reason"], "portfolio_blocked");
            assert!(blocked["metrics"].is_null());
            let zero = report(&replay(100, 0, 1.0)).unwrap();
            assert_eq!(zero["reason"], "nonpositive_nav");
            assert!(zero["metrics"].is_null());
        });
        assert_eq!(usage["subprocesses"], json!([]));
    }

    #[test]
    fn qlib_handles_constant_nav_and_cross_checks_terminal_drawdown() {
        let flat = report(&replay(100, 100, 0.0)).unwrap();
        assert_eq!(flat["metrics"]["sample_log_return_std"], 0.0);
        assert_eq!(flat["metrics"]["geometric_mean_per_interval"], 0.0);
        let liquidation = report(&replay(120, 90, 0.25)).unwrap();
        assert_eq!(liquidation["interval_count"], 2);
        assert!((liquidation["metrics"]["max_drawdown"].as_f64().unwrap() - 0.25).abs() < 1e-12);
        assert!(report(&replay(120, 90, 0.10)).is_err());
    }
}
