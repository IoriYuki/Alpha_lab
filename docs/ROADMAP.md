# Incremental roadmap and acceptance boundaries

The [phase-by-phase audit](audit/p0-a/plan.md) tracks delivery against the
original P0-A through P2 plan and links each claim to its acceptance evidence.
Researchers can inspect historical fills and select [three fixed order
scenarios](RESEARCH_RUNS.md#select-a-registered-order-case) through the
direction workflow. Each new scenario freezes six intentions and preserves
the execution evidence through the first blocking event.
[Synthetic acceptance receipt](evidence/durable-order-cases.synthetic.json)

A separately authorized reviewer can now [recompute an archived scenario](RESEARCH_AUDIT.md)
with the same pinned Qlib engine. Blocked orders keep the original status.
Next, verify how a researcher and a reviewer interpret that evidence under a
measurable model budget. Real data, scientific validation and deployment retain
their separate admission requirements.

An earlier backend increment covered execution-before-claim cancellation, owner-scoped
research planning, dataset and attempt reads, formula provenance, three fixed parameter
settings and a paired portfolio cost comparison. Each check and its original measurement
scope is listed in the [verification receipt](evidence/research-workflow.synthetic.json).

The fixed `(1,1)` factor has since joined the durable run catalog. Its
approval, exact input and output digests, restart, failure retention and
independent review are tracked in the [factor acceptance receipt](evidence/durable-factor.synthetic.json).

Revision: 2026-12-09. This is a scoped engineering roadmap, not authorization to run research,
spend on APIs, acquire data, deploy, trade or alter the formal Register. The original Cloud,
Site project identity, databases, archives and historical receipts remain protected.

Status vocabulary: **implemented** means source behavior exists; **reuse** means an upstream
implementation is a candidate; **adapt** means AlphaLab needs an interface or policy adapter;
**custom** means AlphaLab owns missing governance behavior; **defer** means outside this
increment; **blocked** names a specific unresolved dependency. Multiple labels may apply.
Implementation, testing, delivery, acceptance and adoption are separate milestones.

| Capability | Classification | Next bounded result / acceptance |
| --- | --- | --- |
| Site/Rust task entry, six roles, ownership, approval, idempotency, artifact reads | Implemented previously | Preserve APIs and isolated state; current focused regression results in a new receipt |
| Source/architecture/reuse/baseline documents | Custom, this increment | Readable local documents with pinned citations, source scope and no invented verification |
| Synthetic research-contract preflight | Implemented custom Rust evaluator; this increment | Pure/read-only evaluation; deterministic reasons; declared unknowns block, declared failures dominate; hashes are only format/presence checks; no DB/model/network/research side effects |
| Site research configuration/evidence panel | Adapt, this increment | Render preflight and explicit gaps; absent metrics stay null; no client-set research approval, paid-run or deployment action |
| Data admission engine | Implemented for synthetic PIT slices and historical universe rosters; real-source rights and evidence remain open | [As-of panel builder](RESEARCH_ASOF.md) binds observation bytes and an independently supplied, dated full roster. The [source-admission check](RESEARCH_ASOF.md#source-admission) now binds synthetic use rights and compares the dated roster with a separate frozen membership reference. Published and received clocks still drive PIT selection. The [market evidence review](BASELINE_PROTOCOL.md#market-data-evidence-checked-on-2026-12-10) records the missing dataset rights, dated CSI 1000 constituent history and authenticated historical clocks. F2-specific behavior waits for primary evidence. |
| Factor evaluation | Implemented upstream Qlib component + Rust PIT input construction | [Historical cross-section](PIT_IC.md) binds the original roster, scores, index snapshot and common return interval before invoking Qlib. |
| P0-B factor catalog | Implemented using the existing Site schema and project MCP server | Three read-only queries passed [isolated D1 acceptance](evidence/factor-catalog.synthetic.json). Hosted catalogs still require explicit grants. |
| P0-C recoverable research run | Implemented for nine factor/replay recipes and two IC component arms | The weighted factor and both arms of the fixed portfolio study use the approval, budget and recovery workflow. Each portfolio arm and each of the three factor-grid points has an independent one-unit approval and shares a frozen plan with its respective study. A partial factor grid retains all three rows. Both IC component arms retain their own approval and measured attempt on the common six-row panel. An [enrolled component campaign](RESEARCH_RUNS.md#share-a-resource-budget-across-component-rounds) shares five CPU seconds and fifteen elapsed seconds across up to three approved rounds per arm. Each new grant binds the earlier attempts and their measured resource use. [Grid receipt](evidence/durable-factor-grid.synthetic.json) [Run contract](RESEARCH_RUNS.md) |
| P0-D audit and negative cases | Implemented for fixed synthetic attempts under a separate reviewer principal | [Audit methods and scope](RESEARCH_AUDIT.md). Broader factor similarity, economic judgment and independent out-of-sample research require additional evidence. |
| Backtest accounting | Implemented single-round-trip and multi-period fixed-lot synthetic replay using Qlib Position | [Portfolio replay](PORTFOLIO_REPLAY.md) reconciles every fill, carries holdings across dated rosters and values the account at each rebalance. An opt-in synthetic trading calendar and dated rules check whole-position sellability. Market-data acceptance remains open. |
| Portfolio optimization | Qlib objectives, six rejection cases, approved runs, same-engine review, direction selection and archived comparison | [One-lot replay](PORTFOLIO_REPLAY.md#check-one-optimized-rebalance), [PyPortfolioOpt estimates](PORTFOLIO_REPLAY.md#cash-only-lot-estimates) and the optional [OpenBB and NautilusTrader depth experiment](PORTFOLIO_DEPTH.md) have distinct scopes. Next, bind the two-level protocol and runtime to owner-approved attempts before archiving it as a research recipe. |
| Retail tradability | Partially implemented on synthetic fixtures | The optional replay calendar checks open sessions and sellable holdings at each trade and at liquidation. Fixed-lot, cash and fee checks also run locally. Real exchange rules, dated source rights, market impact and capacity still require evidence. [Calendar contract](PORTFOLIO_REPLAY.md) |
| Evidence governance and marginal alpha | Implemented for a fixed synthetic overlay | [Paired portfolio experiment](RESEARCH_EXPERIMENTS.md) binds both arms to common observations, budget and costs. Attributed net P&L and observed drawdown are available. A sealed market holdout, uncertainty estimates and discovery-rate comparison remain open. |
| Research proposals and scheduling | Implemented read-only next-action advice over the registered fixed recipes | A candidate supplies its mechanism and falsifier. The planner checks owner history, active attempts, input/code versions, known late data and budget. Execution requires the existing approval. Economic assessment, autonomous hypothesis generation and live scheduling are deferred. [Planning and runs](RESEARCH_RUNS.md) |
| Knowledge and lifecycle | Owner-scoped attempt history, archived input lineage and a reproducible formula for a new synthetic score | [Search and comparison](RESEARCH_HISTORY.md). Existing archived scores retain their original scope. [New experiments](RESEARCH_EXPERIMENTS.md) carry their own expression or fixed portfolio overlay. Lifecycle triggers need adopted monitoring rules and an authorized observation history. |
| AlphaAgent new-main / QuantaAlpha direct code reuse | Blocked + defer | Missing license text/permission evidence and dependency/runtime verification |
| Public HTTPS service, deployment, live trading | Defer | Separate operational review and authority; preflight cannot grant either |

## Ordered milestones

1. **Restore and inspect:** same Cloud file access has recovered; applicable local instructions,
   missing-state notes and security boundaries were read. The remote was initially empty.
   On 2026-12-10 its `main` ref resolved to `8c1c583`. Subsequent research work is in the
   Cloud's `feature/research-mcp` branch. Preserve unrelated local work.
2. **Deliver this increment:** contract preflight, Site evidence/configuration UI and these
   documents. Final source/API details and verification are recorded with the implementation;
   do not claim delivery merely from this roadmap. No real research run is part of acceptance.
3. **Prepare one isolated computation worker:** fixed operations and host-owned paths; engine,
   image and data digests; bounded input/output/time/resources; actual sandbox and process-tree
   cleanup checks; structured partial failure. No user-supplied command/container arguments.
4. **Verify evidence and constraints:** independent recomputation, required metric inventory,
   final optimizer-constraint checks, failed-trial ledger and immutable revisions. A separate
   process alone does not prove methodological independence.
5. **Add bounded research planning:** propose useful next experiments using testable mechanisms,
   admitted data, prior results and budget; no invented expected returns. Only subsequently
   consider execution, mutation/crossover or autonomous retry loops.
6. **Evaluate an authorized controlled study:** freeze the baseline protocol, then run only
   after data, policy and budget authority exists. Publish no superiority claim beforehand.

## Verification required for this increment

- Preflight distinguishes a synthetic contract check from actual research validation and
  deployment permission. Declared unknown assertions and null bindings block; failed assertions,
  budget overruns or incompatible retail constraints fail. Unknown fields/types are rejected.
- Three supplied digest strings are checked for format/presence, not against files or versions;
  all six output metrics remain null. Expiry, timestamps, historical universe/rule versions,
  source conflicts and independent artifact matching are future full-admission requirements,
  not implemented or tested by this preflight. Do not claim historical availability checks.
- Any source-specific examples retain their F1/F2/F4 namespace and adoption status. F1 design
  tests cannot activate a real contract; unverified F2 rules are not silently implemented.
- Site anonymous/ownership protections, same-origin JSON writes, fixed upstream and secrets
  handling remain intact. Review configuration/evidence at realistic display sizes when the
  available browser workflow permits; record skipped visual checks honestly.
- Run focused Rust/Site checks for changed behavior; report build, typecheck and browser
  outcomes separately. Historical TypeScript diagnostics are not a new clean typecheck.
- Compare protected artifacts and prior receipts before/after using the integration owner's
  recorded manifest. Never run mutating demos or migrations against preserved state.

The [workflow receipt](evidence/research-workflow.synthetic.json) records the
commands and outcomes of that earlier increment. The original preflight checks are documented in the
separately retained `RESEARCH_VALIDATION.md`. Usage is in [RESEARCH_PREFLIGHT.md](RESEARCH_PREFLIGHT.md). Earlier `VALIDATION*`,
`ROLE_VALIDATION*`, `WORKSPACE_VALIDATION*` and their evidence remain historical records.

The [baseline plan check](BASELINE_PROTOCOL.md#check-the-proposed-arms-before-execution) covers declared data versions, upstream pins, time windows and resource or attempt limits. A full matched market study remains gated by source rights, historical data, independent custody and a research budget.

See [architecture](ARCHITECTURE_INCREMENT.md), [reuse assessment](REUSE_ASSESSMENT.md) and
[baseline protocol](BASELINE_PROTOCOL.md).
