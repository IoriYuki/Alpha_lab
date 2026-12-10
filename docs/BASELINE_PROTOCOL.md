# Controlled baseline protocol — draft, not executed or adopted

Revision: 2026-12-09. Purpose: assess incremental engineering and research value without
confusing extra data, extra search budget or relaxed constraints with system innovation.
This protocol defines a future study. It reports no results, chosen significance threshold,
power calculation, investment suitability or deployment permission. Synthetic preflight
tests in the current increment cannot satisfy this protocol.

The [RD-Agent/Qlib component comparison](RDAGENT_BASELINE.md) checks an overlapping IC function and a pinned factor evaluator on the same synthetic inputs. A full, budget-matched discovery study remains open.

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

Report factor redundancy, parameter stability and regime sensitivity as defined secondary
analyses, with their search history. Do not infer capacity from daily turnover alone or
executable fills from end-of-day bars. Recheck final optimizer weights after any fallback,
rounding or normalization; relaxing a hard constraint does not count as success.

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

Current status: **protocol only; study NOT_RUN; superiority NOT_ESTABLISHED**. See
[REUSE_ASSESSMENT.md](REUSE_ASSESSMENT.md) and [ROADMAP.md](ROADMAP.md).
