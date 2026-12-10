# Architecture increment: evidence before research execution

Design revision: 2026-12-09. Product: **AlphaLab — Evidence-driven Autonomous Quantitative Research System**.

This increment preserves the Site entry point, Rust control plane, six responsibility roles,
existing approval flow and isolated state stores. Its implementation scope is a **read-only,
synthetic research-contract preflight and a Site configuration/evidence panel**. It does not
execute research, fetch market data, call a model, establish scientific validity, authorize
deployment, or update the formal Register. Current implementation verification belongs in a
new receipt; this document does not inherit the previous revision's test counts.

## Architecture and authority

| Layer | Existing boundary / increment | Status |
| --- | --- | --- |
| Site `/workspace` | Owner-private task creation, reviewed approval and result display; preserve its server identity and request protections | Implemented previously; current regression evidence is separate |
| Rust task services | Synthetic Store and opt-in native text workspace remain separate; immutable definitions, ownership, idempotency and artifact checks | Implemented previously; no migration |
| Research contract preflight | Evaluate supplied synthetic metadata and return explicit reasons; no fetching, execution or state mutation | Implemented in `src/research.rs`; current verification has a separate receipt |
| Point-in-time data selection | Assemble all required realized observations at a decision time using two clocks, source revisions, withdrawals and a pinned snapshot | Implemented in [the Rust CLI and backend API](RESEARCH_ASOF.md) for synthetic fixtures. Returns an all-or-nothing data panel independently of the preflight assertion. |
| Research evidence panel | Display configuration, gaps, provenance and nullable metrics; preflight readiness is not research validation | This increment's Site adaptation scope |
| Fixed computation workers | Rust `research-pit-ic` builds the historical cross-section and invokes Qlib `calc_ic` through the existing worker | [PIT and return contract](PIT_IC.md), [standalone numerical worker](QLIB_IC.md). Broader Qlib workflows and RD-Agent stages are deferred. |
| Cost accounting | `research-cost-replay` uses the decision roster and scores to generate fixed fills under a dated synthetic fee and liquidity policy | [Qlib position ledger and independent reconciliation](COST_REPLAY.md). |
| Portfolio accounting | `research-portfolio-replay` reconciles a single Qlib account through multiple decisions, with PIT rankings, retained positions and terminal liquidation | [Multi-period contract, marked NAV and drawdown](PORTFOLIO_REPLAY.md). |
| Agent access to Qlib computations | A local MCP server accepts synthetic input documents and forwards them to the two fixed Rust commands | Implemented for project MCP clients. [Tool contract and verification](RESEARCH_TOOLS.md). |
| P0-B read-only catalog | The Site and local MCP share a scoped read service for existing factor metadata and replay evidence, using a dedicated D1 binding | Implemented and checked with two isolated local catalogs. Hosted grants and formal research admission remain separate. [Contract](FACTOR_CATALOG.md) · [Acceptance](evidence/factor-catalog.synthetic.json) |
| P0-C recoverable run | The opt-in Rust service freezes a synthetic recipe, persists attempts and charges an approved invocation once. The Site owns approval and a restricted MCP host can submit and read. | [Service and storage contract](RESEARCH_RUNS.md) · [Acceptance](evidence/research-runs.synthetic.json) |
| P0-D independent review | Author assigns a frozen attempt. A distinct reviewer reads the permitted originals and checks scoped metrics. Audit storage is separate and opens the run ledger read-only. | [Backend workflow](RESEARCH_AUDIT.md) · [Verification](evidence/research-audit.synthetic.json) |
| P1 research history and comparison | Owner-scoped tools read terminal attempts directly from the P0-C ledger in a SQLite read transaction. Comparing two attempts uses the frozen inputs, manifests and observed results. | [Query contract](RESEARCH_HISTORY.md) · [Acceptance](evidence/research-history.synthetic.json) |
| Research governance | Data admission, tradability policy, independent replication, marginal alpha, experiment history and lifecycle | Custom work; only contract preflight is in this increment |

Intended future flow:

```text
Site configuration -> Rust task and budget controls -> research/data admission
    -> isolated fixed-protocol worker -> versioned artifacts and failure receipt
    -> independent verification and marginal-alpha evaluation -> Site evidence
    -> separately authorized adoption/deployment decision
```

The CLI worker is reachable separately. Its connection to the budgeted research workflow,
independent verifier and adoption/deployment path remain future work. Do not port the Python/.NET
research ecosystem wholesale into Rust, import another project's UI as AlphaLab's entry point,
or delegate AlphaLab approval authority to an upstream agent loop. The current ChatGPT login
is not an OpenAI-compatible API key for those frameworks.

