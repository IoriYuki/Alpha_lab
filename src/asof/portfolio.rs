//! Synthetic, fixed-lot portfolio accounting across dated decision rosters.
mod settlement;

use super::{
    binary64, column,
    execution::{self, Side, EXACT},
    objects,
    universe::Roster,
    valid_id, validate_numeric_encoding, Named, Panel, Snapshot, MAX_TIME,
};
use crate::{fixed_python::MAX_INPUT_BYTES, policy, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const MAX_PERIODS: usize = 8;
const MAX_TOP_K: usize = 4;
const MODE: &str = "synthetic_portfolio_replay";

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Period {
    roster_sha256: String,
    score_period_end_utc_s: u64,
    decision_utc_s: u64,
    execution_utc_s: u64,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Query {
    schema_version: u8,
    mode: String,
    universe_id: String,
    roster_source_id: String,
    score_source_id: String,
    score_snapshot_sha256: String,
    score_field: String,
    quote_source_id: String,
    quote_snapshot_sha256: String,
    top_k: usize,
    #[serde(deserialize_with = "objects")]
    periods: Vec<Period>,
    liquidation_utc_s: u64,
    initial_cash_minor: u64,
    lot_size: u64,
    lots: u64,
    buy_fee_bps: u64,
    sell_fee_bps: u64,
    minimum_fee_minor: u64,
    rule_from_utc_s: u64,
    rule_until_utc_s: u64,
    #[serde(
        default,
        deserialize_with = "present_digest",
        skip_serializing_if = "Option::is_none"
    )]
    settlement_sha256: Option<String>,
}

fn present_digest<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<String>, D::Error> {
    String::deserialize(d).map(Some)
}

impl Query {
    fn validate(&self, roster_count: usize) -> Result<u64> {
        ensure!(
            self.schema_version == 1 && self.mode == MODE,
            "invalid portfolio replay version or mode"
        );
        ensure!(
            [
                &self.universe_id,
                &self.roster_source_id,
                &self.score_source_id,
                &self.score_field,
                &self.quote_source_id,
            ]
            .into_iter()
            .all(|id| valid_id(id)),
            "invalid source, universe or score identifier"
        );
        ensure!(
            (1..=MAX_TOP_K).contains(&self.top_k)
                && (1..=MAX_PERIODS).contains(&self.periods.len())
                && self.periods.len() == roster_count,
            "invalid top_k, period count or roster count"
        );
        ensure!(
            self.liquidation_utc_s <= MAX_TIME
                && self.periods.iter().all(|period| {
                    period.score_period_end_utc_s <= period.decision_utc_s
                        && period.decision_utc_s < period.execution_utc_s
                        && period.execution_utc_s < self.liquidation_utc_s
                })
                && self
                    .periods
                    .windows(2)
                    .all(|periods| { periods[0].execution_utc_s < periods[1].decision_utc_s }),
            "invalid portfolio decision, execution or liquidation interval"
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
            .filter(|quantity| (1..=EXACT).contains(quantity))
            .context("invalid fixed lot quantity")
    }
}

fn block(stage: &str, reason: &str, period: Option<usize>, tick: u64) -> Value {
    json!({"stage": stage, "reason": reason, "period": period, "tick_utc_s": tick})
}

fn incomplete(stage: &str, period: usize, tick: u64, selection: Panel) -> Value {
    let cells: Vec<_> = selection
        .decisions
        .into_iter()
        .filter(|cell| cell["reason"] != "selected")
        .collect();
    let mut failure = block(stage, "incomplete_panel", Some(period), tick);
    failure["cells"] = json!(cells);
    failure
}

fn blocked(mut receipt: Value, failure: Value) -> Value {
    receipt["block"] = failure;
    receipt
}

struct Portfolio<'a> {
    query: &'a Query,
    quotes: &'a Snapshot,
    quantity: u64,
    cash: u64,
    positions: BTreeMap<String, u64>,
    acquisitions: BTreeMap<String, settlement::Acquisition>,
    total_fees: u64,
    peak_nav: u64,
    max_drawdown: f64,
    executions: Vec<Value>,
    worker_fills: Vec<Value>,
    expected_ledger: Vec<(u64, BTreeMap<String, u64>)>,
}

