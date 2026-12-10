# Offline RD-Agent and Qlib component comparison

Run the pinned upstream RD-Agent index evaluator and Qlib `calc_ic` on the bundled
synthetic IC panel, then compare the same input bytes through the AlphaLab Rust CLI.
The receipt covers component compatibility. The controlled study defined by the
[baseline protocol](BASELINE_PROTOCOL.md) remains `NOT_RUN`.

## Run locally

Use Linux, a built AlphaLab release binary, CPython 3.12.14, NumPy 2.3.5, pandas 2.2.3
and SciPy 1.17.0. The versions are the tested component runtime. Use the existing
[Qlib requirements](../workers/qlib_ic/requirements.txt) to prepare it before going offline.

```sh
cargo build --release --locked --offline
python3 -I -B integrations/rdagent_baseline/compare.py --verify-source
python3 -I -B integrations/rdagent_baseline/compare.py < examples/research/qlib/ic.synthetic.json
python3 -I -B tests/test_rdagent_baseline.py
```

From another working directory, use absolute paths for the script and input. Set
`--binary /absolute/path/alpha-lab` to select an alternate trusted local build.
The comparison checks both reported runtimes, the input digests and the Rust worker
source digest. Exit status 0 means the metrics matched within the absolute software
tolerance of `1e-12`. Status 1 preserves a metric disagreement in the output receipt.
Status 2 reports a provenance, compatibility, input or execution error on stderr.
Source verification works without the numerical packages or the Rust binary.