## Separate evidence dimensions

Keep task completion, input admission, research validation, deployment permission and actual
execution distinct. A digest checks referenced bytes; an exit code checks a process; neither
proves a data license, historical availability, tradability or a useful research conclusion.

The product vocabulary is research candidate, data blocked, validation failed, validation
passed and deployment permitted. These are evidence summaries, not a single client-editable
approval string. Validation failure requires an actually executed, identified check;
validation passed requires all applicable evidence and independent replication. Deployment
permission requires separate authority bound to the validated version, scope and expiry.
The synthetic preflight cannot issue either research validation or deployment permission.

### This increment's interface contract

The implemented Rust contract is `src/research.rs::evaluate`, CLI `research-evaluate`
(stdin JSON, at most 64 KiB, before any Store open), authenticated
`POST /v1/workspace/research/evaluate`, and Site `/research-workspace` via
`POST /api/research-admission`. The original panel's build and visual checks are
documented in the separately retained `RESEARCH_VALIDATION.md`. Current backend
checks are recorded in the [workflow receipt](evidence/research-workflow.synthetic.json).
See [RESEARCH_PREFLIGHT.md](RESEARCH_PREFLIGHT.md) for executable usage and exact limits.

Request/response schema version is 1; input mode is `synthetic_contract`, result
`policy_version` is `research-preflight-v1`, and result scope is `synthetic_contract_check`. The request contains
a market/universe/strategy/capital/currency/long-only/leverage/budget profile, planned budget,
three hash bindings and 15 gate assertions (`pass`, `fail`, `unknown`). Unknown fields are
rejected. **Hash bindings are checked for format/presence, not against independently read
artifacts; supplied gate assertions are not verified scientific or permission evidence.**

`contract_status` is `pass`, `blocked` or `fail`. Display `status` is `research_candidate`,
`data_blocked` or `validation_failed`; in this scoped payload, `validation_failed` means a
synthetic contract/preflight failure, never a claim that market validation was performed.
No result becomes `validated` or `deployment_permitted`, even when every assertion passes.
Metrics remain null and completeness is labeled `synthetic_assertions`. Consumers must retain
the scope/mode label rather than interpret these status strings as a real research decision.

The optional F1 ADV60 fixture has exactly 60 amount slots and corresponding `proven_zero` flags.
A missing amount or unevidenced zero yields null; 60 evidenced zeros yield zero but block its
use as a denominator. No dates or trading calendar are accepted or verified: 60 slots do not
establish 60 eligible planned trading days. This is the bounded F1 calculation in scope. The other F1/F2/F4 rules
below remain source requirements/design context, not a claim of a complete admission engine.

The future full research contract must record historical universe and rule versions, as-of
clocks and expiry, in addition to market, currency, strategy, capital and budget units.
Current preflight contains only the profile above and three digest metadata fields; it has
no historical universe version, market-rule version, timestamp or expiry fields and does
not verify those properties. Long-only and unlevered constraints remain fixed.
Unknown cost, capacity, return, drawdown or other measurements are `null` with reasons, not
zero. A completeness percentage cannot offset a failed mandatory gate. The panel must not
present an upstream benchmark or a text-agent answer as an AlphaLab measurement.

## Source scope: F1, F2 and F4

