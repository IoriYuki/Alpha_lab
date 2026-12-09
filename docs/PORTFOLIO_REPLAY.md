# Multi-period synthetic portfolio replay

Run a fixed-lot, long-only portfolio through multiple decision times using the existing
Qlib position worker. One account holds cash and shares throughout the replay. Each
decision has its own point-in-time roster.

```sh
cargo build --release --locked
p=examples/research/portfolio
target/release/alpha-lab research-portfolio-replay \
  --roster "$p/roster1.synthetic.json" --roster "$p/roster2.synthetic.json" \
  --roster "$p/roster3.synthetic.json" --scores "$p/scores.synthetic.json" \
  --quotes "$p/quotes.synthetic.json" < "$p/query.synthetic.json"
```

Use the same Linux/Python installation as the [cost replay](COST_REPLAY.md). The command
runs locally with synthetic files and returns its receipt on stdout.

## Rebalancing

In the [query](../examples/research/portfolio/query.synthetic.json), specify 1–8 ordered
periods and 1–4 target holdings. Pass one roster file for each period in the same order.
Each period binds the original roster bytes by SHA-256. The score and quote snapshots
are also bound by source and SHA-256. Decision and execution times increase strictly
across periods. Final liquidation occurs after the last execution. The synthetic fee
and lot policy applies to the entire run.

At each decision, the engine checks availability of the entire roster and each required
score using both publication and receipt clocks. It ranks by descending score and uses
ascending instrument ID to break ties. Each selected instrument is assigned the same
fixed number of lots. This produces different monetary weights when prices differ.
At execution, the engine sells departing holdings before buying new names. A holding
that remains selected generates no fill and incurs no new commission. A security
removed from the roster still needs a dated sell quote if the account owns it.

Orders use exact-time ask/bid prices and side-specific available lots. Each fill must
respect the cash limit including its fee. At each period end, each remaining holding
needs its own exact-time positive `mark_minor` for valuation, including holdings that
never traded that period. Source gaps, insufficient liquidity and insufficient cash
block the replay. A blocked path has no partial performance result.

## Cash, NAV and drawdown

Cash and amounts are integers in synthetic minor currency units. At each period end,
NAV is the remaining cash plus the sum of shares times their marks. Final liquidation
requires a bid and sufficient capacity for every holding. Net P&L is final cash less
initial cash. Gross P&L adds back the explicit fees on the same fills. Both returns use
all initial capital. Bid/ask pricing is already reflected in both figures.

Maximum drawdown is the largest positive peak-to-trough percentage across initial
capital, the marked period-end NAVs and final liquidation cash. The series omits price
moves between those observations. The Rust reference ledger checks cash and every
held quantity against Qlib after **each** fill.

Each period's `valuations` lists the instrument, held quantity, mark, market value,
revision and both source clocks. Summing those market values and the period's cash
reproduces its NAV. `periods[].drawdown` is that observation's decline from the running
peak. `max_drawdown` also considers the terminal cash observation.

| Fixture point | Holdings after execution | Cash | NAV | Fees at this point |
| --- | --- | ---: | ---: | ---: |
| Start | None | 2,000 | 2,000 | 0 |
| Period 1 | A, B | 490 | 1,990 | 10 |
| Period 2 | A, B | 490 | 1,790 | 0 |
| Period 3 | B, C | 580 | 1,980 | 10 |
| Final liquidation | None | 2,070 | 2,070 | 10 |

The example therefore gives 100 minor units of gross profit, 30 in fees and 70 of net
profit. The deepest sampled drawdown is (2,000 − 1,790) / 2,000 = 10.5%.
These synthetic inputs exercise accounting and selection; market-specific settlement,
corporate actions, calibrated trading costs and holdout performance require other evidence.

[Release checks and full synthetic receipt](evidence/portfolio-replay.synthetic.json) · [Upstream Qlib position source and license](../third_party/qlib/COST_PROVENANCE.md)
