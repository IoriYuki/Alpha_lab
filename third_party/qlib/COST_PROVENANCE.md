# Qlib Position ledger reuse

Recorded: 2026-12-09. Scope: synthetic, already executed fills. This component applies
Qlib's existing cash and quantity updates; it is not the full Qlib backtest framework,
an exchange simulator, a cost estimator, or evidence of an executable investment strategy.

## Retained upstream source and license

Repository: [microsoft/qlib](https://github.com/microsoft/qlib).
Pinned commit: `8a165037314818e6d6b93dc165841e5582063a74`.
Full source retained verbatim at `qlib/backtest/position.py` relative to this directory:
[fixed upstream file](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/backtest/position.py).

- Git blob SHA-1: `e6f46279f3bf524fc3de64e6ec1f18bd657f1aac`. The local `git hash-object`
  result matches the GitHub file response at the pinned commit.
- SHA-256: `b91246317db2eb6fefccc307441850ce919d93d3d69961120211b076d8485c26`.
- License: **MIT**, copyright Microsoft Corporation. Preserve the source header and
  complete [LICENSE](LICENSE) with copies/substantial portions, including its permission
  notice and AS IS/no-warranty disclaimer. Source licensing does not license market data.
- Existing `alpha.py`, its provenance and the license are unchanged by this addition.

## Exact reuse and explicit adaptation

[`workers/qlib_cost/position.py`](../../workers/qlib_cost/position.py) contains the complete
upstream `BasePosition` and `Position` class definitions verbatim. It does not import the
full upstream module or include `InfPosition`. Its surrounding imports retain stdlib typing
and time helpers plus **numpy and pandas**, without importing a Qlib data provider.
The Python test compares the exact source text of both complete classes and the original
file hashes. Cash and quantity update formulas are not reimplemented by AlphaLab.

[`workers/qlib_cost/adapter.py`](../../workers/qlib_cost/adapter.py) supplies only these
integration adaptations:

- A minimal `Order` shape with `stock_id`, `direction`, `SELL=0` and `BUY=1`, as required
  by the unchanged `Position.update_order`. This is not the complete upstream Order.
  Constants are verified from the pinned
  [OrderDir/Order definitions](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/backtest/decision.py#L29-L79).
- A `D.features` guard that raises `market_data_disabled`. No data provider or network
  fallback is installed; the ledger never calls `fill_stock_value`.
- An injective `ALPHALAB::` prefix for every input instrument before calling Position,
  with a reverse map for output. This prevents collisions with upstream's `cash`,
  `now_account_value` and `cash_delay` keys, including inputs already carrying the prefix.
- `run_ledger(initial_cash, fills)`, which initializes an empty Position and calls its
  original `update_order` with `trade_val=quantity*price`, `cost=fee`, `trade_price=price`.
  It reads `get_cash()` and `get_stock_amount_dict()` after each fill and returns
  `[{"cash": number, "positions": {original_instrument: quantity}}]` in input order.

Embed `position.py`, then a newline, then `adapter.py`, then the host's fixed JSON glue.
`position.py` begins with comments and a future import; one leading license module
docstring is supported. Do not prepend executable statements or a second module string
before that future import. The adapter itself has no stdin reader, main function, model
call, data fetch, order submission, or dynamic source loader. Input fields are
`instrument`, `side` (`buy`/`sell`), `quantity`, `price`, and `fee`; the caller must enforce
schema, finite/range limits, order feasibility, allowed actions, and resource bounds.

Cash, price and fee must use the same currency unit. The bounded Rust caller supplies
integer minimum currency units within its safe numeric range, and this adapter preserves
them without float conversion. Qlib still computes quantities via division and uses
floating-point tolerance; this is not a general exact-arithmetic accounting library.

## Upstream semantics and acceptance limits

Position's default is immediate cash settlement (`ST_NO`). It does not establish T+1
sellability, lots, suspension/price-limit rules, matching, spread, market impact, cash
sufficiency, borrowing permission, or a fee model. Fees and executed quantities are
provided by the caller. This component cannot establish that those fills could occur.

`_sell_stock` uses numpy's default `isclose` to recognize liquidation. For example, selling
100,000 of 100,001 units removes the remaining unit under that upstream rule. The test
records this behavior rather than silently altering the upstream formula. The current
bounded caller uses exact full liquidation; wider partial-sale accounting needs an
explicit policy and separate review. Position's cached account value/stock price is not
updated by this adapter and is not returned as a valuation, return, or drawdown metric.

Focused offline verification is in [`tests/test_qlib_cost.py`](../../tests/test_qlib_cost.py):
verbatim source and hash checks; original method invocation; fees on buys, adds, partial
sales and complete liquidation; reserved identifiers; integer cash preservation; immutable
input/output snapshots; settlement and tolerance characterization; blocked market data;
exception propagation; and the embedded script's JSON glue. Run from the Rust project root:

```bash
python3 -B tests/test_qlib_cost.py
```

No dependencies are installed by these files. Report actual execution and runtime versions
in the new integration receipt. These engineering fixtures establish no scientific or
financial adoption, research validation, real transaction, or deployment permission.