The [2026-12-08 source assessment](https://chatgpt.com/space/page_c2b2bf6c63b481918deed8217d85f278)
is a saved design draft, not an adopted research policy. This increment carries forward its
explicit source limitations; it does not modify or re-adopt the underlying contracts.

| Source | Permitted engineering treatment | Unresolved boundary |
| --- | --- | --- |
| [F1 prospective input contract r1](https://chatgpt.com/space/page_da971acd6c308191b7f7273a8f98a2c9) | Draft-design examples for stable event identity, version binding, contemporaneous availability and coverage | Draft, unadopted; `PASS_CONTRACT_DESIGN_ONLY` is not live admission |
| F2 r2 as described by the F1 binding draft | Track version append, affected scope, immutable old snapshots and independent coverage denominators. The draft identifies the Stage 0 r3 archive containing the specification, contract and synthetic QA. [Archive identity and verification steps](audit/p0-a/site-and-evidence.md#f2-r2-原件定位与复核) | Archive bytes, F2-specific QA and formal adoption remain unverified. Keep `SOURCE_UNVERIFIED`. |
| [F4 bounded data specification r1](https://chatgpt.com/space/page_e0f0dc7bedfc8191bc78ad3cadd308c8) and [public permission review](https://chatgpt.com/space/page_cdf6426618788191b5e66ae32b35d1d1) | Separate acquisition permission, historical coverage, current receipt/validation clocks and source rights | A specification or successful download is not G06 admission; no acquisition is started by this increment |
| [Register source entry](https://chatgpt.com/space/page_6af30b83c1b08191805b355c9e4dd66d) | Preserve stable IDs, revision/event identity, conflicts and old evidence | The earlier source review read internal r19 while the index said r7; neither is asserted to be the latest complete project state here |

F1-specific examples must stay in its namespace: a 60-planned-trading-day denominator;
59 days at 60 plus one evidenced zero gives 59, whereas one missing required day gives `null`;
an all-zero evidenced window cannot be used as a denominator. Unknown monthly-slot evidence
must not be assigned a month. Sealed event identities and aliases cannot re-enter as new
events. F1's UTC 22:00 cutoff and first-release branch are not universal market rules.
These are design requirements/examples, not claims that this increment implements every one.

Do not backfill historical PIT availability with today's fetch, receipt or validation time.
First publication, public observation, local receipt, validation and restricted-source
delivery are different clocks. Retain revisions and dependencies without rewriting prior
snapshots. F4's acquisition scope does not establish historical rights or complete coverage;
daily bars cannot prove queue-position fills. Unknown fees, settlement and delisting terminal
cash flows remain unknown. A user's acceptance of a missing document does not make that
document objectively present; do not reopen an earlier procurement decision by implication.

## Responsibilities and future research loop

| Role | Research responsibility | Current execution boundary |
| --- | --- | --- |
| researcher | Falsifiable mechanism, evidence, data needs and prior failures | Supplied-text analysis, not live retrieval |
| architect | Contracts, experiment design, reuse and boundaries | Proposals do not adopt policy |
| implementer | Adapter design, reproducible implementation instructions | Native text workspace proposes code; it does not apply it |
| reviewer | Independent scrutiny of leakage, selection bias and evidence | Review does not relax admission rules |
| validator | Replication design and complete verification receipts | Proposed checks are not executed checks |
| quant | Redundancy, cost-adjusted OOS, marginal portfolio contribution and uncertainty | Missing data cannot yield invented calculations |

Role names do not select models. Sol/astra/terra are current-conversation development
collaborators, not Lab research roles. Autonomous research remains a product objective;
the existing native text queue is not an autonomous factor-research loop.

Future scheduling should assess testability, admitted data, prior experiments, uncertainty and
research cost before suggesting a next task. An experiment identity binds hypothesis/code,
engine, data vintage, universe, split, parameters, costs and policy. Preserve failures and
retries. Exact repeat reuse requires artifact verification; semantic similarity only suggests
a duplicate. New evidence creates a revision with a reopening reason. Lifecycle events such
as revalidation due, suspension, invalidation and retirement remain append-only and never
trigger real trading automatically.

The current bounded planner takes a declared mechanism and a falsifying observation for
each fixed synthetic candidate. It reads the authenticated owner's history and budgets,
identifies duplicates and version changes, and leaves ties for human review. The Rust
run service performs the checks in one read transaction. Its submission and approval
endpoints retain the execution authority. [Planner contract](RESEARCH_RUNS.md)

New synthetic score expressions and paired portfolio studies reuse the existing PIT and
Qlib executors. Each study binds its own original observations and measurement scope.
The trading-cost comparison reports a missing result when either arm is unavailable.
[Experiment entry points](RESEARCH_EXPERIMENTS.md)

## External worker contract: future acceptance requirements

Requests must bind an engine commit/image and dependency lock, fixed operation, code/template
digest, admitted data manifest, universe/timezone/splits, cost/rule versions, budget and policy.
Use host-controlled paths and fixed commands, never user text interpolated into shell or
arbitrary container arguments. Isolate credentials, network and generated code; verify the
actual Linux sandbox and whole-process-tree supervision rather than assuming prompt isolation.

Responses need explicit complete/partial/failed states, required metric inventories, orders,
fills/rejections where applicable, costs, logs and artifact digests. Recheck all hard portfolio
constraints after solver fallback and normalization. Reject silently relaxed constraints.
Keep executable pickle/dill and arbitrary code outside the Site/Rust data interface.

See [reuse assessment](REUSE_ASSESSMENT.md), [roadmap](ROADMAP.md) and
[controlled baseline protocol](BASELINE_PROTOCOL.md). None authorizes research adoption.
