//! Fixed cash-entry experiment. The original one-lot rebalance remains unchanged.
use super::{final_check, integer, with_capital};
use crate::{
    asof::{
        execution::{self, Side},
        portfolio::ledger_proof,
        select_panel,
        source_admission::rights_reason,
        universe::Roster,
        ObservationKey, Record, Snapshot, State, MODE,
    },
    fixed_python, policy, PROVENANCE,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;

const PROTOCOL: &str =
    include_str!("../../../../examples/research/portfolio-depth/protocol.synthetic.json");
const PIN: &str = "3100fe6e546947aa1fcf8b7d2f9c4def74be0fd0cc36ef6d76cec8542a13366a";
const MARKET: &str =
    include_str!("../../../../examples/research/portfolio-depth/market.synthetic.json");
const ROSTER: &[u8] =
    include_bytes!("../../../../examples/research/portfolio/roster2.synthetic.json");
const WORKER: &str = include_str!("../../../../workers/portfolio_depth/adapter.py");
const REQUIREMENTS: &[u8] = include_bytes!("../../../../workers/portfolio_depth/requirements.txt");

fn text(v: &Value) -> Result<&str> {
    v.as_str().context("invalid depth contract string")
}

fn intervene(market: &mut Value, plan: &Value, treatment: &Value) -> Result<()> {
    let row = market["rows"]
        .as_array_mut()
        .context("missing frozen quotes")?
        .iter_mut()
        .find(|r| r["instrument"] == plan["intervention_instrument"])
        .context("intervention instrument absent")?;
    if let Some(q) = treatment.get("second_ask_lots") {
        row["second_ask"]["lots"] = q.clone();
    }
    if let Some(t) = treatment.get("quote_received_at_utc_s") {
        row["received_at_utc_s"] = t.clone();
    }
    if let Some(t) = treatment.get("second_received_at_utc_s") {
        row["second_ask"]["received_at_utc_s"] = t.clone();
    }
    Ok(())
}

// Retain the two independent publication and receipt clocks. The second offer
// is additional fixture evidence, never inferred from an OpenBB quote.
fn level(market: &Value, second: bool, tick: u64) -> Result<Snapshot> {
    let mut records = Vec::new();
    for row in market["rows"].as_array().context("missing quotes")? {
        let mut add = |field: &str, clocks: &Value, value: &Value| -> Result<()> {
            let record = Record {
                key: ObservationKey {
                    instrument: text(&row["instrument"])?.to_owned(),
                    field: field.to_owned(),
                    period_end_utc_s: tick,
                },
                revision: 1,
                published_at_utc_s: clocks["published_at_utc_s"].as_u64(),
                received_at_utc_s: clocks["received_at_utc_s"].as_u64(),
                state: State::Value,
                value: Some(integer(value)?.into()),
            };
            record.validate()?;
            records.push(record);
            Ok(())
        };
        let quote = &row["quote"];
        let next = &row["second_ask"];
        ensure!(
            quote["ask_exchange"] == market["venue"]
                && quote["bid_exchange"] == market["venue"]
                && 0 < integer(&quote["bid"])?
                && integer(&quote["bid"])? < integer(&quote["ask"])?
                && integer(&quote["ask"])? < integer(&next["price_minor"])?
                && integer(&quote["ask_size"])? > 0
                && integer(&next["lots"])? > 0,
            "invalid price ladder"
        );
        if second {
            add("ask_minor", next, &next["price_minor"])?;
            add("ask_lots", next, &next["lots"])?;
        } else {
            add("ask_minor", row, &quote["ask"])?;
            add("ask_lots", row, &quote["ask_size"])?;
            add("bid_minor", row, &quote["bid"])?;
            add("bid_lots", row, &quote["bid_size"])?;
        }
    }
    Ok(Snapshot {
        schema_version: 1,
        mode: MODE.into(),
        source_id: text(&market["source_id"])?.to_owned(),
        records,
    })
}

fn block(mut receipt: Value, reason: &str) -> Value {
    receipt["reason"] = json!(reason);
    receipt
}

pub fn evaluate(case: Option<&str>, scenario: Option<&str>, capital: Option<u64>) -> Result<Value> {
    ensure!(
        policy::hash(PROTOCOL.as_bytes()) == PIN,
        "depth protocol drift"
    );
    let plan: Value = serde_json::from_str(PROTOCOL)?;
    let mut market: Value = serde_json::from_str(MARKET)?;
    let rights = &plan["rights"];
    let tick = integer(&plan["execution_utc_s"])?;
    let market_sha = policy::hash(MARKET.as_bytes());
    let roster_sha = policy::hash(ROSTER);
    ensure!(
        market_sha == rights["snapshot"]["sha256"]
            && roster_sha == rights["roster"]["sha256"]
            && plan["optimizer_protocol_sha256"] == super::PIN
            && market["as_of_utc_s"] == tick
            && market["size_unit"] == "round_lots"
            && market["price_unit"] == "minor",
        "frozen market source drift"
    );
    let mut out = json!({
        "schema_version":1, "scope":plan["scope"], "provenance":PROVENANCE, "synthetic_only":true,
        "protocol_sha256":PIN, "market_sha256":market_sha, "roster_sha256":roster_sha,
        "worker_sha256":policy::hash(WORKER.as_bytes()), "requirements_sha256":policy::hash(REQUIREMENTS),
        "status":"blocked","reason":null,"basis":null,"book":null,"ledger":null,"result":null,
        "research_validated":false,"deployment_permitted":false,"order_submission_permitted":false,
        "out_of_sample_metrics":null
    });
    let Some(id) = case else {
        ensure!(
            scenario.is_none() && capital.is_none(),
            "plan takes no inputs"
        );
        out["plan"] = plan;
        out["status"] = json!("planned");
        return Ok(out);
    };
    let name = scenario.unwrap_or("reference");
    let capital = capital.unwrap_or(integer(&plan["default_capital_minor"])?);
    ensure!(
        matches!(id, "gmv" | "mvo") && (1..=1_000_000_000).contains(&capital),
        "invalid depth request"
    );
    let treatment = plan["scenarios"]
        .get(name)
        .context("unknown depth scenario")?;
    let use_at = treatment["use_at_utc_s"].as_u64().unwrap_or(tick);
    out["request"] = json!({"case":id,"scenario":name,"capital_minor":capital});
    out["admission"] = json!({"use_at_utc_s":use_at,"cutoff_utc_s":tick,"status":"blocked",
        "scope":"synthetic_fixture_only","panels":[]});
    for (slot, source, hash) in [
        ("snapshot", &market["source_id"], &market_sha),
        ("roster", &rights["roster"]["source_id"], &roster_sha),
    ] {
        if let Some(reason) = rights_reason(rights, slot, source, hash, use_at)? {
            return Ok(block(out, reason));
        }
    }
    let roster = Roster::read_pinned(
        ROSTER,
        &roster_sha,
        text(&rights["roster"]["source_id"])?,
        text(&plan["universe_id"])?,
    )?;
    let rows = market["rows"].as_array().context("missing frozen quotes")?;
    ensure!(
        rows.len() == 3
            && roster.members.len() == 3
            && rows
                .iter()
                .zip(&roster.members)
                .all(|(r, s)| r["instrument"] == *s),
        "depth universe mismatch"
    );
    if roster.availability(integer(&plan["decision_utc_s"])?) != "eligible"
        || roster.availability(tick) != "eligible"
    {
        return Ok(block(out, "roster_unavailable"));
    }
    intervene(&mut market, &plan, treatment)?;
    out["admission"]["derived_market_sha256"] = json!(policy::digest(&market));
    let levels = [level(&market, false, tick)?, level(&market, true, tick)?];
    for snapshot in &levels {
        let keys: Vec<_> = snapshot.records.iter().map(|r| r.key.clone()).collect();
        let selected = select_panel(&keys, tick, snapshot)?;
        out["admission"]["panels"]
            .as_array_mut()
            .unwrap()
            .push(json!(selected.panel_sha256));
        if selected.panel.is_none() {
            out["admission"]["missing"] = json!(selected
                .decisions
                .iter()
                .filter(|row| row["reason"] != "selected")
                .collect::<Vec<_>>());
            return Ok(block(out, "incomplete_panel"));
        }
    }
    out["admission"]["status"] = json!("eligible");
    // Only the approved optimizer inputs reach the sizing calculation. Neither
    // the execution book nor its intervention can affect the target or limit.
    out["basis"] = with_capital(id, capital)?;
    let basis = &out["basis"];
    let preview = &basis["capital_preview"];
    ensure!(
        preview["lot_size"] == market["lot_size"]
            && basis["inputs"]["instruments"] == json!(roster.members)
            && basis["inputs"]["decision_utc_s"] == plan["decision_utc_s"]
            && basis["inputs"]["execution_utc_s"] == tick,
        "depth sizing basis mismatch"
    );
    if preview["status"] == "blocked" {
        let reason = text(&preview["reason"])?.to_string();
        return Ok(block(out, &reason));
    }
    let mut rows = market["rows"].clone();
    for (i, row) in rows.as_array_mut().unwrap().iter_mut().enumerate() {
        let reference = integer(&basis["inputs"]["reference_marks_minor"][i])?;
        let offset = if row["instrument"] == plan["intervention_instrument"] {
            treatment.get("limit_above_reference_minor")
        } else {
            None
        };
        row["limit_minor"] =
            json!(reference + integer(offset.unwrap_or(&plan["limit_above_reference_minor"]))?);
        row["target_lots"] = preview["estimate"]["whole_lots"][i].clone();
    }
    let job = json!({"versions":plan["worker_versions"],"lot_size":market["lot_size"],"tick":tick,"rows":rows});
    let bytes = serde_json::to_vec(&job)?;
    let observed = fixed_python::run_market_depth(WORKER, &bytes)?;
    let (book, ledger) = account(&job, &observed, &levels, basis)?;
    out["ledger"] = ledger;
    out["book"] = book;
    if let Some(reason) = out["book"]["blocks"].get(0).cloned() {
        out["reason"] = reason;
    } else {
        out["result"] = out["book"]["post_fee"].clone();
        out["status"] = json!("computed");
    }
    Ok(out)
}

// Reconcile each reported fill with the frozen volume at that exact price.
// No deeper fill is admissible while a better eligible offer remains unused.
fn check_match(row: &Value, response: &Value, lot: u64) -> Result<()> {
    let fills = response["fills"]
        .as_array()
        .context("missing matched levels")?;
    let mut remaining = integer(&row["target_lots"])?;
    let mut used = 0;
    for (price, lots) in [
        (&row["quote"]["ask"], &row["quote"]["ask_size"]),
        (
            &row["second_ask"]["price_minor"],
            &row["second_ask"]["lots"],
        ),
    ] {
        if remaining == 0 || integer(price)? > integer(&row["limit_minor"])? {
            break;
        }
        let quantity = remaining.min(integer(lots)?);
        ensure!(
            fills.get(used) == Some(&json!({"price_minor":price,"quantity":quantity*lot})),
            "Nautilus fill conflicts with visible book"
        );
        used += 1;
        remaining -= quantity;
    }
    ensure!(
        fills.len() == used
            && *response
                == json!({"instrument":row["instrument"],
        "normalized_quote":row["quote"],"fills":fills}),
        "unexpected quote or fill"
    );
    Ok(())
}

fn account(
    job: &Value,
    observed: &Value,
    levels: &[Snapshot; 2],
    basis: &Value,
) -> Result<(Value, Value)> {
    let responses = observed["rows"]
        .as_array()
        .context("invalid book results")?;
    ensure!(
        responses.len() == 3 && *observed == json!({"versions":job["versions"],"rows":responses}),
        "depth worker version or schema mismatch"
    );
    let tick = integer(&job["tick"])?;
    let lot = integer(&job["lot_size"])?;
    let preview = &basis["capital_preview"];
    let initial = integer(&preview["capital_minor"])?;
    let mut cash = initial;
    let mut positions = BTreeMap::new();
    let mut amounts = [0; 3];
    let mut orders = Vec::new();
    let mut journal = Vec::new();
    let mut expected = Vec::new();
    let mut blocks = Vec::new();
    let mut gross = 0;
    let mut fees = 0;
    let mut cash_blocked = false;

    for (i, response) in responses.iter().enumerate() {
        let row = &job["rows"][i];
        check_match(row, response, lot)?;
        let symbol = text(&row["instrument"])?;
        let requested = integer(&row["target_lots"])?;
        let mut executed = Vec::new();
        let mut booked = 0;
        for (j, fill) in response["fills"].as_array().unwrap().iter().enumerate() {
            if cash_blocked {
                break;
            }
            let lots = integer(&fill["quantity"])? / lot;
            // Apply the existing fee and funding rule to each matched level.
            let entry = execution::fill(
                &levels[j],
                symbol,
                Side::Buy,
                tick,
                lot,
                lots,
                integer(&preview["buy_fee_bps"])?,
                integer(&preview["minimum_fee_minor"])?,
                cash,
            )?;
            let fill = match entry {
                Ok(fill) => fill,
                Err(block) => {
                    ensure!(
                        block["reason"] == "insufficient_cash",
                        "unexpected execution failure"
                    );
                    cash_blocked = true;
                    break;
                }
            };
            gross += integer(&fill.execution["notional_minor"])?;
            fees += integer(&fill.execution["fee_minor"])?;
            booked += lots;
            cash = fill.cash_after;
            positions.insert(symbol.to_owned(), booked * lot);
            journal.push(fill.worker_fill);
            expected.push((cash, positions.clone()));
            executed.push(fill.execution);
        }
        let cancelled = requested - booked;
        let reason = if cancelled == 0 {
            None
        } else if cash_blocked {
            Some("insufficient_cash")
        } else if integer(&row["limit_minor"])? < integer(&row["second_ask"]["price_minor"])? {
            Some("price_limit")
        } else {
            Some("insufficient_liquidity")
        };
        if let Some(reason) = reason {
            if !blocks.contains(&reason) {
                blocks.push(reason);
            }
        }
        amounts[i] = booked * lot * integer(&basis["inputs"]["reference_marks_minor"][i])?;
        orders.push(json!({"instrument":symbol,"limit_minor":row["limit_minor"],
            "requested_lots":requested,"filled_lots":booked,"cancelled_lots":cancelled,"reason":reason,
            "normalized_quote":response["normalized_quote"],"second_ask":row["second_ask"],
            "matched":response["fills"],"executed":executed}));
    }
    let proof = execution::verify_path(initial, &journal, &expected)?;
    let marked = amounts.iter().sum::<u64>();
    ensure!(
        initial == cash + gross + fees && gross >= marked,
        "depth account does not balance"
    );
    let nav = cash + marked;
    let estimate = &preview["estimate"];
    // Unfilled purchases release capital. They are not savings on execution.
    let unfilled = integer(&estimate["notional_minor"])?
        .checked_sub(marked)
        .context("booked more than the target")?;
    let fee_change = i128::from(fees) - i128::from(integer(&estimate["total_fees_minor"])?);
    let cash_change = i128::from(cash) - i128::from(integer(&estimate["cash_minor"])?);
    ensure!(
        cash_change == i128::from(unfilled) - i128::from(gross - marked) - fee_change,
        "preview and book cash disagree"
    );
    if let Some(reason) = final_check(
        &[0; 3],
        initial,
        &amounts,
        nav,
        gross,
        integer(&basis["case"]["turnover_limit_bps"])?,
        integer(&basis["case"]["name_limit_bps"])?,
    ) {
        blocks.push(reason);
    }
    let book = json!({"engine":"NautilusTrader.OrderBook.simulate_fills",
        "provider":"OpenBB.FrozenQuote.fetch_data","versions":observed["versions"],
        "worker_input_sha256":policy::digest(job),"orders":orders,"blocks":blocks,
        "limits":{"turnover_limit_bps":basis["case"]["turnover_limit_bps"],
            "name_limit_bps":basis["case"]["name_limit_bps"]},
        "versus_preview":{"unfilled_at_marks_minor":unfilled,"fee_change_minor":fee_change,
            "cash_change_minor":cash_change},
        "post_fee":{"cash_minor":cash,"marked_positions_minor":amounts,"nav_minor":nav,
            "notional_minor":gross,"fees_minor":fees,"slippage_minor":gross-marked}});
    Ok((book, ledger_proof(&proof, journal.len())))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plan_and_ineligible_sources_do_not_expose_a_target_or_a_book() {
        let plan = evaluate(None, None, None).unwrap();
        assert_eq!(plan["status"], "planned");
        assert!(evaluate(None, Some("thin"), None).is_err());
        assert!(evaluate(Some("gmv"), Some("custom"), None).is_err());
        for (case, reason) in [
            ("late_quote", "incomplete_panel"),
            ("missing_clock", "incomplete_panel"),
            ("expired", "use_outside_licensed_window"),
        ] {
            let out = evaluate(Some("mvo"), Some(case), None).unwrap();
            assert_eq!(out["reason"], reason);
            assert_eq!(out["admission"]["status"], "blocked");
            for key in ["basis", "book", "ledger", "result"] {
                assert!(out[key].is_null());
            }
        }
    }

    #[test]
    fn refuse_fabricated_depth_price_priority_or_lot_units() {
        let mut row = serde_json::from_str::<Value>(MARKET).unwrap()["rows"][0].clone();
        row["target_lots"] = json!(5);
        row["limit_minor"] = json!(101);
        let valid = json!({"instrument":row["instrument"],"normalized_quote":row["quote"],
            "fills":[{"price_minor":100,"quantity":20},{"price_minor":101,"quantity":30}]});
        check_match(&row, &valid, 10).unwrap();
        for (price, quantity) in [(100, 2), (100, 30), (101, 20), (99, 20)] {
            let mut wrong = valid.clone();
            wrong["fills"][0] = json!({"price_minor":price, "quantity":quantity});
            assert!(check_match(&row, &wrong, 10).is_err());
        }
        let mut wrong = valid.clone();
        wrong["normalized_quote"]["bid_size"] = json!(999);
        assert!(check_match(&row, &wrong, 10).is_err());
        row["limit_minor"] = json!(100);
        assert!(check_match(&row, &valid, 10).is_err());
    }
}
