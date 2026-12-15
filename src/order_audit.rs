//! Count frozen synthetic order intentions against the existing portfolio replay.
use crate::{asof::portfolio, policy, research_fixtures, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(crate) const PROTOCOL: &str =
    include_str!("../examples/research/order-audit/protocol.synthetic.json");
const PIN: &str = "2b92c774249e6ed289cd78b48146a6caab5702720885394af858e046e4efdc58";
pub(crate) const CALENDAR: &str =
    include_str!("../examples/research/portfolio/settlement.synthetic.json");
type Documents = BTreeMap<String, Vec<u8>>;

pub(crate) fn case_id(fixture: &str) -> Option<&'static str> {
    match fixture {
        "order_reference_v1" => Some("reference"),
        "order_zero_capacity_v1" => Some("zero_capacity"),
        "order_missing_ask_v1" => Some("missing_ask"),
        _ => None,
    }
}

fn protocol() -> Result<Value> {
    ensure!(
        policy::hash(PROTOCOL.as_bytes()) == PIN,
        "frozen order protocol changed"
    );
    Ok(serde_json::from_str(PROTOCOL)?)
}

fn scenario<'a>(protocol: &'a Value, id: &str) -> Result<&'a Value> {
    protocol["cases"]
        .as_array()
        .context("invalid protocol cases")?
        .iter()
        .find(|c| c["id"] == id)
        .context("unknown order case")
}

/// Validate the intervention without starting a worker. Original bytes and
/// the entire protocol are kept in the frozen definition for later review.
pub(crate) fn plan(id: &str) -> Result<Value> {
    let protocol = protocol()?;
    let case = scenario(&protocol, id)?;
    inputs(&sources(&protocol)?, case, &protocol)?;
    Ok(
        json!({"kind":"preregistered_order_case","version":1,"protocol_sha256":PIN,
        "policy_version":protocol["policy_version"],"scenario":case,
        "intent_count":protocol["orders"].as_array().context("invalid orders")?.len(),
        "intents_sha256":policy::digest(&protocol["orders"])}),
    )
}

pub(crate) fn sources(protocol: &Value) -> Result<Documents> {
    let manifest = research_fixtures::fixture_inputs("portfolio_v1")?;
    let mut originals = Documents::new();
    for entry in manifest["documents"]
        .as_array()
        .context("missing portfolio originals")?
    {
        let slot = entry["slot"].as_str().context("missing document slot")?;
        let bytes = entry["content"]
            .as_str()
            .context("missing portfolio document")?
            .as_bytes();
        let digest = policy::hash(bytes);
        ensure!(
            protocol["source_sha256"][slot] == digest && entry["embedded_source_sha256"] == digest,
            "portfolio source pin drift"
        );
        ensure!(
            originals.insert(slot.into(), bytes.to_vec()).is_none(),
            "duplicate original"
        );
    }
    ensure!(
        protocol["source_sha256"]["settlement"] == policy::hash(CALENDAR.as_bytes()),
        "calendar pin drift"
    );
    originals.insert("settlement".into(), CALENDAR.as_bytes().to_vec());
    ensure!(
        originals.len() == 7
            && originals.len()
                == protocol["source_sha256"]
                    .as_object()
                    .context("invalid source pins")?
                    .len(),
        "incomplete originals"
    );
    Ok(originals)
}

fn inputs(originals: &Documents, case: &Value, protocol: &Value) -> Result<(Vec<u8>, Vec<u8>)> {
    let mut quotes = originals["quotes"].clone();
    if case["change"] != "original" {
        let mut snapshot: Value = serde_json::from_slice(&quotes)?;
        let rows = snapshot["records"]
            .as_array_mut()
            .context("missing quote rows")?;
        let target = &protocol["intervention"];
        let key = json!({"instrument":target["instrument"],"period_end_utc_s":target["tick_utc_s"],"field":case["field"]});
        let indices: Vec<_> = rows
            .iter()
            .enumerate()
            .filter(|(_, r)| r["key"] == key && r["revision"] == target["revision"])
            .map(|(index, _)| index)
            .collect();
        let [index] = indices.as_slice() else {
            anyhow::bail!("quote intervention requires one record")
        };
        match case["change"].as_str() {
            Some("set_zero") => {
                ensure!(rows[*index]["value"] == 1, "unexpected original capacity");
                rows[*index]["value"] = json!(0);
            }
            Some("remove_record") => {
                rows.remove(*index);
            }
            _ => anyhow::bail!("unknown intervention"),
        }
        quotes = serde_json::to_vec(&snapshot)?;
    }
    let mut query: Value = serde_json::from_slice(&originals["query"])?;
    query["quote_snapshot_sha256"] = json!(policy::hash(&quotes));
    query["settlement_sha256"] = protocol["source_sha256"]["settlement"].clone();
    let query = serde_json::to_vec(&query)?;
    ensure!(
        case["quotes_sha256"] == policy::hash(&quotes)
            && case["query_sha256"] == policy::hash(&query),
        "intervention digest mismatch"
    );
    Ok((query, quotes))
}

