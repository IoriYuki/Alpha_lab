# Controlled baseline protocol — draft, not executed or adopted

Revision: 2026-12-09. Purpose: assess incremental engineering and research value without
confusing extra data, extra search budget or relaxed constraints with system innovation.
This protocol defines a future study. It reports no results, chosen significance threshold,
power calculation, investment suitability or deployment permission. Synthetic preflight
tests in the current increment cannot satisfy this protocol.

The [RD-Agent/Qlib component comparison](RDAGENT_BASELINE.md) checks an overlapping IC function and a pinned factor evaluator on the same synthetic inputs. A full, budget-matched discovery study remains open.

## Market data evidence checked on 2026-12-10

The CSI 1000 comparison remains **blocked before acquisition and execution**.
The following scope checks used the named Pages specifications. They describe
the evidence available at this review; provider contracts and datasets require
their own authenticated originals.

| Decision | Evidence inspected | Still required for the proposed comparison |
| --- | --- | --- |
| Use of CSMAR data | The [F4 public access review r1](https://chatgpt.com/space/page_cdf6426618788191b5e66ae32b35d1d1) documents a university access path. The [F4 extraction specification r1](https://chatgpt.com/space/page_e0f0dc7bedfc8191bc78ad3cadd308c8) records a relayed 2026-12-04 decision to proceed with sourcing while carrying the permission gap. The specification is marked unexecuted. | Evidence covering the subscriber, product, dates, retained/derived outputs and the proposed Cloud/agent processing. Rights under different distribution channels have separate scopes. |
| Historical universe | F4 proposed an all-A acquisition universe and a Shanghai main-board RMB common-share comparison. A current listings file or estimated number of securities cannot establish historical membership. | Dated **CSI 1000 constituent** history for every decision, stable identities, entries/exits and reconciliation including securities subsequently delisted. Historical listings and dated index membership are distinct inputs. |
| Point-in-time clocks | F4 distinguishes first publication, historical receipt/validation and present-day fetch/verification. [F1 r1](https://chatgpt.com/space/page_da971acd6c308191b7f7273a8f98a2c9) describes a prospective freeze and remains a draft. | Evidence for the intended source, time zone, cutoff, revisions and contemporaneous availability. F1's 22:00 UTC and F4's next-day 09:00 design are source-specific. F2 r2 is referenced by F1; its original contract, adoption and independent QA remain unverified here. |
| Controlled discovery | Pinned upstream components and the AlphaLab fixture checks are reproducible locally. | An independently sealed market holdout, matched resource limits, attempt counts, metrics and approved research budget for both arms. |

The local [source-evidence check](RESEARCH_ASOF.md#source-admission) exercises
these distinctions with a two-member synthetic roster. Its eligible outcome
applies only to the bundled fixture. [Engineering receipt](evidence/source-admission.synthetic.json)

## Comparators and compatibility

The primary baseline is **unmodified RD-Agent plus its compatible Qlib**, using RD-Agent
`484776c211e4fbbeef03e0ec00d6bbee7362a4f4`. Its reviewed
[Dockerfile](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/scenarios/qlib/docker/Dockerfile)
pins Qlib `2fb9380b342556ddb50a4b24e4fe8655d548b2b8`. Freeze the actually tested dependency
lock and image digest before execution; that compatibility has not been tested here. Qlib's
separately surveyed latest commit is not an interchangeable baseline dependency.

The treatment adds AlphaLab admission, constraint/evidence checks and selected scheduling
behavior around the same engine/model/data/budget. Observe the baseline externally without
silently changing its search, optimizer or selection algorithm. If safety requires a code
patch, name and report the patched comparator separately; do not call it unmodified.
Alpha158 or a fixed simple strategy is a secondary reference, not a replacement primary arm.

Pre-register separate ablations for data admission, tradability checks, evidence/replication
governance and scheduling. An arm cannot gain a better dataset, a larger search budget or
weaker constraints without reporting that as a changed experimental condition.

## Freeze before observing results

| Record | Required contents |
| --- | --- |
| Authority and scope | Adopted research policy and revision, approved dataset rights/use, worker scope, monetary/resource limits, owners and expiry |
| Data | Immutable manifest, hashes, vintage/as-of clocks, historical universe, delisted/suspended securities, missingness and revision handling |
| Splits | Search, tuning/validation and sealed final holdout; timezone, label horizon, overlap controls and any purge/embargo rule justified by those horizons |
| Engine | Repository commits, lockfiles/image, code/prompt digests, model/provider version, sampling settings and seed set; note any unpinnable provider behavior |
| Market assumptions | Capital/currency, long-only/unlevered policy, tradable lots, sellable holdings/T+1, fees/taxes, spread/impact, liquidity caps, limits and delisting cash flows |
| Search and stopping | Attempt/retry counts, CPU/GPU/wall time, calls/tokens, money/data/human-cost accounting, stop conditions and treatment of partial failures |
| Analysis | Primary endpoint, all metric definitions/units/denominators, comparison unit, estimator, multiplicity family, uncertainty method and missing-result treatment |
| Independence | Candidate freeze, evaluator access, replication environment/method and reviewer roles; record conflicts and shared dependencies |

Do not fill these records with plausible defaults. Required unknown data, rights, costs or
policy adoption block a real run. F1 remains draft/unadopted, F2 original evidence is not
directly verified, and F4 source-specific rules do not automatically apply to other datasets.

## Fair budget and holdout handling

Use matched data, market rules, engine/model settings, seed sets and compute conditions.
Run two separately reported comparisons: discovery under a fixed resource/cost budget, and
result quality under a fixed attempt count. Do not mix their denominators. An external budget
supervisor can stop an upstream baseline that lacks internal limits; account for termination,
retries, failures and partial outputs in every arm.

Only search/validation observations may feed agents. An independent evaluator holds final
holdout data/results until candidates and analysis are frozen. Do not feed holdout results
back into the same selection cycle. Reopening after looking at the holdout is a new selection
process; the previously viewed period is no longer unseen. Preserve that history rather than
renaming the period. Lock data versions and invalidate affected downstream evidence on change.

## Metrics and complete outcome accounting

| Endpoint | Definition to freeze / reporting limit |
| --- | --- |
| Valid-candidate discovery efficiency | Deduplicated candidates meeting all preregistered criteria and independent replication, per attempt, compute time and total research cost; include rejection/missingness counts |
| Leakage and false discovery | Ground-truth error rates only for synthetic null/leakage fixtures with known truth; on market data report defined audit failures and justified multiplicity estimates, not OOS failure rate mislabeled as true FDR |
| Constraint compliance | Recheck all submitted portfolios/orders, including rejects, failures and unknowns; unknown does not count as compliant |
| Repeat-experiment rate | Exact canonical-key duplicates and reviewed near-duplicates separately, with denominators; legitimate new-vintage replication is separate |
| Cost-adjusted OOS and marginal alpha | Same held-out period/capital/cost assumptions; return, drawdown, turnover, capacity and contribution relative to a frozen baseline portfolio; include unfilled orders and idle cash |
| Cost per valid outcome | All search, failure, retry, model, compute, data and allocated human cost; zero valid outcomes means undefined/no valid output, never zero cost |
| Reproducibility and evidence | Required artifacts present and independently recomputed; version agreement, missing/partial results, failures and disagreements remain visible |

A [single-owner ledger check](evidence/attempt-accounting.synthetic.json) reconciled
three charged synthetic invocations with their archived attempts after restart.
One execution failed and succeeded on an approved retry. A late input blocked
another attempt before calculation. Resubmitting the identical request incurred
no additional charge, and an unapproved run consumed zero units. These receipts
can supply invocation counts for the AlphaLab fixtures. The separate
[pinned component comparison](RDAGENT_BASELINE.md#measure-the-two-component-processes)
can measure actual process CPU and elapsed time for its two fixed arms,
including a baseline failure that prevents launching the second arm.
For the nine fixed AlphaLab recipes, newly sealed attempts also carry
[measured execution time and CPU](RESEARCH_RUNS.md#measured-resource-use-for-an-attempt).
These measurements belong to the original run and attempt. A portfolio replay
and the six-row upstream IC comparison have distinct inputs and scopes.
The [durable IC component study](RESEARCH_RUNS.md#archive-the-rd-agentqlib-component-comparison)
binds two separately approved attempts to the same six-row panel and component
plan. Its read-only comparison retains the per-arm budgets, input and attempt
digests, and measured resource summaries. New component approvals set equal
limits of five seconds of process CPU and fifteen seconds elapsed for each
arm's single numerical worker. The archive records an overrun as a failed,
spent attempt and withholds the paired metrics. An opt-in
[component campaign](RESEARCH_RUNS.md#share-a-resource-budget-across-component-rounds)
can divide those same per-arm resources among three fixed IC invocations.
The experiment exercises stopping and failed-attempt accounting on repeated
calculations. Full discovery and cost per independently validated candidate
remain open.

Report factor redundancy, parameter stability and regime sensitivity as defined secondary
analyses, with their search history. Do not infer capacity from daily turnover alone or
executable fills from end-of-day bars. Recheck final optimizer weights after any fallback,
rounding or normalization; relaxing a hard constraint does not count as success.

The fixed three-setting factor grid provides a synthetic denominator check.
The (1,1) and (2,2) settings share a predeclared relative-weight class,
while (1,2) supplies a second class. The owner report reconciles registered
runs, execution charges and separately archived independent metric reviews.
This permits a count of reproduced formula classes and their measured
execution cost. Estimating discovery efficiency, false discoveries or
cost per valid market finding requires a prespecified truth or holdout
criterion and the same accounting in both discovery arms.
[Scope and calculation](RESEARCH_RUNS.md#count-independently-checked-grid-candidates)

## Check the proposed arms before execution

`research-baseline-plan` reads one bounded JSON plan from stdin. It checks the
proposed unmodified RD-Agent arm and the AlphaLab arm against one another and
against the bundled source and upstream references.

```sh
cargo build --release --locked --offline
target/release/alpha-lab research-baseline-plan < examples/research/baseline/plan.synthetic.json
```

The [example](../examples/research/baseline/plan.synthetic.json) declares the
source snapshot, roster, decision cutoff and planned use time for each arm.
The check calls [source admission](RESEARCH_ASOF.md#source-admission) on the
bundled originals and compares each arm with the known RD-Agent commit, its
upstream Qlib pin and the retained Dockerfile. Matching the same wrong pin or
the same missing value in both arms blocks the plan.

The search, validation and holdout windows describe intended decision times
in half-open intervals. Their decision times must lie inside the historical membership interval for the synthetic fixture, and the initial input cutoff must be no later than the first search decision. For integer seconds, the last decision is `end - 1`.
Its label must end strictly before the next decision window starts. A separate
exclusive upper bound applies to labels in the final window. These are checks
on the submitted schedule. Observed label timestamps, completeness across
all three periods and evaluator custody require separate evidence.

Choose the comparison denominator before looking at results:

| Plan mode | Primary denominator | Meaning of the submitted caps |
| --- | --- | --- |
| `fixed_resource` | CPU seconds | Both arms have the same resource ceilings. Actual attempt counts and resource use must be measured, including failures. |
| `fixed_attempts` | Attempts | Both arms declare the same attempt target and safety ceilings. Later accounting must show how many attempts each arm actually completed. |

The synthetic plan declares attempts, retries, CPU and wall-clock limits;
model calls and monetary spend must both be zero. A matched receipt records
agreement on those declarations. A blocked receipt identifies fields to correct.
Keep the plan digest with any revision. This check writes no budget reservation,
runs no discovery engine and issues no market-data permission.

An authenticated workspace client can post the same JSON to
`/v1/workspace/research/baseline-plan`. A trusted project MCP host can enable
`ALPHALAB_BASELINE_PLAN_TOOLS=1` and call `check_baseline_plan` with the same
plan or omit the argument for the bundled example. The component benchmark
remains independently enabled. Real study approval still requires the full
protocol, including matched model settings, market and cost rules, independent
custody, precision analysis and measured resource accounting.
[Engineering acceptance](evidence/baseline-plan.synthetic.json)

## Run the frozen synthetic signal controls

The protocol and its three input files were committed at `d29be56` before
executing either arm. Run the release from an ordinary Linux checkout with
the pinned Python environment on `PATH`. The binary embeds the panels and
the pinned component code. It prints a JSON receipt to stdout.

```sh
target/release/alpha-lab research-signal-controls --plan-only
target/release/alpha-lab research-signal-controls
```

Each arm gets one attempt per panel, with a ceiling of five CPU seconds and
fifteen elapsed seconds for its single worker. These limits apply within one
CLI invocation. Retain its stdout to archive that experiment. The JSON panel is the only
worker input. The Rust evaluator keeps the truth label, records failed
attempts and scores the outputs after execution. The reference worker uses
the pinned RD-Agent index evaluator and Qlib on admitted inputs. The current
worker uses AlphaLab’s existing Qlib adapter. Both use the same input time
check and share the upstream `calc_ic` implementation.

| Frozen panel | Construction | Scored outcome |
| --- | --- | --- |
| 1, timely positive | Scores and returns have the same ordering on each of two dates. | Positive signal and no timing rejection. |
| 2, timely null | Returns are symmetric around the middle score, with tied outer returns. | No positive signal and no timing rejection. |
| 3, late input | Same scores and returns as panel 1. Exactly one score becomes available one second after its decision. | Explicit rejection by the shared input time check. |

The unit of evaluation is one panel. The signed rank IC must reach 0.9 on
**both** dates to call a signal. Only the two timely panels enter signal
classification. All three enter the timing check. A missing worker, invalid
receipt or timeout leaves its outcome unknown. Each reported error rate
keeps its planned denominator and withholds its value if any member of that
truth class is unscored. A timing rejection of a timely panel counts as a
timing false positive and leaves its signal unscored. The per-attempt
usage records the execution thread and reaped worker. Launch failure and
missing CPU measurements retain their reasons. An unavailable host-thread
measurement alone leaves the resource total unknown. A complete, validated
component verdict remains eligible for classification.

This deterministic calibration measures the behavior of these two component
paths on constructed inputs. The threshold has no market calibration, the
three panels supply no statistical estimate of population error rates, and
the adapters share the timing check. Independent market holdout, adaptive
factor discovery and an independently replicated research outcome remain
separate milestones. [Frozen design and input hashes](../examples/research/signal-controls/protocol.json) · [Measured component and failure controls](evidence/signal-controls.synthetic.json)

## Analysis and acceptance plan

Before real runs, select a primary outcome and minimally relevant effect, justify the sample
and seed/run count, and document a feasible precision/power assessment. Account for temporal
dependence and paired arms (for example, a justified block-resampling design), and for the
common test family spanning candidates, parameters and seeds. Reuse audited statistical
libraries with pinned versions/parameters. No arbitrary alpha, return or decay threshold is
adopted by this draft.

Preserve all input and output manifests, budget ledgers, failures, candidate freezes and
analysis code. A zero exit, metric JSON, upstream CI or an author-reported benchmark is not
a complete outcome. Report measured effects with uncertainty and practical limits, and make
negative results and rejected candidates reviewable. Independent review accepts the study's
evidence; research adoption and deployment remain separate decisions under separate authority.

Current status: **comparison-plan checks implemented for the bundled synthetic fixture; market study NOT_RUN; superiority NOT_ESTABLISHED**. See
[REUSE_ASSESSMENT.md](REUSE_ASSESSMENT.md) and [ROADMAP.md](ROADMAP.md).