impl Portfolio<'_> {
    fn trade(
        &mut self,
        instrument: &str,
        side: Side,
        tick: u64,
        period: Option<usize>,
        market: Option<settlement::Acquisition>,
    ) -> Result<Option<Value>> {
        let buy = matches!(side, Side::Buy);
        let (direction, fee_bps) = if buy {
            ("buy", self.query.buy_fee_bps)
        } else {
            ("sell", self.query.sell_fee_bps)
        };
        let stage = if period.is_some() {
            direction
        } else {
            "liquidation"
        };
        let (acquisition, sale_check) = match (market, buy) {
            (Some(market), false) => {
                let acquired = *self
                    .acquisitions
                    .get(instrument)
                    .context("missing acquisition for held synthetic position")?;
                let held = self.positions.get(instrument).copied().unwrap_or(0);
                let sale = acquired.sellability(market, held, tick);
                if sale.sellable_quantity < self.quantity {
                    let mut failure = block(stage, "insufficient_sellable_quantity", period, tick);
                    failure["instrument"] = json!(instrument);
                    failure["required_quantity"] = json!(self.quantity);
                    failure["sellable_quantity"] = json!(sale.sellable_quantity);
                    failure["acquisition"] = json!(acquired);
                    failure["sellability"] = json!(sale);
                    return Ok(Some(failure));
                }
                (Some(acquired), Some(sale))
            }
            (market, _) => (market, None),
        };
        let fill = execution::fill(
            self.quotes,
            instrument,
            side,
            tick,
            self.query.lot_size,
            self.query.lots,
            fee_bps,
            self.query.minimum_fee_minor,
            self.cash,
        )?;
        let mut fill = match fill {
            Ok(fill) => fill,
            Err(mut failure) => {
                let fields = failure
                    .as_object_mut()
                    .context("invalid execution failure")?;
                if let Some(digest) = fields.remove("_selection_sha256") {
                    fields.insert("selection_sha256".to_owned(), digest);
                }
                failure["stage"] = json!(stage);
                failure["period"] = json!(period);
                failure["tick_utc_s"] = json!(tick);
                failure["instrument"] = json!(instrument);
                return Ok(Some(failure));
            }
        };
        let fee = fill.execution["fee_minor"]
            .as_u64()
            .context("execution receipt is missing its fee")?;
        let Some(total_fees) = self.total_fees.checked_add(fee).filter(|v| *v <= EXACT) else {
            let mut failure = block(stage, "fees_out_of_range", period, tick);
            failure["instrument"] = json!(instrument);
            return Ok(Some(failure));
        };
        self.total_fees = total_fees;
        self.cash = fill.cash_after;
        if buy {
            self.positions.insert(instrument.to_owned(), self.quantity);
            if let Some(acquired) = acquisition {
                self.acquisitions.insert(instrument.to_owned(), acquired);
            }
        } else {
            self.positions.remove(instrument);
            self.acquisitions.remove(instrument);
        }
        fill.execution["period"] = json!(period);
        fill.execution["selection_sha256"] = json!(fill.selection_sha256);
        if let Some(acquired) = acquisition {
            fill.execution["acquisition"] = json!(acquired);
        }
        if let Some(sale) = sale_check {
            fill.execution["sellability"] = json!(sale);
        }
        self.executions.push(fill.execution);
        self.worker_fills.push(fill.worker_fill);
        self.expected_ledger
            .push((self.cash, self.positions.clone()));
        Ok(None)
    }

    fn mark_drawdown(&mut self, nav: u64) -> f64 {
        self.peak_nav = self.peak_nav.max(nav);
        let drawdown = (self.peak_nav - nav) as f64 / self.peak_nav as f64;
        self.max_drawdown = self.max_drawdown.max(drawdown);
        drawdown
    }
}

