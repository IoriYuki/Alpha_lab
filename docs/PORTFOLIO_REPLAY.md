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

## Optional Qlib risk analysis

Add `--qlib-risk` to the command above, or pass `{"qlib_risk":true}` to
`research_portfolio_replay` over MCP. The host first runs the original
ledger checks. Only a complete positive after-fee NAV path can reach the
fixed [Qlib worker](../third_party/qlib/PROVENANCE.md#portfolio-risk-analysis).
It receives initial capital, one mark per execution, then final liquidation
cash. There is no second fee deduction. The optional report binds the
original query, NAV sequence, worker, upstream revision and runtime versions.

For the bundled synthetic example the inputs are `[2000,1990,1790,1980,2070]`.
Qlib product mode gives a geometric mean of 0.8637% per valuation interval
and a sample standard deviation of log returns of 0.087752. The four intervals
can span different durations. Neither number is annualized. A zero-return
anchor preserves the starting peak for drawdown only. The positive drawdown
magnitude must match the Rust ledger's 10.5% within 1e-12.

Missing prices or other blocked inputs keep the original block. Zero NAV
blocks log-return statistics. A worker failure or disagreement fails the
requested calculation. No result confers out-of-sample, trading or deployment
approval. This optional fresh calculation leaves archived attempts unchanged.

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

## Opt-in dated sellability check

The optional [synthetic calendar and rules](../examples/research/portfolio/settlement.synthetic.json)
exercise whole-position sellability. Hash the accepted original UTF-8 document bytes and
put the lowercase SHA-256 in the query's `settlement_sha256`. Pass those same bytes through
`--settlement`. This leaves the legacy command and receipt unchanged when both additions
are omitted. The new receipt identifies `synthetic-fixed-lots-top-k-settlement-v1`.

```sh
p=examples/research/portfolio
settlement_sha=$(sha256sum "$p/settlement.synthetic.json" | cut -d ' ' -f 1)
jq --arg sha "$settlement_sha" '.settlement_sha256 = $sha' "$p/query.synthetic.json" |
  target/release/alpha-lab research-portfolio-replay \
    --roster "$p/roster1.synthetic.json" --roster "$p/roster2.synthetic.json" \
    --roster "$p/roster3.synthetic.json" --scores "$p/scores.synthetic.json" \
    --quotes "$p/quotes.synthetic.json" --settlement "$p/settlement.synthetic.json"
```

- The version 1 document has mode `synthetic_portfolio_sellability`, an explicit
  source identifier and the same universe as the replay query. The limit is 64 KiB,
  with up to 256 ordered, contiguous day intervals and eight open sessions per day.
  Each interval uses whole UTC seconds and excludes its end. An empty `sessions` array
  explicitly closes the day. A missing day is not inferred to be a closure. Several
  sessions within one declared day still count as one trading day.
- Up to 64 ordered, nonoverlapping `rules` declare a half-open effective interval and
  `sell_lag_trading_days` of 0 or 1. Lag 0 allows another open session on the same day.
  Lag 1 requires the first open of a later declared trading day. An intervening closed
  day is skipped. Each execution and the liquidation need a current rule and an open
  session. The fixed synthetic transition policy takes the stricter of the lag at
  acquisition and the lag at sale, measured from the acquisition. The receipt identifies
  this convention explicitly.
- Cash and held quantity still follow the existing fixed-lot ledger. Before creating
  a sale, Rust checks whether the full held quantity is sellable. Neither the sale nor a
  replacement trade proceeds when the position is locked. Liquidation follows the same
  rule. The result records acquisition time, purchase rule and acquisition-based first
  sellable instant for each fill. A sale also records the sale rule, effective minimum
  and sellable quantity. If a required later open is not yet covered, its instant is null.
- A digest without a document, an out-of-coverage tick, a closed session, an expired rule
  or inadequate sellable quantity returns `status: "blocked"` and `result: null`.
  Malformed intervals, a document without a supporting digest, and digest mismatch fail
  as invalid input. Neither outcome invokes Qlib. A computed run still reconciles every
  fill with the original Qlib position worker.

In the included example the first purchase occurs at 310. The next declared day is
closed, so the position is first sellable at 400. The final purchase becomes sellable
at the initial open at 600, in time for liquidation. The guarded replay retains the
original 2,070 ending cash and 70 net profit.

The [integrated verification receipt](evidence/portfolio-settlement.synthetic.json) records
the original response digest, guarded Qlib ledger, blocked cases and prior-build archive read.

The pinned Qlib Position settlement methods cover delayed cash, and the existing worker
uses Qlib's default immediate cash settlement. The Rust check adds synthetic position
sellability while retaining that worker and its cash behavior. The prior
[LEAN reuse assessment](REUSE_ASSESSMENT.md) lists an execution-rule evaluation option
for later work. This example declares its calendar and rule windows. Market calendar
authenticity, historical publication, cash settlement changes, intraday inventory lots,
real-market rules and adoption remain outside the evidence.

## Audit the denominator of the synthetic order test

The [protocol](../examples/research/order-audit/protocol.synthetic.json) fixes six
order intentions for each of three paths before execution. They are the purchases
of A and B at 310, the sale of A and purchase of C at 510, and liquidation of B
and C at 600. Holding existing positions at 410 generates no order intention.
Each path starts with the same cash, scores, historical rosters, calendar, fees
and lot sizes. Two interventions change a single revision at C's purchase.

```sh
target/release/alpha-lab research-order-audit --plan-only
target/release/alpha-lab research-order-audit
```

The first command verifies the input hashes and prints the frozen design. The
second follows the normal portfolio replay. Each successful path or filled
prefix is reconciled to the pinned Qlib position worker before its orders
count as filled. For a rejection or missing quote the original replay supplies
the block reason. Each assessed order carries a SHA-256 over the complete
execution record or block in canonical JSON. Each case also identifies the
effective query and quote documents, the ledger input and the worker version.

| Order status | Meaning |
| --- | --- |
| `filled` | The replay executed the order and the ledger agreed on cash and holdings after each fill. |
| `rejected` | The attempted order failed a measured constraint. The zero-capacity fixture has an observed price and zero available lots. |
| `unknown` | The attempted order lacks evidence. Removing C's ask price leaves the capacity observation intact. |
| `unreached` | The path stopped earlier. This intention stays in the frozen denominator. |
| `unassessed` | The replay or independent ledger check was unavailable. Every intention for that path stays unassessed. |

`confirmed_fill_fraction` uses all intentions in its denominator. It is null
when no path could be assessed. `fully_known_fill_rate` is available only when
every intention was either filled or rejected. Both fractions retain the raw
counts. The aggregate counts an intention once per scenario; the paths share
orders and inputs. The sample measures these synthetic constraints. Actual
market feasibility requires dated rules, representative orders and authorized
market data. [Recorded acceptance](evidence/order-audit.synthetic.json)

## Check one optimized rebalance

The [frozen protocol](../examples/research/portfolio-optimizer/protocol.synthetic.json)
uses three fictional names in the same order throughout. The original roster,
scores and opening fills give one ten-share lot each of A and B at tick 310.
After two fees of 5, cash is 490 and NAV is 1,990 minor units. At tick 400
the second eligible roster, visible scores and marks of 100, 50 and 60 enter
the decision. The model was available at 360. Only subsequent execution and
valuation see the altered quotes at 410. The clock, quote derivation,
sources and inputs are bound by the protocol and receipt digests.

[Qlib PortfolioOptimizer](../third_party/qlib/PROVENANCE.md#portfolio-optimization)
solves either minimum variance (`gmv`) or mean–variance (`mvo`, penalty 0.5)
with a diagonal synthetic covariance of 4, 3, 3. The MVO scores of 3, 2, 1
are unitless test inputs. They have no forecast interpretation. Continuous
weights must be long-only and sum to one. The turnover limit bounds the sum
of absolute stock weight changes, without halving. A full-investment target
requires a change at least as large as the opening cash fraction. There is no
retry with a larger allowance.

Rust floors each target value to whole lots at the decision marks. This
fixture supports zero or one lot per name and retains residual cash. It sells
first and checks sellability, capacity, visible prices, fees and cash through
the existing replay. Qlib Position reconciles every completed fill including
the prefix of a failed path. The final limits use integer cross-products for
each marked position over post-fee NAV, total absolute rebalance notional over
pre-trade NAV, and the sum of absolute changes in marked stock weights.

| Case | Outcome | Diagnostic |
| --- | --- | --- |
| `gmv` | Computed | Sell A, keep B and buy C. Rebalance fees 10, cash 880, NAV 1,980. |
| `mvo` | Computed | Retain A and B. No new fees. Cash 490, NAV 1,990. |
| `tight_turnover` | `executed_turnover` | Continuous change 70.58% passes 75%. Gross turnover 1,600 / 1,990 exceeds it. |
| `tight_concentration` | `post_fee_concentration` | C rises from 730 / 1,990 before rebalance fees to 730 / 1,980 after them, crossing 36.75%. |
| `fee_shortfall` | `insufficient_cash` | Cash after selling A is 1,485. Buying C requires 1,495 including the fee. |
| `zero_capacity` | `insufficient_liquidity` | No lot is offered for C. |
| `late_quote` | `incomplete_panel` | C's ask first arrives at 411. The execution cutoff is 410. |
| `infeasible` | `turnover_infeasible` | The cash fraction 490 / 1,990 already exceeds 20%. Only the opening ledger runs. |

Blocked cases have a null `result`. Any `post_fee` on a blocked path is a
diagnostic of the simulated fills. Direct CLI and MCP diagnostics leave the
research ledger untouched. [Approved attempts](RESEARCH_RUNS.md#select-and-compare-portfolio-optimizers)
keep both computed and blocked results, with separate reviewer assignments.
No out-of-sample metric, engine superiority or market feasibility follows
from these cases. See the [tool contract](RESEARCH_TOOLS.md#check-a-synthetic-portfolio-proposal)
and [recorded results](evidence/portfolio-optimizer.synthetic.json).

### Cash-only lot estimates

A `gmv` or `mvo` call can also request `capital_preview`. This is a fresh
all-cash account at the decision marks. The fixed rebalance above still uses
its original holdings and 2,000 units. The preview accepts an integer from
1 to 1,000,000,000 in synthetic minor units. Read its own `status` and `reason`
even when the fixed rebalance was `computed`.

[PyPortfolioOpt](../third_party/pyportfolioopt/PROVENANCE.md) applies its greedy
integer allocation to Qlib's continuous target using one lot as the unit.
Reserve at most the supplied capital, allowing three minimum charges of 5
plus the ceiling of 10 basis points of capital. Charge each positive purchase
at the existing rounded rate with the same minimum. Unused reserve stays in
cash. A first pass with zero whole lots or a position above 55% of post-fee
NAV blocks the estimate. An empty first pass can occur even when one lot
would be affordable on its own.

| Capital | Objective | Lots A / B / C | Purchase amount | Fees | Cash | NAV |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 10,000 | `gmv` | 2 / 7 / 6 | 9,100 | 15 | 885 | 9,985 |
| 10,000 | `mvo` | 5 / 8 / 1 | 9,600 | 15 | 385 | 9,985 |

These estimates have no execution, liquidity, turnover or capacity check.
Do not substitute them for the portfolio of an approved run.
