# Incremental roadmap and acceptance boundaries

The multi-period synthetic replay was added on 2026-12-10 (Asia/Shanghai).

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
| Data admission engine | Implemented for synthetic PIT slices and historical universe rosters; real-source rights and evidence remain open | [As-of panel builder](RESEARCH_ASOF.md) binds observation bytes and an independently supplied, dated full roster. Next verify source rights and authenticate the manifests for the historical roster and clocks. F2-specific behavior waits for primary evidence. |
| Factor evaluation | Implemented upstream Qlib component + Rust PIT input construction | [Historical cross-section](PIT_IC.md) binds the original roster, scores, index snapshot and common return interval before invoking Qlib. |
| P0-B factor catalog | Implemented using the existing Site schema and project MCP server | Three read-only queries passed [isolated D1 acceptance](evidence/factor-catalog.synthetic.json). Hosted catalogs still require explicit grants. |
| P0-C recoverable research run | Implemented for three fixed synthetic fixtures | [Run contract](RESEARCH_RUNS.md). Independent verification is available for the named synthetic fixtures. |
| P0-D audit and negative cases | Implemented for fixed synthetic attempts under a separate reviewer principal | [Audit methods and scope](RESEARCH_AUDIT.md). Broader factor similarity, economic judgment and independent out-of-sample research require additional evidence. |
| Backtest accounting | Implemented single-round-trip and multi-period fixed-lot synthetic replay using Qlib Position | [Portfolio replay](PORTFOLIO_REPLAY.md) reconciles every fill, carries holdings across dated rosters and values the account at each rebalance. Next verify dated settlement and availability rules against a synthetic trading calendar. Portfolio optimization and market-data acceptance remain open. |
| Retail tradability | Reuse + adapt + custom; defer | Recheck long-only/unlevered portfolios, cash/sellable holdings, lots, fees, liquidity, limits, suspensions and delistings against adopted dated rules |
| Evidence governance and marginal alpha | Custom + reuse; defer beyond preflight | Reproducible artifacts, independent replication, fixed baseline portfolio, search-count ledger and failure preservation |
| Autonomous proposal and scheduling | Custom + optional RD-Agent adaptation; defer | Begin with reasoned proposals and cost/uncertainty; execute only after enforced budgets, admitted data and explicit authority |
| Knowledge and lifecycle | Research questions and previous terminal attempts are searchable by owner. The comparison tool checks whether their measured outputs share the same scope. | [Search and comparison](RESEARCH_HISTORY.md). A source-qualified score field and its archived data vintage now resolve to historical successes and failures, including pre-upgrade attempts. Upstream generating expressions are still unknown for these fixtures. Exposure correlation, marginal contribution, revalidation and retirement need new evidence. |
| AlphaAgent new-main / QuantaAlpha direct code reuse | Blocked + defer | Missing license text/permission evidence and dependency/runtime verification |
| Public HTTPS service, deployment, live trading | Defer | Separate operational review and authority; preflight cannot grant either |

## Ordered milestones

1. **Restore and inspect:** same Cloud file access has recovered; applicable local instructions,
   missing-state notes and security boundaries were read. An empty remote Git repository is
   an expected user decision, not a development blocker. Preserve unrelated local work.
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

No current test count is asserted here. The integration owner supplies
[RESEARCH_VALIDATION.md](../RESEARCH_VALIDATION.md) with exact commands, outcome, scope and
evidence paths. Usage is in [RESEARCH_PREFLIGHT.md](RESEARCH_PREFLIGHT.md). Earlier `VALIDATION*`,
`ROLE_VALIDATION*`, `WORKSPACE_VALIDATION*` and their evidence remain historical records.

See [architecture](ARCHITECTURE_INCREMENT.md), [reuse assessment](REUSE_ASSESSMENT.md) and
[baseline protocol](BASELINE_PROTOCOL.md).
