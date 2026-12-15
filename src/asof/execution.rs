//! Shared synthetic fill policy and reconciliation against the pinned Qlib ledger.
use super::{select_panel, ObservationKey, Snapshot};
use crate::{fixed_python, policy};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(super) const EXACT: u64 = (1 << 53) - 1;
const WORKER: &str = concat!(
    "\"\"\"\n",
    include_str!("../../third_party/qlib/LICENSE"),
    "\"\"\"\n",
    include_str!("../../workers/qlib_cost/position.py"),
    "\n",
    include_str!("../../workers/qlib_cost/adapter.py"),
    "\n",
    "import json, sys\n",
    "job = json.load(sys.stdin)\n",
    "print(json.dumps(run_ledger(job['initial_cash'], job['fills']), allow_nan=False))\n"
);

#[derive(Clone, Copy)]
pub(super) enum Side {
    Buy,
    Sell,
}

pub(super) struct Fill {
    pub execution: Value,
    pub worker_fill: Value,
    pub cash_after: u64,
    pub selection_sha256: String,
}

pub(super) fn commission(notional: u64, fee_bps: u64, minimum_fee: u64) -> u64 {
    (((notional as u128 * fee_bps as u128 + 5000) / 10000) as u64).max(minimum_fee)
}

#[allow(clippy::too_many_arguments)]
pub(super) fn fill(
    quotes: &Snapshot,
    instrument: &str,
    side: Side,
    tick: u64,
    lot_size: u64,
    lots: u64,
    fee_bps: u64,
    minimum_fee: u64,
    cash: u64,
) -> Result<std::result::Result<Fill, Value>> {
    let (name, fields) = match side {
        Side::Buy => ("buy", ["ask_minor", "ask_lots"]),
        Side::Sell => ("sell", ["bid_minor", "bid_lots"]),
    };
    let keys = fields.map(|field| ObservationKey {
        instrument: instrument.to_owned(),
        field: field.to_owned(),
        period_end_utc_s: tick,
    });
    let selection = select_panel(&keys, tick, quotes)?;
    let Some(rows) = selection.panel else {
        let cells: Vec<_> = selection
            .decisions
            .into_iter()
            .filter(|row| row["reason"] != "selected")
            .collect();
        return Ok(Err(
            json!({"stage":name,"reason":"incomplete_panel","cells":cells}),
        ));
    };
    let digest = selection
        .panel_sha256
        .context("missing complete quote digest")?;
    let blocked = |reason: &str| {
        Ok(Err(
            json!({"stage":name,"reason":reason,"_selection_sha256":digest}),
        ))
    };
    let [price_row, capacity_row] = rows.as_slice() else {
        anyhow::bail!("incomplete quote selection")
    };
    let Some(price) = price_row.value.as_u64().filter(|p| (1..=EXACT).contains(p)) else {
        return blocked("invalid_price");
    };
    let Some(capacity) = capacity_row.value.as_u64() else {
        return blocked("invalid_capacity");
    };
    if capacity < lots {
        return blocked("insufficient_liquidity");
    }
    let quantity = lot_size
        .checked_mul(lots)
        .filter(|v| (1..=EXACT).contains(v))
        .context("invalid lot quantity")?;
    let Some(notional) = quantity.checked_mul(price).filter(|v| *v <= EXACT) else {
        return blocked("notional_out_of_range");
    };
    let fee = commission(notional, fee_bps, minimum_fee);
    let flow = match side {
        Side::Buy => -(notional as i128),
        Side::Sell => notional as i128,
    };
    let balance = cash as i128 + flow - fee as i128;
    if balance < 0 {
        return blocked("insufficient_cash");
    }
    if balance > EXACT as i128 {
        return blocked("cash_out_of_range");
    }
    let cash_after = balance as u64;
    Ok(Ok(Fill {
        worker_fill: json!({"instrument":instrument,"side":name,"quantity":quantity,"price":price,"fee":fee}),
        execution: json!({"instrument":instrument,"side":name,"execution_utc_s":tick,"price_minor":price,
            "available_lots":capacity,"filled_lots":lots,"quantity":quantity,"notional_minor":notional,"fee_minor":fee,"cash_after_minor":cash_after}),
        cash_after,
        selection_sha256: digest,
    }))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LedgerRow {
    cash: f64,
    positions: BTreeMap<String, f64>,
}

pub(super) fn check_ledger(
    ledger: &Value,
    expected: &[(u64, BTreeMap<String, u64>)],
) -> Result<()> {
    let rows: Vec<LedgerRow> =
        serde_json::from_value(ledger.clone()).context("invalid Qlib position ledger")?;
    ensure!(
        rows.len() == expected.len(),
        "incomplete Qlib position ledger"
    );
    for (i, (row, (cash, positions))) in rows.iter().zip(expected).enumerate() {
        ensure!(
            row.cash == *cash as f64,
            "Qlib cash disagrees with integer reference at fill {}",
            i + 1
        );
        ensure!(
            row.positions.len() == positions.len()
                && positions
                    .iter()
                    .all(|(id, qty)| row.positions.get(id) == Some(&(*qty as f64))),
            "Qlib holdings disagree with integer reference at fill {}",
            i + 1
        );
    }
    Ok(())
}

pub(super) fn verify_path(
    initial_cash: u64,
    worker_fills: &[Value],
    expected: &[(u64, BTreeMap<String, u64>)],
) -> Result<Value> {
    ensure!(
        worker_fills.len() == expected.len(),
        "missing expected fill state"
    );
    let bytes = serde_json::to_vec(&json!({"initial_cash":initial_cash,"fills":worker_fills}))?;
    let ledger = fixed_python::run(WORKER, &bytes)?;
    check_ledger(&ledger, expected)?;
    Ok(
        json!({"ledger":ledger,"input_sha256":policy::hash(&bytes),"worker_sha256":policy::hash(WORKER.as_bytes()),
        "engine":"qlib.backtest.position.Position.update_order","engine_commit":"8a165037314818e6d6b93dc165841e5582063a74"}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_correct_final_balance_cannot_hide_a_mismatched_intermediate_holding() {
        let reference = [
            (900, BTreeMap::from([("A".into(), 1)])),
            (700, BTreeMap::from([("A".into(), 1), ("B".into(), 2)])),
            (1000, BTreeMap::new()),
        ];
        let mut ledger = json!([
            {"cash":900,"positions":{"A":1}},
            {"cash":700,"positions":{"A":1,"B":2}},
            {"cash":1000,"positions":{}},
        ]);
        check_ledger(&ledger, &reference).unwrap();
        ledger[1]["positions"] = json!({"A":2,"B":1});
        assert!(check_ledger(&ledger, &reference).is_err());
        ledger.as_array_mut().unwrap().remove(1);
        assert!(check_ledger(&ledger, &reference).is_err());
    }
}