pub fn evaluate(
    query_bytes: &[u8],
    roster_bytes: &[Vec<u8>],
    score_bytes: &[u8],
    quote_bytes: &[u8],
) -> Result<Value> {
    evaluate_with_settlement(query_bytes, roster_bytes, score_bytes, quote_bytes, None)
}

/// The optional document must match a digest in the original query bytes.
pub fn evaluate_with_settlement(
    query_bytes: &[u8],
    roster_bytes: &[Vec<u8>],
    score_bytes: &[u8],
    quote_bytes: &[u8],
    settlement_bytes: Option<&[u8]>,
) -> Result<Value> {
    ensure!(
        query_bytes.len() <= 65_536,
        "portfolio replay query too large"
    );
    let Named(query): Named<Query> =
        serde_json::from_slice(query_bytes).context("invalid portfolio replay query schema")?;
    let quantity = query.validate(roster_bytes.len())?;
    ensure!(
        settlement_bytes.is_none() || query.settlement_sha256.is_some(),
        "settlement document needs a digest in the query"
    );
    if let Some(digest) = &query.settlement_sha256 {
        ensure!(
            digest.len() == 64
                && digest
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
            "invalid settlement SHA-256"
        );
    }
    let calendar = query
        .settlement_sha256
        .as_deref()
        .zip(settlement_bytes)
        .map(|(digest, bytes)| settlement::Calendar::read_pinned(bytes, digest, &query.universe_id))
        .transpose()?;
    let rosters = query
        .periods
        .iter()
        .zip(roster_bytes)
        .map(|(period, bytes)| {
            Roster::read_pinned(
                bytes,
                &period.roster_sha256,
                &query.roster_source_id,
                &query.universe_id,
            )
        })
        .collect::<Result<Vec<_>>>()?;
    let scores = Snapshot::read_pinned(
        score_bytes,
        &query.score_snapshot_sha256,
        &query.score_source_id,
    )?;
    let quotes = Snapshot::read_pinned(
        quote_bytes,
        &query.quote_snapshot_sha256,
        &query.quote_source_id,
    )?;
    validate_numeric_encoding(score_bytes)?;
    validate_numeric_encoding(quote_bytes)?;

    let mut receipt = json!({
        "schema_version": 1,
        "scope": MODE,
        "policy_version": "synthetic-fixed-lots-top-k-v1",
        "query_sha256": policy::hash(query_bytes),
        "bindings": query,
        "selection_sha256": null,
        "status": "blocked",
        "block": null,
        "result": null,
        "synthetic_only": true,
        "research_validated": false,
        "deployment_permitted": false,
        "provenance": PROVENANCE,
    });
    let first_decision = query.periods[0].decision_utc_s;
    if let Some(digest) = &query.settlement_sha256 {
        receipt["policy_version"] = json!("synthetic-fixed-lots-top-k-settlement-v1");
        receipt["settlement"] = json!({
            "sha256": digest, "source_id": calendar.as_ref().map(|value| &value.source_id),
            "transition_policy": "stricter_of_acquisition_and_sale_rule"
        });
        if calendar.is_none() {
            return Ok(blocked(
                receipt,
                block(
                    "settlement",
                    "settlement_document_missing",
                    Some(1),
                    first_decision,
                ),
            ));
        }
    }
    if first_decision < query.rule_from_utc_s {
        return Ok(blocked(
            receipt,
            block("rules", "outside_rule_window", Some(1), first_decision),
        ));
    }
    if query.liquidation_utc_s >= query.rule_until_utc_s {
        return Ok(blocked(
            receipt,
            block(
                "rules",
                "outside_rule_window",
                None,
                query.liquidation_utc_s,
            ),
        ));
    }

    let max_fills = 2 * query.periods.len() * query.top_k;
    let mut portfolio = Portfolio {
        query: &query,
        quotes: &quotes,
        quantity,
        cash: query.initial_cash_minor,
        positions: BTreeMap::new(),
        acquisitions: BTreeMap::new(),
        total_fees: 0,
        peak_nav: query.initial_cash_minor,
        max_drawdown: 0.0,
        executions: Vec::with_capacity(max_fills),
        worker_fills: Vec::with_capacity(max_fills),
        expected_ledger: Vec::with_capacity(max_fills),
    };
    let mut periods = Vec::with_capacity(query.periods.len());
    let mut selection_hashes = Vec::with_capacity(query.periods.len());
    for (index, (period, roster)) in query.periods.iter().zip(rosters).enumerate() {
        let number = index + 1;
        let decision = period.decision_utc_s;
        let tick = period.execution_utc_s;
        let market = match calendar
            .as_ref()
            .map(|value| value.acquisition_at(tick))
            .transpose()
        {
            Ok(market) => market,
            Err(reason) => {
                return Ok(blocked(
                    receipt,
                    block("settlement", reason, Some(number), tick),
                ))
            }
        };
        let roster_status = roster.availability(decision);
        if roster_status != "eligible" {
            return Ok(blocked(
                receipt,
                block("roster", roster_status, Some(number), decision),
            ));
        }
        let score = column(
            &roster.members,
            &query.score_field,
            period.score_period_end_utc_s,
            decision,
            &scores,
        )?;
        let Some(rows) = score.panel else {
            return Ok(blocked(
                receipt,
                incomplete("score", number, decision, score),
            ));
        };
        let mut ranked = Vec::with_capacity(rows.len());
        for row in rows {
            let Some(value) = binary64(&row.value) else {
                let mut failure = block("score", "unrepresentable_score", Some(number), decision);
                failure["instrument"] = json!(row.key.instrument);
                return Ok(blocked(receipt, failure));
            };
            ranked.push((row.key.instrument, value));
        }
        if ranked.len() < query.top_k {
            return Ok(blocked(
                receipt,
                block("score", "insufficient_members", Some(number), decision),
            ));
        }
        ranked.sort_unstable_by(|(left_id, left_score), (right_id, right_score)| {
            right_score
                .partial_cmp(left_score)
                .expect("scores are finite")
                .then_with(|| left_id.cmp(right_id))
        });
        let targets: Vec<_> = ranked
            .into_iter()
            .take(query.top_k)
            .map(|(id, _)| id)
            .collect();
        let target_set: BTreeSet<_> = targets.iter().map(String::as_str).collect();
        let exits: Vec<_> = portfolio
            .positions
            .keys()
            .filter(|instrument| !target_set.contains(instrument.as_str()))
            .cloned()
            .collect();
        let fees_before = portfolio.total_fees;
        for instrument in exits {
            if let Some(failure) =
                portfolio.trade(&instrument, Side::Sell, tick, Some(number), market)?
            {
                return Ok(blocked(receipt, failure));
            }
        }
        for instrument in target_set {
            if portfolio.positions.contains_key(instrument) {
                continue;
            }
            if let Some(failure) =
                portfolio.trade(instrument, Side::Buy, tick, Some(number), market)?
            {
                return Ok(blocked(receipt, failure));
            }
        }

        let positions: Vec<_> = portfolio.positions.keys().cloned().collect();
        let mark = column(&positions, "mark_minor", tick, tick, &quotes)?;
        let Some(rows) = mark.panel else {
            return Ok(blocked(receipt, incomplete("mark", number, tick, mark)));
        };
        let mut nav = portfolio.cash;
        let mut valuations = Vec::with_capacity(rows.len());
        for row in rows {
            let Some(price) = row
                .value
                .as_u64()
                .filter(|price| (1..=EXACT).contains(price))
            else {
                let mut failure = block("mark", "invalid_mark", Some(number), tick);
                failure["instrument"] = json!(row.key.instrument);
                return Ok(blocked(receipt, failure));
            };
            let &held = portfolio
                .positions
                .get(&row.key.instrument)
                .context("selected mark has no corresponding position")?;
            let market_value = u128::from(held) * u128::from(price);
            let marked_nav = u128::from(nav) + market_value;
            if marked_nav > u128::from(EXACT) {
                let mut failure = block("mark", "nav_out_of_range", Some(number), tick);
                failure["instrument"] = json!(row.key.instrument);
                return Ok(blocked(receipt, failure));
            }
            nav = marked_nav as u64;
            valuations.push(json!({
                "instrument": row.key.instrument,
                "quantity": held,
                "mark_minor": price,
                "market_value_minor": market_value as u64,
                "revision": row.revision,
                "published_at_utc_s": row.published_at_utc_s,
                "received_at_utc_s": row.received_at_utc_s,
            }));
        }
        let drawdown = portfolio.mark_drawdown(nav);
        selection_hashes.push(json!({"score": score.panel_sha256, "mark": mark.panel_sha256}));
        periods.push(json!({
            "decision_utc_s": decision,
            "execution_utc_s": tick,
            "targets": targets,
            "positions": portfolio.positions,
            "cash_minor": portfolio.cash,
            "nav_minor": nav,
            "fee_minor": portfolio.total_fees - fees_before,
            "valuations": valuations,
            "drawdown": drawdown,
        }));
    }

    let liquidation = query.liquidation_utc_s;
    let market = match calendar
        .as_ref()
        .map(|value| value.acquisition_at(liquidation))
        .transpose()
    {
        Ok(market) => market,
        Err(reason) => {
            return Ok(blocked(
                receipt,
                block("settlement", reason, None, liquidation),
            ))
        }
    };
    let exits: Vec<_> = portfolio.positions.keys().cloned().collect();
    for instrument in exits {
        if let Some(failure) =
            portfolio.trade(&instrument, Side::Sell, liquidation, None, market)?
        {
            return Ok(blocked(receipt, failure));
        }
    }
    portfolio.mark_drawdown(portfolio.cash);
    let net_pnl = portfolio.cash as i64 - query.initial_cash_minor as i64;
    let gross_pnl = net_pnl + portfolio.total_fees as i64;
    if gross_pnl.unsigned_abs() > EXACT {
        return Ok(blocked(
            receipt,
            block("accounting", "gross_pnl_out_of_range", None, liquidation),
        ));
    }
    let worker_input = json!({
        "initial_cash": query.initial_cash_minor,
        "fills": portfolio.worker_fills,
    });
    if serde_json::to_vec(&worker_input)?.len() > MAX_INPUT_BYTES {
        return Ok(blocked(
            receipt,
            block("worker", "input_too_large", None, liquidation),
        ));
    }
    let mut result = execution::verify_path(
        query.initial_cash_minor,
        &portfolio.worker_fills,
        &portfolio.expected_ledger,
    )?;
    result["periods"] = json!(periods);
    result["executions"] = json!(portfolio.executions);
    result["ending_cash_minor"] = json!(portfolio.cash);
    result["total_fees_minor"] = json!(portfolio.total_fees);
    result["gross_pnl_minor"] = json!(gross_pnl);
    result["net_pnl_minor"] = json!(net_pnl);
    result["gross_return"] = json!(gross_pnl as f64 / query.initial_cash_minor as f64);
    result["net_return"] = json!(net_pnl as f64 / query.initial_cash_minor as f64);
    result["max_drawdown"] = json!(portfolio.max_drawdown);
    result["worker_input"] = worker_input;
    result["ledger_verified"] = json!(true);
    receipt["selection_sha256"] = json!({"periods": selection_hashes});
    receipt["status"] = json!("computed");
    receipt["result"] = result;
    Ok(receipt)
}