#[derive(Default, Serialize)]
struct Counts {
    filled: usize,
    rejected: usize,
    unknown: usize,
    unreached: usize,
    unassessed: usize,
}

impl Counts {
    fn record(&mut self, status: &str) -> Result<()> {
        match status {
            "filled" => self.filled += 1,
            "rejected" => self.rejected += 1,
            "unknown" => self.unknown += 1,
            "unreached" => self.unreached += 1,
            "unassessed" => self.unassessed += 1,
            _ => anyhow::bail!("unknown order status"),
        }
        Ok(())
    }

    fn summary(&self, total: usize) -> Result<Value> {
        ensure!(
            total > 0
                && total
                    == self.filled
                        + self.rejected
                        + self.unknown
                        + self.unreached
                        + self.unassessed,
            "order denominator mismatch"
        );
        let ratio = json!({"numerator":self.filled,"denominator":total});
        Ok(
            json!({"status_counts":self,"confirmed_fill_fraction":(self.unassessed<total).then_some(&ratio),
            "fully_known_fill_rate":(self.filled+self.rejected==total).then_some(&ratio)}),
        )
    }
}

fn classify(intent: &Value, attempt: Option<&Value>, assessed: bool) -> Result<Value> {
    let (status, reason, evidence) = if !assessed {
        ("unassessed", Some("replay_unavailable"), None)
    } else if let Some(row) = attempt {
        ensure!(
            ["period", "tick_utc_s", "instrument", "side"]
                .iter()
                .all(|k| row.get(k) == intent.get(k)),
            "observed order differs from frozen intent"
        );
        match (row["execution"].is_object(), row["failure"].is_object()) {
            (true, false) => ("filled", None, Some(&row["execution"])),
            (false, true) => {
                let reason = row["failure"]["reason"]
                    .as_str()
                    .context("order failure lacks a reason")?;
                let status = match reason {
                    "insufficient_liquidity"
                    | "insufficient_cash"
                    | "insufficient_sellable_quantity" => "rejected",
                    "incomplete_panel" => "unknown",
                    _ => anyhow::bail!("unexpected block for fixed audit"),
                };
                (status, Some(reason), Some(&row["failure"]))
            }
            _ => anyhow::bail!("ambiguous order evidence"),
        }
    } else {
        ("unreached", Some("earlier_order_blocked"), None)
    };
    let mut row = intent.clone();
    row["status"] = json!(status);
    row["reason"] = json!(reason);
    row["evidence_sha256"] = json!(evidence.map(policy::digest));
    for field in ["quantity", "price_minor", "fee_minor", "cash_after_minor"] {
        row[field] = if status == "filled" {
            json!(evidence
                .and_then(|v| v[field].as_u64())
                .context("incomplete fill evidence")?)
        } else {
            Value::Null
        };
    }
    Ok(row)
}

