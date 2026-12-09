# Qlib factor diagnostics on synthetic panels

The Rust CLI runs Microsoft Qlib's original `calc_ic` function on one JSON panel.
At each decision time it measures the cross-sectional Pearson correlation between scores
and subsequent returns, and the Spearman correlation between their ranks. These are
diagnostic statistics. They measure neither net portfolio returns nor evidence of
out-of-sample performance.

## Run

Use Linux with GNU coreutils `/usr/bin/timeout`, Python 3.12 and the numerical dependencies
in `workers/qlib_ic/requirements.txt`. On the validation Cloud the packages are already
available. On a separate host, create a virtual environment and install those requirements
before starting the CLI. Put that environment's Python first on PATH.

```sh
cargo build --release --locked
target/release/alpha-lab research-ic < examples/research/qlib/ic.synthetic.json
```

The example has two decision times, each with three synthetic instruments. At the first,
scores in ascending order correspond to returns of 0%, 1% and 4%. Rank IC is 1 and
Pearson IC is approximately 0.960769. At the second, both correlations are −1.
Inspect the per-period sample size and the reason for each undefined statistic.

## Worker contract

Supply one UTF-8 JSON object with `schema_version: 1`, `mode: "synthetic_qlib_ic"`, and
`observations`. Each row supplies `instrument`, `decision_utc_s`, `score_available_utc_s`,
`score`, `label_end_utc_s` and `forward_return` (fractional return). The decision instant
is the exact grouping key. All labels at that instant must have the same end time. The
score must be available by the decision, and the label must end strictly after it.
Each instrument appears at most once per decision. Provide finite numerical values.
The limits are 65,536 input bytes and 512 observations.

The trusted fixed-operation Python process receives just the panel on stdin. Rust embeds
the adapter and upstream function in the binary; runtime uses the selected host Python
and its numerical packages. The operation has a 20-second wall limit plus two seconds
for forced termination, single-threaded BLAS settings, a 256 KiB stdout limit and a
4 KiB diagnostic limit. It can run from an empty directory without a state database.
The worker accepts data only. The process setup is for trusted code on the current host.

The receipt binds the input bytes and embedded worker source by SHA-256 and records
the upstream commit and installed numerical library versions. Inspect `periods` for
the sample size and metric reasons at each time. A constant input or fewer than two
instruments gives a null statistic with a reason. If either sample variance overflows,
underflows or is subnormal in float64, Pearson IC is null with reason `numerical_range`.
The rank IC can still be measured. The CLI exits with status 2 on invalid input or
worker failure. `research_validated` and `deployment_permitted` stay false.

Panel membership, score timestamps and forward returns are supplied by the caller.
This command cannot establish that these declarations match historical market data.
Use [research-pit-ic](PIT_IC.md) to derive the worker panel from a pinned historical roster,
scores and fixed index-return endpoints. Split and holdout governance remain separate.
RD-Agent + Qlib baseline experiments, portfolio
optimization and cost-aware backtests have separate input and validation requirements.

[Upstream source, license and file digests](../third_party/qlib/PROVENANCE.md)
