# Evaluate Qlib IC on a historical universe

`research-pit-ic` constructs both sides of one synthetic cross-sectional IC calculation.
The decision roster determines every required instrument. The input score is a dated
numeric field from the score source. The label is the fractional change in a synthetic
total-return index over a single fixed interval.

```sh
cargo build --release --locked
f=examples/research/pit-ic
target/release/alpha-lab research-pit-ic --roster "$f/roster.synthetic.json" \
  --scores "$f/scores.synthetic.json" --prices "$f/prices.synthetic.json" < "$f/query.synthetic.json"
```

The example selects three members at time 300, including one that subsequently delists.
The initial roster expires at 350. Scores of 1, 2 and 3 pair with index returns of 0%,
1% and 4% at time 400. Evaluation at time 500 gives Pearson IC √(12/13) and Rank IC 1.
All identifiers, observations and timestamps in the example are synthetic.

## Inputs and selection

The [query](../examples/research/pit-ic/query.synthetic.json) binds each source ID and
the SHA-256 of its original file bytes. The roster also has a universe ID. Price and
score files use the existing [as-of snapshot and revision rules](RESEARCH_ASOF.md).
The query accepts the score field, its period end, and three UTC times. No instrument
overrides or precomputed labels can be supplied. The price field is fixed to
`total_return_index` for both endpoints.

| Selection | Required timestamp or window | Latest allowed publication **and** receipt |
| --- | --- | --- |
| Full roster | Its half-open effective window includes the decision | Decision |
| Score | Exact requested field and period end, at or before the decision | Decision |
| Entry index | Exact decision instant | Decision |
| Exit index | Exact label end, strictly after the decision | Evaluation, at or after label end |

Later revisions are considered only at their own cutoff. An older visible revision
remains eligible when a higher revision was first received later. Exit selection uses
the same initial members even if the roster changes. A different ending date cannot
substitute for a missing exact match. The strict entry convention requires the realized
index to be published and received by the decision instant.

The label formula is `(exit - entry) / entry`. Entry must be positive and exit
nonnegative. An explicit zero exit represents −100%. A missing exit blocks the
calculation. Numeric literals must fit the supported JSON representation. A nonzero
literal that would parse to zero is invalid. Unrepresentable selected integers,
overflow and a positive exit rounding to a total loss block the calculation.
Each source file is bounded to 2,000,000 bytes. The query and compiled worker input
are separately limited to 65,536 bytes. A panel that exceeds the worker's 512-member
or byte limit is blocked in full.

## Read the receipt

- `computed` means that the fixed Qlib worker ran. The receipt contains the exact
  derived `worker_input`, the three selected-panel digests, and the original Qlib
  calculation receipt with the worker code, engine version and input digest. A
  constant cross-section can produce a null IC with an explicit reason.
- `blocked` means an input requirement failed before Qlib ran. `calculation` and
  `worker_input` are null. Inspect `block.stage`, `block.reason` and, for incomplete
  columns, the affected keys and reasons in `block.cells`. The first failing stage
  is reported. Both completed and blocked receipts use exit status 0.
- Malformed inputs, source or hash mismatches and worker execution errors produce
  a diagnostic on stderr and exit status 2. The command does not open a state store.

The source must supply comparable index levels on a consistent base and corporate-action
policy across the two vintages. The byte checks establish which files were used. They
cannot authenticate the vendor's roster, clocks, historical coverage or index methodology.
The output is a single synthetic cross-section; tradeable execution prices, transaction
costs and out-of-sample evidence require separate tests. The receipt keeps research
validation and deployment permission false.

[Qlib worker requirements and underlying engine](QLIB_IC.md)
