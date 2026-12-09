//! A dated, synthetic round trip selected using only the decision-time cross-section.
use super::{
    binary64, column,
    execution::{
        fill, verify_path,
        Side::{Buy, Sell},
        EXACT,
    },
    universe::Roster,
    valid_id, validate_numeric_encoding, Named, Panel, Snapshot, MAX_TIME,
};
use crate::{policy, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Query {
    schema_version: u8,
    mode: String,
    universe_id: String,
    roster_source_id: String,
    roster_sha256: String,
    score_source_id: String,
    score_snapshot_sha256: String,
    score_field: String,
    score_period_end_utc_s: u64,
    decision_utc_s: u64,
    quote_source_id: String,
    quote_snapshot_sha256: String,
    buy_utc_s: u64,
    sell_utc_s: u64,
    initial_cash_minor: u64,
    lot_size: u64,
    lots: u64,
    buy_fee_bps: u64,
    sell_fee_bps: u64,
    minimum_fee_minor: u64,
    rule_from_utc_s: u64,
    rule_until_utc_s: u64,
}

impl Query {
    fn validate(&self) -> Result<u64> {
        ensure!(
            self.schema_version == 1 && self.mode == "synthetic_cost_replay",
            "invalid cost replay version or mode"
        );
        ensure!(
            [
                &self.universe_id,
                &self.roster_source_id,
                &self.score_source_id,
                &self.score_field,
                &self.quote_source_id
            ]
            .into_iter()
            .all(|s| valid_id(s)),
            "invalid source, universe or score identifier"
        );
        ensure!(
            self.score_period_end_utc_s <= self.decision_utc_s
                && self.decision_utc_s < self.buy_utc_s
                && self.buy_utc_s < self.sell_utc_s
                && self.sell_utc_s <= MAX_TIME,
            "invalid execution interval"
        );
        ensure!(
            self.rule_from_utc_s < self.rule_until_utc_s && self.rule_until_utc_s <= MAX_TIME,
            "invalid rule interval"
        );
        ensure!(
            (1..=EXACT).contains(&self.initial_cash_minor)
                && self.minimum_fee_minor <= EXACT
                && self.buy_fee_bps <= 10000
                && self.sell_fee_bps <= 10000,
            "invalid cash or fee schedule"
        );
        self.lot_size
            .checked_mul(self.lots)
            .filter(|v| (1..=EXACT).contains(v))
            .context("invalid fixed lot quantity")
    }
}

fn blocked(mut receipt: Value, stage: &str, reason: &str) -> Value {
    receipt["block"] = json!({"stage":stage,"reason":reason});
    receipt
}

fn missing(mut receipt: Value, stage: &str, selection: Panel) -> Value {
    let cells: Vec<_> = selection
        .decisions
        .into_iter()
        .filter(|row| row["reason"] != "selected")
        .collect();
    receipt["block"] = json!({"stage":stage,"reason":"incomplete_panel","cells":cells});
    receipt
}

pub fn evaluate(
    query_bytes: &[u8],
    roster_bytes: &[u8],
    score_bytes: &[u8],
    quote_bytes: &[u8],
) -> Result<Value> {
    ensure!(query_bytes.len() <= 65_536, "cost replay query too large");
    let Named(q): Named<Query> =
        serde_json::from_slice(query_bytes).context("invalid cost replay query schema")?;
    let quantity = q.validate()?;
    let roster = Roster::read_pinned(
        roster_bytes,
        &q.roster_sha256,
        &q.roster_source_id,
        &q.universe_id,
    )?;
    let scores = Snapshot::read_pinned(score_bytes, &q.score_snapshot_sha256, &q.score_source_id)?;
    let quotes = Snapshot::read_pinned(quote_bytes, &q.quote_snapshot_sha256, &q.quote_source_id)?;
    validate_numeric_encoding(score_bytes)?;
    validate_numeric_encoding(quote_bytes)?;
    let mut receipt = json!({"schema_version":1,"scope":"synthetic_cost_replay","policy_version":"synthetic-fixed-lots-top1-v1",
        "query_sha256":policy::hash(query_bytes),"bindings":q,"selection_sha256":{},
        "status":"blocked","block":null,"result":null,"synthetic_only":true,"research_validated":false,
        "deployment_permitted":false,"provenance":PROVENANCE});
    if q.rule_from_utc_s > q.decision_utc_s || q.sell_utc_s >= q.rule_until_utc_s {
        return Ok(blocked(receipt, "rules", "outside_rule_window"));
    }
    let roster_status = roster.availability(q.decision_utc_s);
    if roster_status != "eligible" {
        return Ok(blocked(receipt, "roster", roster_status));
    }
    let selection = column(
        &roster.members,
        &q.score_field,
        q.score_period_end_utc_s,
        q.decision_utc_s,
        &scores,
    )?;
    let Some(rows) = selection.panel else {
        return Ok(missing(receipt, "score", selection));
    };
    receipt["selection_sha256"]["score"] = json!(selection.panel_sha256);
    let mut best = None;
    // The initial roster is sorted by identifier. A tie keeps the first instrument.
    for row in &rows {
        let Some(value) = binary64(&row.value) else {
            return Ok(blocked(receipt, "score", "unrepresentable_score"));
        };
        if best.is_none_or(|(_, prev)| value > prev) {
            best = Some((&row.key.instrument, value));
        }
    }
    let (instrument, score) = best.context("empty selected roster")?;
    let mut cash = q.initial_cash_minor;
    let mut expected = Vec::with_capacity(2);
    let mut fills = Vec::with_capacity(2);
    let mut executions = Vec::with_capacity(2);
    let mut fees = [0; 2];
    let mut notionals = [0; 2];
    let legs = [
        ("buy", Buy, q.buy_utc_s, q.buy_fee_bps),
        ("sell", Sell, q.sell_utc_s, q.sell_fee_bps),
    ];
    for (index, (stage, side, tick, bps)) in legs.into_iter().enumerate() {
        let filled = match fill(
            &quotes,
            instrument,
            side,
            tick,
            q.lot_size,
            q.lots,
            bps,
            q.minimum_fee_minor,
            cash,
        )? {
            Ok(filled) => filled,
            Err(mut block) => {
                if let Some(digest) = block
                    .as_object_mut()
                    .context("invalid execution block")?
                    .remove("_selection_sha256")
                {
                    receipt["selection_sha256"][stage] = digest;
                }
                receipt["block"] = block;
                return Ok(receipt);
            }
        };
        receipt["selection_sha256"][stage] = json!(filled.selection_sha256);
        fees[index] = filled.execution["fee_minor"]
            .as_u64()
            .context("invalid execution fee")?;
        notionals[index] = filled.execution["notional_minor"]
            .as_u64()
            .context("invalid execution notional")?;
        cash = filled.cash_after;
        let positions = if index == 0 {
            BTreeMap::from([(instrument.to_string(), quantity)])
        } else {
            BTreeMap::new()
        };
        expected.push((cash, positions));
        fills.push(filled.worker_fill);
        executions.push(filled.execution);
    }
    let verified = verify_path(q.initial_cash_minor, &fills, &expected)?;
    let job = json!({"initial_cash":q.initial_cash_minor,"fills":fills});
    let gross = notionals[1] as i64 - notionals[0] as i64;
    let net = cash as i64 - q.initial_cash_minor as i64;
    receipt["status"] = json!("computed");
    receipt["result"] = json!({"instrument":instrument,"decision_score":score,"universe_members":roster.members.len(),
        "quantity":quantity,"buy_fee_minor":fees[0],"sell_fee_minor":fees[1],
        "ending_cash_minor":cash,"gross_pnl_minor":gross,"net_pnl_minor":net,
        "gross_return":gross as f64/q.initial_cash_minor as f64,"net_return":net as f64/q.initial_cash_minor as f64,
        "executions":executions,
        "ledger":verified["ledger"],"ledger_verified":true,"worker_input":job,"input_sha256":verified["input_sha256"],"worker_sha256":verified["worker_sha256"],
        "engine":verified["engine"],"engine_commit":verified["engine_commit"]});
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::super::execution::check_ledger;
    use super::*;

    #[test]
    fn execution_receipt_matches_fills_and_ledger() {
        let receipt = evaluate(
            include_bytes!("../../examples/research/cost-replay/query.synthetic.json"),
            include_bytes!("../../examples/research/pit-ic/roster.synthetic.json"),
            include_bytes!("../../examples/research/pit-ic/scores.synthetic.json"),
            include_bytes!("../../examples/research/cost-replay/quotes.synthetic.json"),
        )
        .unwrap();
        assert_eq!(receipt["status"], "computed");
        let result = &receipt["result"];
        let instrument = "SYNTHETIC_C_DELISTED_AFTER_300";
        assert_eq!(
            result["executions"],
            json!([
                {
                    "instrument": instrument,
                    "side": "buy",
                    "execution_utc_s": 310,
                    "price_minor": 1000,
                    "available_lots": 1,
                    "filled_lots": 1,
                    "quantity": 100,
                    "notional_minor": 100000,
                    "fee_minor": 150,
                    "cash_after_minor": 899850,
                },
                {
                    "instrument": instrument,
                    "side": "sell",
                    "execution_utc_s": 400,
                    "price_minor": 1100,
                    "available_lots": 1,
                    "filled_lots": 1,
                    "quantity": 100,
                    "notional_minor": 110000,
                    "fee_minor": 220,
                    "cash_after_minor": 1009630,
                }
            ]),
        );
        let executions = result["executions"].as_array().unwrap();
        let ledger = result["ledger"].as_array().unwrap();
        assert_eq!(ledger.len(), executions.len());
        assert_eq!(result["ledger_verified"], true);
        assert_eq!(
            result["worker_input"],
            json!({
                "initial_cash": 1000000,
                "fills": executions.iter().map(|execution| {
                    json!({
                        "instrument": execution["instrument"],
                        "side": execution["side"],
                        "quantity": execution["quantity"],
                        "price": execution["price_minor"],
                        "fee": execution["fee_minor"],
                    })
                }).collect::<Vec<_>>(),
            }),
        );
        for (execution, ledger_row) in executions.iter().zip(ledger) {
            assert_eq!(
                execution["cash_after_minor"].as_f64(),
                ledger_row["cash"].as_f64(),
            );
        }
        assert_eq!(
            executions[0]["quantity"].as_f64(),
            ledger[0]["positions"][instrument].as_f64(),
        );
        assert_eq!(ledger[1]["positions"], json!({}));
    }

    #[test]
    fn mismatched_engine_ledger_fails_verification() {
        let ledger = json!([{"cash":900,"positions":{"X":1}},{"cash":1000,"positions":{}}]);
        let expected = [
            (900, BTreeMap::from([("X".to_owned(), 1)])),
            (1000, BTreeMap::new()),
        ];
        assert!(check_ledger(&ledger, &expected).is_ok());
        let mut wrong_quantity = expected.clone();
        wrong_quantity[0].1.insert("X".to_owned(), 2);
        assert!(check_ledger(&ledger, &wrong_quantity).is_err());
        let mut wrong_cash = expected.clone();
        wrong_cash[1].0 = 1001;
        assert!(check_ledger(&ledger, &wrong_cash).is_err());
        assert!(check_ledger(
            &json!([{"cash":900,"positions":{"X":1}},{"cash":1000,"positions":{"X":1}}]),
            &expected,
        )
        .is_err());
    }

    #[test]
    fn blocked_quote_receipts_preserve_digests_without_internal_fields() {
        let instrument = "SYNTHETIC_C_DELISTED_AFTER_300";
        for (stage, fields, tick) in [
            ("buy", ["ask_minor", "ask_lots"], 310),
            ("sell", ["bid_minor", "bid_lots"], 400),
        ] {
            for complete in [true, false] {
                let mut quotes: Value = serde_json::from_slice(include_bytes!(
                    "../../examples/research/cost-replay/quotes.synthetic.json"
                ))
                .unwrap();
                let records = quotes["records"].as_array_mut().unwrap();
                let price_index = records
                    .iter()
                    .position(|row| {
                        row["key"]["instrument"] == instrument && row["key"]["field"] == fields[0]
                    })
                    .unwrap();
                let expected_digest = if complete {
                    records[price_index]["value"] = json!(0);
                    let panel: Vec<_> = fields
                        .iter()
                        .map(|field| {
                            let mut row = records
                                .iter()
                                .find(|row| {
                                    row["key"]["instrument"] == instrument
                                        && row["key"]["field"] == *field
                                })
                                .unwrap()
                                .clone();
                            row.as_object_mut().unwrap().remove("state");
                            row
                        })
                        .collect();
                    Some(policy::digest(&json!(panel)))
                } else {
                    records.remove(price_index);
                    None
                };
                let quote_bytes = serde_json::to_vec(&quotes).unwrap();
                let mut query: Value = serde_json::from_slice(include_bytes!(
                    "../../examples/research/cost-replay/query.synthetic.json"
                ))
                .unwrap();
                query["quote_snapshot_sha256"] = json!(policy::hash(&quote_bytes));
                let receipt = evaluate(
                    &serde_json::to_vec(&query).unwrap(),
                    include_bytes!("../../examples/research/pit-ic/roster.synthetic.json"),
                    include_bytes!("../../examples/research/pit-ic/scores.synthetic.json"),
                    &quote_bytes,
                )
                .unwrap();
                assert_eq!(receipt["status"], "blocked");
                assert!(receipt["result"].is_null());
                assert!(receipt["selection_sha256"].get("score").is_some());
                if let Some(digest) = expected_digest {
                    assert_eq!(receipt["selection_sha256"][stage], digest);
                    assert_eq!(
                        receipt["block"],
                        json!({"stage":stage,"reason":"invalid_price"})
                    );
                } else {
                    assert!(receipt["selection_sha256"].get(stage).is_none());
                    assert_eq!(
                        receipt["block"],
                        json!({"stage":stage,"reason":"incomplete_panel","cells":[{
                            "key":{"instrument":instrument,"field":fields[0],"period_end_utc_s":tick},
                            "reason":"no_visible_revision"
                        }]})
                    );
                }
                if stage == "sell" {
                    assert!(receipt["selection_sha256"].get("buy").is_some());
                }
            }
        }
    }
}