The Rust command `research-signal-controls` exercises this pinned reference
component alongside AlphaLab’s IC worker on three preregistered panels.
Use `--plan-only` to inspect their hashes and matched budgets before execution.
[Known-truth controls and scoring](BASELINE_PROTOCOL.md#run-the-frozen-synthetic-signal-controls)

## Source and license

The read-only GitHub checks resolved the exact commits, located the files in their Git
trees, compared GitHub's file blob IDs with the decoded Git blob hashes, and measured
SHA-256 separately. The genuine Dockerfile pins Qlib `2fb9380b342556ddb50a4b24e4fe8655d548b2b8`.
Its complete `alpha.py` is byte-identical to the file from AlphaLab's Qlib source pin
`8a165037314818e6d6b93dc165841e5582063a74`. The three pinned MIT license blobs also
match. One retained copy therefore serves as the attribution for both Microsoft
repositories.

| Upstream file | Git blob SHA-1 | SHA-256 |
| --- | --- | --- |
| [RD-Agent Dockerfile](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/scenarios/qlib/docker/Dockerfile) | `3b5b206b24fea09a2d64359db0a1de868f4848ad` | `bbfc738c531baa86ee85924b5a6c6e403e0efc7fe416b835a96fca2aa5e3f54f` |
| [RD-Agent factor evaluator](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/components/coder/factor_coder/eva_utils.py) | `c204f48e581c2bde1a9a054203ba45b93ca4c0e0` | `8a8eaa7329c54e1dd89784bca3f94b8d34a96870b54241ab82377791246b5982` |
| [RD-Agent pinned Qlib alpha.py](https://github.com/microsoft/qlib/blob/2fb9380b342556ddb50a4b24e4fe8655d548b2b8/qlib/contrib/eva/alpha.py) and [AlphaLab pinned Qlib alpha.py](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/eva/alpha.py) | `2c2f9ea7e182dcd89ecd3c99a3b9635131397a59` | `f8e6eb2a4647cb7b2f6ce316fec36f875dcf9125d21515790a145435f5d26229` |
| [RD-Agent MIT license](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/LICENSE), [baseline Qlib MIT license](https://github.com/microsoft/qlib/blob/2fb9380b342556ddb50a4b24e4fe8655d548b2b8/LICENSE) and [current Qlib MIT license](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/LICENSE) | `9e841e7a26e4eb057b24511e7b92d42b257a80e5` | `c2cfccb812fe482101a8f04597dfc5a9991a6b2748266c47ac91b6a5aae15383` |

The [Dockerfile](../third_party/rdagent/qlib.Dockerfile) and
[RD-Agent source file](../third_party/rdagent/eva_utils.py) are retained verbatim.
The [Qlib source file](../third_party/qlib/qlib/contrib/eva/alpha.py) and the
[MIT permission and Microsoft copyright notice](../third_party/qlib/LICENSE)
are shared. Keep the full notice when redistributing the source.

## Executed code and input scope

- The verifier extracts the original `FactorEvaluator` and `FactorIndexEvaluator`
  classes from the hash-checked RD-Agent file. Their workspace calls receive fixed
  in-memory pandas Series. The evaluator sorts the frames through `_get_df` and
  computes the intersection/union ratio of their index sets. The surrounding Python
  module and its model-driven evaluators stay outside the executed slice.
- The reference roster is independently declared for the bundled fixture
  `SYN_A`, `SYN_B` and `SYN_C` at each of its two decision times. The adapter
  requires exact equality and uniqueness of both rosters. RD-Agent's 0.99 message
  threshold is advisory. For example, a repeated index can give Jaccard 1 while the
  adapter rejects it.
- The baseline calls the exact extracted Qlib `calc_ic` with the input panel's
  scores and returns. The current arm executes `alpha-lab research-ic`. Both use the
  same input bytes and measured numerical package versions. The baseline reuses the
  existing input parser and numerical-range guard. The comparison requires defined
  metrics in every period. The runner limits input to 65,536 bytes and 512 rows and
  bounds the two subprocesses separately.

For separate in-memory coverage checks, call `evaluate_factor_coverage(expected,
candidate)` in [compare.py](../integrations/rdagent_baseline/compare.py). Both lists
contain at most 512 `(decision_utc_s, instrument)` tuples. It returns the upstream
similarity plus exact-match, missing, extra and duplicate counts. The expected keys
should come from an independently established roster. The coverage API does not run IC.

The Dockerfile was inspected for its dependency pin. The image, the full RD-Agent
workflow, dataset downloads and model calls were outside this check. The successful
receipt records zero calls, paid API cost and dataset downloads. The pinned component
runtime records package versions while the full study's image and dependency lock
remain unresolved.

## Measure the two component processes

On Linux, request resource measurements for the same input and pinned components.

```sh
python3 -I -B integrations/rdagent_baseline/compare.py --measure-resources < examples/research/qlib/ic.synthetic.json
```

`resource_usage.arms.baseline` covers the reference Python process, including
the RD-Agent index check and Qlib IC. `current` covers the Rust CLI and the
fixed Qlib computation it waits for. The kernel supplies user and system CPU
microseconds through `wait4` for the specific launched PID. Add the two values
for observed CPU consumption. Each wall duration uses a monotonic clock from
just before launch through observed reaping, including startup and output
collection. The outer comparison process does its input checks and final
comparison outside those intervals.

Each arm retains its process state and exit code. A nonzero exit can consume
CPU. When an early failure prevents the second launch, its measurements stay
null. Timeouts and output-limit stops retain the usage returned when the
supervisor reaps the process. Descendant CPU is included to the extent that
the child waited for those descendants. The Rust worker's GNU timeout may use
its own process group. After forced termination, that group may continue
until its internal deadline and its CPU may be missing from the receipt.
Terminating the metering process itself can also prevent receipt delivery.
A study-wide hard CPU budget requires supervision across the entire study.

Both successful and numerically mismatched comparisons return their receipt on
stdout. Execution errors use exit code 2 and write the measured diagnostic to
stderr. See the [success and failure evidence](evidence/component-usage.synthetic.json)
for one six-row fixture and a five-row negative control. Resource totals,
runtime comparisons across full systems and cost per validated candidate
require further evidence.

## Observed synthetic result

To retain separate approvals, results and resource observations for these same
two component routes, use the [durable component study](RESEARCH_RUNS.md#archive-the-rd-agentqlib-component-comparison).
The reference arm uses the verified upstream sources embedded in the Rust build.
The original standalone CLI still verifies the retained files on disk. The
current arm calls the same Rust IC evaluator as `research-ic`. The
[acceptance record](evidence/durable-component-study.synthetic.json) includes
both successful trials and failed attempts, along with their measured usage.

The six fixture observations had SHA-256
`04b81fe375e48a6daf9cf2dced2f8dd132026e3f6dff98e7c96e890e63bb18e7`.
The original RD-Agent evaluator returned Jaccard 1. All six index keys matched the
reference exactly, with zero duplicates.

| Decision UTC seconds | Baseline Pearson IC | Rust Pearson IC | Baseline Rank IC | Rust Rank IC |
| --- | ---: | ---: | ---: | ---: |
| `1704153600` | 0.9607689228305228 | 0.9607689228305228 | 1 | 1 |
| `1704240000` | -1 | -1 | -1 | -1 |

All four absolute differences were zero. The two arms share an upstream numerical
implementation, so the equality checks the local integration on this fixture.
Independent numerical replication, market validation and adoption have separate
evidence requirements. [Synthetic sample](../examples/research/qlib/ic.synthetic.json)

The seven automated checks passed. They cover altered source files, incompatible
runtime or worker receipts, missing and duplicate roster keys, and execution from a
detached working directory. A separate `strace -f -e trace=network` comparison
recorded zero IPv4/IPv6 socket calls across the CLI subprocess tree. The trace
recorded local Unix-domain attempts to reach the system name-service cache.
