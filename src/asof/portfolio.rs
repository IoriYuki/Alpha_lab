//! Synthetic, fixed-lot portfolio accounting across dated decision rosters.
pub mod optimizer;
mod settlement;

use super::{
    binary64, column,
    execution::{self, Side, EXACT},
    objects,
    universe::Roster,
    valid_id, validate_numeric_encoding, Named, Panel, SelectedObservation, Snapshot, MAX_TIME,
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

fn rank_targets(
    rows: Vec<SelectedObservation>,
    top_k: usize,
    period: usize,
    decision: u64,
) -> std::result::Result<Vec<String>, Value> {
    let mut ranked = Vec::with_capacity(rows.len());
    for row in rows {
        let Some(value) = binary64(&row.value) else {
            let mut failure = block("score", "unrepresentable_score", Some(period), decision);
            failure["instrument"] = json!(row.key.instrument);
            return Err(failure);
        };
        ranked.push((row.key.instrument, value));
    }
    if ranked.len() < top_k {
        return Err(block(
            "score",
            "insufficient_members",
            Some(period),
            decision,
        ));
    }
    ranked.sort_unstable_by(|(left_id, left_score), (right_id, right_score)| {
        right_score
            .partial_cmp(left_score)
            .expect("scores are finite")
            .then_with(|| left_id.cmp(right_id))
    });
    Ok(ranked.into_iter().take(top_k).map(|(id, _)| id).collect())
}

/// Pure expectations for checking an already archived fill. No worker, ledger
/// mutation or alternative execution policy is introduced by this read helper.
pub(crate) fn archived_fill_expectation(
    query_bytes: &[u8],
    quote_bytes: &[u8],
    instrument: &str,
    side: &str,
    tick: u64,
    cash: u64,
) -> Result<(Value, Value, u64)> {
    let Named(query): Named<Query> = serde_json::from_slice(query_bytes)?;
    query.validate(query.periods.len())?;
    ensure!(
        query.settlement_sha256.is_none(),
        "unsupported archived settlement"
    );
    let quotes = Snapshot::read_pinned(
        quote_bytes,
        &query.quote_snapshot_sha256,
        &query.quote_source_id,
    )?;
    let (side, fee) = match side {
        "buy" => (Side::Buy, query.buy_fee_bps),
        "sell" => (Side::Sell, query.sell_fee_bps),
        _ => anyhow::bail!("invalid archived side"),
    };
    let mut fill = execution::fill(
        &quotes,
        instrument,
        side,
        tick,
        query.lot_size,
        query.lots,
        fee,
        query.minimum_fee_minor,
        cash,
    )?
    .map_err(|_| anyhow::anyhow!("archived fill not supported by originals"))?;
    fill.execution["selection_sha256"] = json!(fill.selection_sha256);
    Ok((fill.execution, fill.worker_fill, fill.cash_after))
}

/// Reuse the original selector and ranking solely to validate archived targets.
pub(crate) fn archived_targets(
    query_bytes: &[u8],
    roster_bytes: &[u8],
    score_bytes: &[u8],
    index: usize,
) -> Result<Vec<String>> {
    let Named(query): Named<Query> = serde_json::from_slice(query_bytes)?;
    query.validate(query.periods.len())?;
    let period = query
        .periods
        .get(index)
        .context("invalid archived period")?;
    let roster = Roster::read_pinned(
        roster_bytes,
        &period.roster_sha256,
        &query.roster_source_id,
        &query.universe_id,
    )?;
    ensure!(
        roster.availability(period.decision_utc_s) == "eligible",
        "archived roster unavailable"
    );
    let scores = Snapshot::read_pinned(
        score_bytes,
        &query.score_snapshot_sha256,
        &query.score_source_id,
    )?;
    let selection = column(
        &roster.members,
        &query.score_field,
        period.score_period_end_utc_s,
        period.decision_utc_s,
        &scores,
    )?;
    rank_targets(
        selection.panel.context("archived scores unavailable")?,
        query.top_k,
        index + 1,
        period.decision_utc_s,
    )
    .map_err(|_| anyhow::anyhow!("archived targets unavailable"))
}

#[derive(Default)]
struct OrderTrace {
    rows: Vec<Value>,
    worker_fills: Vec<Value>,
    expected_ledger: Vec<(u64, BTreeMap<String, u64>)>,
}

fn ledger_proof(verified: &Value, fill_count: usize) -> Value {
    json!({
        "status": "verified", "fill_count": fill_count,
        "engine": verified["engine"], "engine_commit": verified["engine_commit"],
        "input_sha256": verified["input_sha256"], "worker_sha256": verified["worker_sha256"],
    })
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
    order_trace: Option<&'a mut OrderTrace>,
}

impl<'a> Portfolio<'a> {
    fn new(
        query: &'a Query,
        quotes: &'a Snapshot,
        quantity: u64,
        order_trace: Option<&'a mut OrderTrace>,
    ) -> Self {
        let max_fills = 2 * query.periods.len() * query.top_k;
        Self {
            query,
            quotes,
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
            order_trace,
        }
    }

    fn trade(
        &mut self,
        instrument: &str,
        side: Side,
        tick: u64,
        period: Option<usize>,
        market: Option<settlement::Acquisition>,
    ) -> Result<Option<Value>> {
        // Record only orders that actually enter the existing trading path.
        // Internal errors leave the outcome unset and propagate to the caller;
        // they never become a claimed fill or a synthetic trading rejection.
        let trace_index = self.order_trace.as_mut().map(|trace| {
            let index = trace.rows.len();
            trace.rows.push(json!({
                "period": period, "tick_utc_s": tick, "instrument": instrument,
                "side": if matches!(side, Side::Buy) { "buy" } else { "sell" },
                "execution": null, "failure": null,
            }));
            index
        });
        let outcome = self.trade_inner(instrument, side, tick, period, market);
        if let (Some(index), Some(trace), Ok(failure)) =
            (trace_index, self.order_trace.as_mut(), &outcome)
        {
            if let Some(failure) = failure {
                trace.rows[index]["failure"] = failure.clone();
            } else {
                trace.rows[index]["execution"] = self
                    .executions
                    .last()
                    .expect("successful trade appended execution")
                    .clone();
                trace.worker_fills.push(
                    self.worker_fills
                        .last()
                        .expect("successful trade appended worker fill")
                        .clone(),
                );
                trace.expected_ledger.push(
                    self.expected_ledger
                        .last()
                        .expect("successful trade appended expected ledger")
                        .clone(),
                );
            }
        }
        outcome
    }

    fn trade_inner(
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
    evaluate_impl(
        query_bytes,
        roster_bytes,
        score_bytes,
        quote_bytes,
        settlement_bytes,
        None,
    )
}

/// Synthetic audit only. A blocked receipt still contains no performance result;
/// any executed prefix is separately checked against the existing Qlib ledger.
/// Worker errors return Err, so callers cannot mistake a trace for verification.
pub(crate) fn evaluate_with_order_trace(
    query_bytes: &[u8],
    roster_bytes: &[Vec<u8>],
    score_bytes: &[u8],
    quote_bytes: &[u8],
    settlement_bytes: Option<&[u8]>,
) -> Result<(Value, Vec<Value>, Value)> {
    let mut trace = OrderTrace::default();
    let receipt = evaluate_impl(
        query_bytes,
        roster_bytes,
        score_bytes,
        quote_bytes,
        settlement_bytes,
        Some(&mut trace),
    )?;
    let fill_count = trace.worker_fills.len();
    let proof = if fill_count == 0 {
        json!({
            "status": "no_fills", "fill_count": 0,
            "engine": null, "engine_commit": null,
            "input_sha256": null, "worker_sha256": null,
        })
    } else if receipt["status"] == "computed" {
        // The normal path already ran verify_path. Do not execute it twice.
        ledger_proof(&receipt["result"], fill_count)
    } else {
        let initial_cash = receipt["bindings"]["initial_cash_minor"]
            .as_u64()
            .context("portfolio receipt is missing initial cash")?;
        let verified =
            execution::verify_path(initial_cash, &trace.worker_fills, &trace.expected_ledger)?;
        ledger_proof(&verified, fill_count)
    };
    Ok((receipt, trace.rows, proof))
}

fn evaluate_impl(
    query_bytes: &[u8],
    roster_bytes: &[Vec<u8>],
    score_bytes: &[u8],
    quote_bytes: &[u8],
    settlement_bytes: Option<&[u8]>,
    order_trace: Option<&mut OrderTrace>,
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

    let mut portfolio = Portfolio::new(&query, &quotes, quantity, order_trace);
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
        let targets = match rank_targets(rows, query.top_k, number, decision) {
            Ok(targets) => targets,
            Err(failure) => return Ok(blocked(receipt, failure)),
        };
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

#[cfg(test)]
mod trace_tests {
    use super::*;
    use crate::attempt_usage;

    const QUERY: &[u8] = include_bytes!("../../examples/research/portfolio/query.synthetic.json");
    const SCORES: &[u8] = include_bytes!("../../examples/research/portfolio/scores.synthetic.json");
    const QUOTES: &[u8] = include_bytes!("../../examples/research/portfolio/quotes.synthetic.json");
    const SETTLEMENT: &[u8] =
        include_bytes!("../../examples/research/portfolio/settlement.synthetic.json");

    fn rosters() -> Vec<Vec<u8>> {
        [
            include_bytes!("../../examples/research/portfolio/roster1.synthetic.json").as_slice(),
            include_bytes!("../../examples/research/portfolio/roster2.synthetic.json").as_slice(),
            include_bytes!("../../examples/research/portfolio/roster3.synthetic.json").as_slice(),
        ]
        .into_iter()
        .map(<[u8]>::to_vec)
        .collect()
    }

    fn illiquid(instrument: &str, field: &str, tick: u64) -> (Vec<u8>, Vec<u8>) {
        let mut quotes: Value = serde_json::from_slice(QUOTES).unwrap();
        let row = quotes["records"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|row| {
                row["key"]["instrument"] == instrument
                    && row["key"]["field"] == field
                    && row["key"]["period_end_utc_s"] == tick
            })
            .unwrap();
        row["value"] = json!(0);
        let quotes = serde_json::to_vec(&quotes).unwrap();
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["quote_snapshot_sha256"] = json!(policy::hash(&quotes));
        (serde_json::to_vec(&query).unwrap(), quotes)
    }

    #[test]
    fn computed_trace_preserves_receipt_and_reuses_one_verified_ledger() {
        let rosters = rosters();
        let legacy = evaluate(QUERY, &rosters, SCORES, QUOTES).unwrap();
        let (result, usage) = attempt_usage::measure(|| {
            evaluate_with_order_trace(QUERY, &rosters, SCORES, QUOTES, None)
        });
        let (receipt, trace, proof) = result.unwrap();
        assert_eq!(receipt, legacy);
        assert_eq!(usage["subprocesses"].as_array().unwrap().len(), 1);
        let executions = receipt["result"]["executions"].as_array().unwrap();
        assert_eq!(trace.len(), executions.len());
        assert_eq!(proof["fill_count"], trace.len());
        assert_eq!(proof["status"], "verified");
        for field in ["engine", "engine_commit", "input_sha256", "worker_sha256"] {
            assert_eq!(proof[field], receipt["result"][field]);
        }
        for (row, execution) in trace.iter().zip(executions) {
            assert_eq!(row["execution"], *execution);
            assert!(row["failure"].is_null());
            assert_eq!(row["period"], execution["period"]);
            assert_eq!(row["tick_utc_s"], execution["execution_utc_s"]);
            assert_eq!(row["instrument"], execution["instrument"]);
            assert_eq!(row["side"], execution["side"]);
        }
        assert!(trace.last().unwrap()["period"].is_null());
        assert_eq!(trace.last().unwrap()["tick_utc_s"], 600);
    }

    #[test]
    fn blocked_orders_verify_only_actual_prefix_including_before_liquidation() {
        for (instrument, field, tick, period) in [
            ("SYNTHETIC_B", "ask_lots", 310, json!(1)),
            ("SYNTHETIC_B", "bid_lots", 600, Value::Null),
        ] {
            let (query, quotes) = illiquid(instrument, field, tick);
            let rosters = rosters();
            let (legacy, legacy_usage) =
                attempt_usage::measure(|| evaluate(&query, &rosters, SCORES, &quotes));
            assert!(legacy_usage["subprocesses"].as_array().unwrap().is_empty());
            let (result, usage) = attempt_usage::measure(|| {
                evaluate_with_order_trace(&query, &rosters, SCORES, &quotes, None)
            });
            let (receipt, trace, proof) = result.unwrap();
            assert_eq!(receipt, legacy.unwrap());
            assert_eq!(receipt["status"], "blocked");
            assert!(receipt["result"].is_null());
            assert_eq!(usage["subprocesses"].as_array().unwrap().len(), 1);
            assert_eq!(proof["status"], "verified");
            assert_eq!(proof["fill_count"], trace.len() - 1);
            let last = trace.last().unwrap();
            assert_eq!(last["period"], period);
            assert_eq!(last["tick_utc_s"], tick);
            assert_eq!(last["instrument"], instrument);
            assert_eq!(last["failure"], receipt["block"]);
            assert!(last["execution"].is_null());
            assert_eq!(last["failure"]["reason"], "insufficient_liquidity");
            let fills: Vec<_> = trace[..trace.len() - 1]
                .iter()
                .map(|row| {
                    let execution = &row["execution"];
                    assert!(row["failure"].is_null());
                    json!({"instrument":execution["instrument"],"side":execution["side"],
                    "quantity":execution["quantity"],"price":execution["price_minor"],
                    "fee":execution["fee_minor"]})
                })
                .collect();
            let input = serde_json::to_vec(&json!({"initial_cash":2000,"fills":fills})).unwrap();
            assert_eq!(proof["input_sha256"], policy::hash(&input));
        }
    }

    #[test]
    fn no_fill_paths_do_not_invoke_a_worker_or_invent_an_order() {
        let (query, quotes) = illiquid("SYNTHETIC_A", "ask_lots", 310);
        let (result, usage) = attempt_usage::measure(|| {
            evaluate_with_order_trace(&query, &rosters(), SCORES, &quotes, None)
        });
        let (receipt, trace, proof) = result.unwrap();
        assert_eq!(trace.len(), 1);
        assert_eq!(trace[0]["failure"], receipt["block"]);
        assert!(usage["subprocesses"].as_array().unwrap().is_empty());
        assert_eq!(
            proof,
            json!({"status":"no_fills","fill_count":0,"engine":null,
            "engine_commit":null,"input_sha256":null,"worker_sha256":null})
        );
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["settlement_sha256"] = json!(policy::hash(SETTLEMENT));
        let (result, usage) = attempt_usage::measure(|| {
            evaluate_with_order_trace(
                &serde_json::to_vec(&query).unwrap(),
                &rosters(),
                SCORES,
                QUOTES,
                None,
            )
        });
        let (receipt, trace, empty_proof) = result.unwrap();
        assert_eq!(receipt["block"]["reason"], "settlement_document_missing");
        assert!(trace.is_empty());
        assert_eq!(empty_proof, proof);
        assert!(usage["subprocesses"].as_array().unwrap().is_empty());
    }

    #[test]
    fn settlement_rejection_keeps_original_failure_and_checks_earlier_fills() {
        let mut calendar: Value = serde_json::from_slice(SETTLEMENT).unwrap();
        calendar["days"] = json!([
            {"from_utc_s":250,"until_utc_s":650,"sessions":[
                {"open_utc_s":300,"close_utc_s":320},{"open_utc_s":400,"close_utc_s":420},
                {"open_utc_s":500,"close_utc_s":520},{"open_utc_s":600,"close_utc_s":620}]},
            {"from_utc_s":650,"until_utc_s":700,"sessions":[{"open_utc_s":650,"close_utc_s":680}]}
        ]);
        let calendar = serde_json::to_vec(&calendar).unwrap();
        let mut query: Value = serde_json::from_slice(QUERY).unwrap();
        query["settlement_sha256"] = json!(policy::hash(&calendar));
        let query = serde_json::to_vec(&query).unwrap();
        let legacy =
            evaluate_with_settlement(&query, &rosters(), SCORES, QUOTES, Some(&calendar)).unwrap();
        let (receipt, trace, proof) =
            evaluate_with_order_trace(&query, &rosters(), SCORES, QUOTES, Some(&calendar)).unwrap();
        assert_eq!(receipt, legacy);
        assert_eq!(trace.len(), 3);
        assert_eq!(proof["fill_count"], 2);
        assert_eq!(proof["status"], "verified");
        assert_eq!(trace[2]["failure"], receipt["block"]);
        assert_eq!(
            trace[2]["failure"]["reason"],
            "insufficient_sellable_quantity"
        );
        assert!(trace[0]["execution"]["acquisition"].is_object());
    }

    #[test]
    fn prefix_worker_failure_returns_error_in_an_isolated_process() {
        const CHILD: &str = "ALPHA_PORTFOLIO_TRACE_FAILURE_CHILD";
        if std::env::var_os(CHILD).is_some() {
            let (query, quotes) = illiquid("SYNTHETIC_B", "ask_lots", 310);
            assert!(evaluate(&query, &rosters(), SCORES, &quotes).is_ok());
            let (result, usage) = attempt_usage::measure(|| {
                evaluate_with_order_trace(&query, &rosters(), SCORES, &quotes, None)
            });
            assert!(result.is_err());
            assert_eq!(usage["subprocesses"].as_array().unwrap().len(), 1);
            // The fixed GNU timeout supervisor starts successfully, then
            // reports the unavailable python3 as its real exit status 127.
            assert_eq!(usage["subprocesses"][0]["state"], "exited");
            assert_eq!(usage["subprocesses"][0]["exit_code"], 127);
            return;
        }
        let directory = tempfile::tempdir().unwrap();
        let output = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "asof::portfolio::trace_tests::prefix_worker_failure_returns_error_in_an_isolated_process"])
            .env(CHILD, "1")
            .env("PATH", directory.path())
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
    }
}