fn audit_case(
    originals: &Documents,
    rosters: &[Vec<u8>],
    case: &Value,
    protocol: &Value,
    aggregate: &mut Counts,
) -> Result<Value> {
    let (query, quotes) = inputs(originals, case, protocol)?;
    let intents = protocol["orders"]
        .as_array()
        .context("invalid frozen orders")?;
    let result = portfolio::evaluate_with_order_trace(
        &query,
        rosters,
        &originals["scores"],
        &quotes,
        Some(CALENDAR.as_bytes()),
    );
    let (replay_status, trace, proof) = match result {
        Ok((receipt, trace, proof)) => {
            let status = receipt["status"]
                .as_str()
                .context("missing replay status")?;
            ensure!(
                trace.len() <= intents.len() && !trace.is_empty(),
                "invalid fixed trace length"
            );
            let failures: Vec<_> = trace
                .iter()
                .enumerate()
                .filter(|(_, r)| !r["failure"].is_null())
                .map(|(index, _)| index)
                .collect();
            match status {
                "computed" => ensure!(
                    failures.is_empty()
                        && trace.len() == intents.len()
                        && receipt["result"]["ledger_verified"] == true,
                    "incomplete verified replay"
                ),
                "blocked" => ensure!(
                    failures == [trace.len() - 1]
                        && trace.last().context("missing last order")?["failure"]
                            == receipt["block"]
                        && receipt["result"].is_null(),
                    "block outside frozen orders"
                ),
                _ => anyhow::bail!("unexpected replay status"),
            }
            ensure!(
                proof["status"] == "verified"
                    && proof["engine_commit"] == protocol["engine_commit"]
                    && proof["fill_count"] == trace.len() - failures.len(),
                "missing checked ledger prefix"
            );
            (status.to_owned(), trace, proof)
        }
        // Without a verified replay, its simulated prefix supplies no confirmed fills.
        Err(_) => ("unassessed".to_owned(), vec![], Value::Null),
    };
    let mut counts = Counts::default();
    let mut rows = Vec::with_capacity(intents.len());
    for (i, intent) in intents.iter().enumerate() {
        let row = classify(intent, trace.get(i), replay_status != "unassessed")?;
        let status = row["status"].as_str().context("missing order status")?;
        counts.record(status)?;
        aggregate.record(status)?;
        rows.push(row);
    }
    let mut case_result = counts.summary(intents.len())?;
    for key in ["id", "query_sha256", "quotes_sha256"] {
        case_result[key] = case[key].clone();
    }
    case_result["orders"] = json!(rows);
    case_result["ledger_proof"] = proof;
    case_result["replay_status"] = json!(replay_status);
    Ok(case_result)
}

/// Exactly one replay per approved run. A failed Qlib check is a worker
/// failure, never a liquidity rejection or an observed zero-fill rate.
pub(crate) fn execute_case(id: &str) -> Result<Value> {
    let protocol = protocol()?;
    let originals = sources(&protocol)?;
    let rosters = ["roster1", "roster2", "roster3"].map(|slot| originals[slot].clone());
    let case = audit_case(
        &originals,
        &rosters,
        scenario(&protocol, id)?,
        &protocol,
        &mut Counts::default(),
    )?;
    ensure!(
        case["replay_status"] != "unassessed",
        "order replay unverified"
    );
    Ok(
        json!({"schema_version":1,"scope":"synthetic_preregistered_order_case",
        "provenance":PROVENANCE,"protocol_sha256":PIN,"policy_version":protocol["policy_version"],
        "intents_sha256":policy::digest(&protocol["orders"]),
        "status":case["replay_status"],"case":case,"synthetic_only":true,
        "real_market_validated":false,"research_validated":false,"deployment_permitted":false}),
    )
}

pub fn evaluate(plan_only: bool) -> Result<Value> {
    let protocol = protocol()?;
    let originals = sources(&protocol)?;
    let cases = protocol["cases"]
        .as_array()
        .context("invalid protocol cases")?;
    if plan_only {
        for case in cases {
            inputs(&originals, case, &protocol)?;
        }
        return Ok(
            json!({"scope":"synthetic_order_constraint_plan","protocol_sha256":PIN,"protocol":protocol}),
        );
    }
    let rosters = ["roster1", "roster2", "roster3"].map(|slot| originals[slot].clone());
    let mut counts = Counts::default();
    let mut reports = Vec::with_capacity(cases.len());
    for case in cases {
        reports.push(audit_case(
            &originals,
            &rosters,
            case,
            &protocol,
            &mut counts,
        )?);
    }
    let total = cases.len()
        * protocol["orders"]
            .as_array()
            .context("invalid intentions")?
            .len();
    Ok(
        json!({"schema_version":1,"scope":"synthetic_order_constraint_audit","provenance":PROVENANCE,
        "policy_version":protocol["policy_version"],"protocol_sha256":PIN,"source_sha256":protocol["source_sha256"],
        "status":if counts.unassessed>0 {"partial"} else {"audited"},"cases":reports,"summary":counts.summary(total)?,
        "synthetic_only":true,"real_market_validated":false,"research_validated":false,"deployment_permitted":false}),
    )
}
