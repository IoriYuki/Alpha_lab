//! Owner-scoped decision summaries from approved attempts. No solver is started here.
use super::{research_fixtures, Attempt};
use crate::{asof::portfolio::optimizer, policy};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};

pub(super) fn is_case(attempt: &Attempt) -> bool {
    attempt.fixture().and_then(optimizer::case_id).is_some()
}

pub(crate) fn summary(run: &Value) -> Result<Value> {
    let d = &run["definition"];
    let id = d["fixture"]
        .as_str()
        .and_then(optimizer::case_id)
        .context("unsupported_recipe")?;
    let m = &run["manifest"];
    let r = &run["result"];
    ensure!(
        run["definition_sha256"] == policy::digest(d)
            && d["budget_units"] == 1
            && run["attempt_number"].as_u64().is_some_and(|n| n <= 1)
            && d["recipe"]["manifest"]["transformation"]["scenario"]["id"] == id,
        "integrity_failed"
    );
    let mut out = json!({
        "run_id":run["run_id"],"fixture":d["fixture"],"case":id,"status":run["status"],
        "attempt":run["attempt_number"],"spent_units":run["budget"]["spent_units"],
        "definition_sha256":run["definition_sha256"], "manifest_sha256":run["manifest_sha256"],
        "result_sha256":m["result_sha256"], "reason":run["error"],
        "proposal":null, "post_fee":null, "allocation_available":false, "ledger_verified":false
    });
    if !matches!(run["status"].as_str(), Some("succeeded" | "blocked")) {
        ensure!(r.is_null(), "integrity_failed");
        return Ok(out);
    }
    let ok = run["status"] == "succeeded";
    let t = &d["recipe"]["manifest"]["transformation"];
    research_fixtures::check_audit_inputs(d)?;
    ensure!(
        r["scope"] == "synthetic_portfolio_optimization"
            && r["synthetic_only"] == true
            && r["case"] == t["scenario"]
            && r["protocol_sha256"] == t["protocol_sha256"]
            && r["worker_sha256"] == t["worker_sha256"]
            && r["ledger"]["status"] == "verified"
            && m["result_sha256"] == policy::digest(r)
            && r["research_validated"] == false
            && r["deployment_permitted"] == false
            && r["order_submission_permitted"] == false
            && if ok {
                r["status"] == "computed"
                    && r["result"].is_object()
                    && r["result"] == r["post_fee"]
                    && r["reason"].is_null()
            } else {
                r["status"] == "blocked" && r["result"].is_null() && r["reason"].is_string()
            },
        "integrity_failed"
    );
    out["allocation_available"] = json!(ok);
    out["ledger_verified"] = json!(true);
    out["reason"] = r["reason"].clone();
    out["proposal"] = r["proposal"].clone();
    out["post_fee"] = r["post_fee"].clone();
    Ok(out)
}

pub(super) fn compare(left: &Attempt, right: &Attempt) -> Result<Value> {
    let a = summary(&left.history)?;
    let b = summary(&right.history)?;
    let basis = ["inputs", "code", "environment"].iter().all(|key| {
        let x = &left.definition[*key]["sha256"];
        x.is_string() && *x == right.definition[*key]["sha256"]
    });
    let reason = if !left.succeeded() || !right.succeeded() {
        Some("allocation_unavailable")
    } else if a["case"] == b["case"] {
        Some("same_objective")
    } else if !basis
        || left.result()["inputs"]["derived_quotes_sha256"]
            != right.result()["inputs"]["derived_quotes_sha256"]
    {
        Some("comparison_basis_mismatch")
    } else {
        None
    };
    let mut delta = Value::Null;
    if reason.is_none() {
        for key in [
            "cash_minor",
            "nav_minor",
            "rebalance_fees_minor",
            "rebalance_notional_minor",
        ] {
            let value = |item: &Value| {
                item["post_fee"][key]
                    .as_i64()
                    .filter(|n| *n >= 0)
                    .context("integrity_failed")
            };
            delta[key] = json!(value(&b)? - value(&a)?);
        }
    }
    Ok(
        json!({"schema_version":1, "scope":"synthetic_optimizer_comparison", "left":a, "right":b,
        "status":if reason.is_some() {"not_comparable"} else {"comparable"},
        "reason":reason, "right_minus_left":delta, "synthetic_only":true, "research_validated":false,
        "order_submission_permitted":false,"deployment_permitted":false,"out_of_sample_metrics":null}),
    )
}
