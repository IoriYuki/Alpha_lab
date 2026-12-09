# Synthetic cost replay using Qlib positions

`research-cost-replay` starts with cash, chooses one instrument using a complete
decision-time score panel and submits a fixed, synthetic buy and sell to Microsoft's
Qlib `Position.update_order`. Rust checks Qlib's cash and share balances after each
fill against a separate integer calculation. This is a diagnostic of accounting and
input selection. It does not estimate a strategy's expected return.

```sh
cargo build --release --locked
pit=examples/research/pit-ic
cost=examples/research/cost-replay
target/release/alpha-lab research-cost-replay \
  --roster "$pit/roster.synthetic.json" --scores "$pit/scores.synthetic.json" \
  --quotes "$cost/quotes.synthetic.json" < "$cost/query.synthetic.json"
```

Use the Python environment documented for the [fixed Qlib workers](QLIB_IC.md).
The command reads four local inputs and requires no database setup.

## Selection and fills

The [query](../examples/research/cost-replay/query.synthetic.json) binds the source names
and raw-byte hashes for the original roster, score snapshot and a separate execution
quote snapshot. The previous PIT example's roster and scores work unchanged. At the
decision time all initial members must have a visible score for the requested field
and period end. The largest score wins. Equal scores select the first instrument in
ASCII identifier order. A missing score blocks the cross-section. The strategy chooses
its instrument before examining quotes. It buys a fixed number of lots and later sells
the same quantity.

Decision, buy and sell times must increase strictly. The synthetic rule window is
half-open and must cover all three. Each execution requires an exact-time quote with
both publication and receipt by that instant. Buy uses `ask_minor` and `ask_lots`;
sell uses `bid_minor` and `bid_lots`. Prices are positive integer minor units per share.
Capacities are whole lots of the query's specified size. Insufficient capacity,
unavailable quotes or cash shortfalls block the whole replay. It never switches to
another security or reduces the order to manufacture a completed round trip.

For each fill, notional equals price times shares. The fee is the greater of the stated
minimum fee and the notional times the side-specific basis-point rate, rounded to the
nearest minor unit with half units rounded up. Amounts and quantities consumed by
Qlib are bounded to exact binary64 integer range. Rust checks the gross consideration,
fee, available cash and whole-position quantities using integer arithmetic.
Gross and net returns divide the corresponding round-trip P&L by **all starting cash**,
including cash left idle.

| Fixture stage | Notional (minor units) | Fee | Cash after fill | Shares |
| --- | ---: | ---: | ---: | ---: |
| Initial | — | — | 1,000,000 | 0 |
| Buy at 310 | 100,000 | 150 | 899,850 | 100 |
| Sell at 400 | 110,000 | 220 | 1,009,630 | 0 |

Gross account return is 1.000%. Fees total 370 minor units. Net account return is
0.963%. These independently derived values test the synthetic example only.

## Receipts and scope

`computed` includes the selected instrument, fees, fills, Qlib ledger, ending cash and
gross/net P&L. It requires the complete reconciliation. `blocked` returns the failing
stage and reason with a null result; no worker is called. Both receipts exit 0. A
malformed or mismatched source or worker/reconciliation failure exits 2. The receipt
binds the query, decision and quote selections, worker input and embedded worker code.
Historical availability and quoted capacity are assumptions of the supplied synthetic
sources. The fixture does not establish exchange rules, T+1 availability, delisting
payouts, the ability to fill a real order, or actual commissions and taxes. Multi-period
strategy performance and independent holdout evaluation remain separate.

[Pinned upstream methods and license](../third_party/qlib/COST_PROVENANCE.md)
