# Upstream reuse assessment

Static research snapshot: 2026-12-08; repository documentation updated 2026-12-09.
Pinned sources below identify what was reviewed, not an instruction to track latest `main`.
At the time of the survey no upstream project was installed or run, no benchmark was independently reproduced, and no
market data or model service was invoked. Costs are qualitative engineering estimates, not
schedule, API-price or investment-return commitments.

The [2026-12-15 backend survey](audit/p0-a/github-backends.md) adds a dated
GitHub snapshot, source checks and license decisions. The [integrated result](evidence/portfolio-optimizer.synthetic.json)
uses pinned Qlib and PyPortfolioOpt on synthetic inputs.

## Version and license ledger

| Canonical repository and reviewed ref | Exact commit and recorded commit date (UTC) | License evidence / integration status |
| --- | --- | --- |
| [microsoft/qlib](https://github.com/microsoft/qlib), `main` | `8a165037314818e6d6b93dc165841e5582063a74`, 2026-12-07 | [MIT text](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/LICENSE); reuse/adapt, preferred first computation worker |
| [microsoft/RD-Agent](https://github.com/microsoft/RD-Agent), `main` | `484776c211e4fbbeef03e0ec00d6bbee7362a4f4`, 2026-09-23 | [MIT text](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/LICENSE); adapt selected proposal/code stages, defer its full autonomous loop |
| [RndmVariableQ/AlphaAgent](https://github.com/RndmVariableQ/AlphaAgent), `legacy-main` (default branch is `main`) | `1da96e94a06a925c3997899f1848899440585efe`, 2025-06-16 08:54:32 | [MIT text](https://github.com/RndmVariableQ/AlphaAgent/blob/1da96e94a06a925c3997899f1848899440585efe/LICENSE); official KDD 2025 implementation, optional reference/components |
| Same AlphaAgent repository, new `main` | `b42cb397025510da44355db9dcf278304321f589`, 2026-07-03 11:54:54 | [Reviewed tree](https://github.com/RndmVariableQ/AlphaAgent/tree/b42cb397025510da44355db9dcf278304321f589) has no LICENSE/COPYING/NOTICE; API license is null; reuse blocked pending permission evidence |
| [QuantaAlpha/QuantaAlpha](https://github.com/QuantaAlpha/QuantaAlpha), `main` | `b7ceb27b1001261d7a95b209a963664ae1f8ab23`, 2026-06-29 16:55:11 | [README](https://github.com/QuantaAlpha/QuantaAlpha/blob/b7ceb27b1001261d7a95b209a963664ae1f8ab23/README.md) badge and package classifier claim MIT, but full tree has no license text and API license is null; defer, permission evidence incomplete |
| [QuantConnect/Lean](https://github.com/QuantConnect/Lean), `master` | `58c3d0e53eae4e39b51afab36c58bba6a5fdd680`, 2026-12-08 | [Apache-2.0 text](https://github.com/QuantConnect/Lean/blob/58c3d0e53eae4e39b51afab36c58bba6a5fdd680/LICENSE); later execution-rule validation backend |

The four linked license texts were read. MIT permits use, modification and distribution with
copyright/permission notices retained and AS IS/no-warranty terms. The reviewed MIT files
name Microsoft Corporation. LEAN's Apache-2.0 file names QuantConnect Corporation: retain the
license and relevant notices, mark changed files, carry applicable NOTICE attribution, and
observe its patent-grant/termination and no-trademark-grant terms. Code licensing does not
license market data, APIs, dependencies or third-party model outputs. Do not supply the old
AlphaAgent MIT file as authorization for its new main or for QuantaAlpha. Their reviewed
license conclusion is `NOASSERTION`; QuantaAlpha's declared MIT is not a verified full text.

At the survey, all five repositories were unarchived. Qlib's recorded latest release was
v0.9.8 (2026-10-08); RD-Agent's was v1.0.0 (2026-09-23). AlphaAgent and QuantaAlpha Releases
API responses were empty; this does not prove absence of tags or discontinued maintenance.
QuantaAlpha's June commits mostly changed README/results and its March commits changed
backtest dates. Upstream CI, release activity and repository popularity do not validate
AlphaLab's integration or author-reported benchmark results.

## Coverage, adaptation work and cost

| Candidate | Source-supported coverage | Main adaptation / verification cost |
| --- | --- | --- |
| Qlib | Expressions, Alpha158/360 features, model training, backtesting, cost/risk/optimization components and limited PIT infrastructure | **Medium:** pinned Python environment, admitted dataset adapter, fixed runner and result/constraint verification; data correctness remains separate |
| RD-Agent | LLM factor/model proposal, code generation, execution, feedback and Qlib integration | **Medium-high:** bounded single-stage adapter, model budget/accounting, generated-code isolation and cache lineage; full loop overlaps AlphaLab orchestration |
| AlphaAgent legacy | Idea/Factor/Eval loop, generated/template factor code, error feedback, AST duplication and complexity checks | **Medium-high:** old dependency compatibility, Qlib data and caches, source adaptation; example market is CSI500, not a validated CSI1000 pipeline |
| AlphaAgent new main | Tushare/Parquet CSI1000 constituent-union panel, DSL/FactorZoo, IC/Rank IC, coverage, quantile and redundancy metrics, AgentScope iteration | **Medium after licensing:** data rights/vintage, daily universe eligibility and independent holdout/trading evaluation remain to be established |
| QuantaAlpha | Original/mutation/crossover trajectories, parent selection, code/error feedback, Qlib/LightGBM backtest and stored trajectory lineage | **High after licensing:** Python/RD-Agent/HDF5 state, data/caches, code isolation, budget control and partial-result detection; defaults target CSI300 |
| LEAN | Event-driven orders/fills, fee/slippage hooks, buying power, settlement and delisting mechanisms | **Medium for execution wrapper; high for A-share/data calibration:** dated lot/tick/limit/ST/T+1/tax/delisting policies and capacity require dedicated fixtures |

These estimates exclude acquiring/licensing data, paid model usage, deployment and independent
research acceptance. The existing Rust/Site contract offers a reusable control boundary; it
does not remove those costs or turn a framework's API into the current ChatGPT login.

## Source facts that must affect adapters

1. RD-Agent's reviewed [Dockerfile](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/scenarios/qlib/docker/Dockerfile)
   pins Qlib `2fb9380b342556ddb50a4b24e4fe8655d548b2b8`. Do not combine both survey heads
   and claim compatibility; freeze and test an engine/dependency/image matrix.
2. Qlib's [EnhancedIndexingOptimizer](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/strategy/optimizer/enhanced_indexing.py)
   can retry without the turnover constraint and normalize after small-weight truncation.
   Validate final hard constraints externally; feasibility is not policy compliance.
3. Qlib's [PIT scope](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/docs/advanced/PIT.rst)
   does not prove complete historical news, revisions or universes. Its
   [serialization loader](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/utils/serial.py)
   defaults to `safe=False`; never treat untrusted pickle/dill as a data-only contract.
4. RD-Agent [feedback](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/scenarios/qlib/developer/feedback.py)
   includes measured performance. Any interval repeatedly exposed to search becomes search/
   validation information, not a final unseen holdout.
5. The AlphaAgent [legacy README](https://github.com/RndmVariableQ/AlphaAgent/blob/1da96e94a06a925c3997899f1848899440585efe/README.md)
   identifies the KDD 2025 paper by Ziyi Tang et al.; its
   [workflow](https://github.com/RndmVariableQ/AlphaAgent/blob/1da96e94a06a925c3997899f1848899440585efe/alphaagent/components/workflow/alphaagent_loop.py)
   appends feedback to a trace. The
   [new main README](https://github.com/RndmVariableQ/AlphaAgent/blob/b42cb397025510da44355db9dcf278304321f589/README.md)
   describes a different framework. Its
   [AgentScope constructor](https://github.com/RndmVariableQ/AlphaAgent/blob/b42cb397025510da44355db9dcf278304321f589/alphaagent/factor/mining/agentscope_run.py)
   uses `PermissionMode.BYPASS`; do not inherit it as AlphaLab approval policy.
6. QuantaAlpha's [controller](https://github.com/QuantaAlpha/QuantaAlpha/blob/b7ceb27b1001261d7a95b209a963664ae1f8ab23/quantaalpha/pipeline/evolution/controller.py)
   implements trajectory evolution, but its
   [default configuration](https://github.com/QuantaAlpha/QuantaAlpha/blob/b7ceb27b1001261d7a95b209a963664ae1f8ab23/configs/experiment.yaml)
   disables consistency checking and enables local execution. Its
   [backtest runner](https://github.com/QuantaAlpha/QuantaAlpha/blob/b7ceb27b1001261d7a95b209a963664ae1f8ab23/quantaalpha/backtest/runner.py#L479-L674)
   may catch errors and return partial metrics; exit zero/JSON existence is insufficient.
   The README's stricter walk-forward harness is a separate Coming Soon project.
7. LEAN's [default brokerage model](https://github.com/QuantConnect/Lean/blob/58c3d0e53eae4e39b51afab36c58bba6a5fdd680/Common/Brokerages/DefaultBrokerageModel.cs)
   uses zero slippage; [VolumeShareSlippageModel](https://github.com/QuantConnect/Lean/blob/58c3d0e53eae4e39b51afab36c58bba6a5fdd680/Common/Orders/Slippage/VolumeShareSlippageModel.cs)
   has an impact-formula volume parameter, not an enforced participation cap. Revalidate
   fills, holdings availability, daily price limits and delisting cash flows independently.

## Decision for this increment

Reuse existing Rust identity/approval/persistence and Site presentation. Custom-build the
minimal synthetic preflight, not a new factor/backtest/optimization engine. Investigate Qlib
as the first future isolated worker, selected RD-Agent stages second, and LEAN later. Keep
AlphaAgent legacy as a pinned reference; hold direct new-main/QuantaAlpha reuse for license
evidence and an explicit adaptation decision. No candidate is integrated merely by appearing
in this document. See [BASELINE_PROTOCOL.md](BASELINE_PROTOCOL.md) before claiming advantage.

## Implemented after the survey

The [cost replay](COST_REPLAY.md) also uses the pinned Qlib backtest position classes
to update synthetic cash and holdings. AlphaLab supplies the dated fill and fee policy
and independently reconciles the ledger. [Component provenance](../third_party/qlib/COST_PROVENANCE.md).

The Rust `research-ic` command now calls Qlib's original `calc_ic` on synthetic inputs. The
distribution includes the fixed upstream module and MIT license. Source comparison tests
check the extracted function against that module. The runtime requires pandas, NumPy and
SciPy; the other Qlib modules are outside this worker. RD-Agent + Qlib remains a separate
baseline with RD-Agent's own dependency pin. See the [runnable example](QLIB_IC.md) and
[provenance](../third_party/qlib/PROVENANCE.md).

## Quantitative backend increment on 2026-12-15

| Component | Engineering decision and evidence |
| --- | --- |
| Factor statistics and position ledger | Reuse the existing fixed Qlib [IC](QLIB_IC.md) and [Position](COST_REPLAY.md) calls. Keep the independent Rust cash, quantity, admission and execution checks. |
| Cost-adjusted risk | Reuse [Qlib risk_analysis](../third_party/qlib/PROVENANCE.md#portfolio-risk-analysis) at the same commit. The existing portfolio CLI and MCP tool accept an optional risk report. No new dependency or model invocation is required. |
| Discovery baseline | Keep the [fixed RD-Agent and Qlib component comparison](RDAGENT_BASELINE.md) distinct from a full discovery workflow. Generated code execution and live research stay outside the synthetic boundary. |
| Portfolio optimization | Reuse [Qlib PortfolioOptimizer](../third_party/qlib/PROVENANCE.md#portfolio-optimization) for minimum variance and mean–variance with the installed SciPy stack. Its warning path returns the last iterate. Reject warnings and recheck the simulated holdings after fees and lot rounding. [Eight fixed cases](PORTFOLIO_REPLAY.md#check-one-optimized-rebalance) |
| Whole-lot allocation | Reuse [PyPortfolioOpt's greedy allocator](../third_party/pyportfolioopt/PROVENANCE.md) for a separate cash-only preview. Preserve the MIT notice and original code. Reuse the existing integer fee calculation and check the final cash, NAV and concentration. No LP package or extra solver is required. |
| Benchmark-relative optimization | Defer [Qlib EnhancedIndexingOptimizer](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/strategy/optimizer/enhanced_indexing.py#L176-L178). Its CVXPY and ECOS stack is absent here and its retry can drop the turnover limit. Require a benchmark, justified exposures and a checked no-relaxation path before enabling it. |

## Agent-callable interfaces reviewed on 2026-12-10

| Candidate | Interface found in the reviewed revision | Decision |
| --- | --- | --- |
| Microsoft Qlib | Local Python functions and a workflow CLI. No first-party MCP server was found in the inspected revision. [Qlib API and source](https://github.com/microsoft/qlib/tree/8a165037314818e6d6b93dc165841e5582063a74) | Reuse the pinned `calc_ic` and position ledger behind the [local MCP adapter](RESEARCH_TOOLS.md). MCP transport uses the [official Python SDK, v1.29.0](https://github.com/modelcontextprotocol/python-sdk/tree/v1.29.0). |
| Microsoft RD-Agent | Its agent consumes external MCP context tools. Its factor/model CLI enters a model-driven research workflow. [MCP client](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/components/agent/base.py) · [CLI](https://github.com/microsoft/RD-Agent/blob/484776c211e4fbbeef03e0ec00d6bbee7362a4f4/rdagent/app/cli.py) | Adapt a bounded proposal stage after budget and generated-code isolation controls exist. No standalone research MCP server was identified in this revision. |
| QuantConnect | The official MCP now uses a hosted endpoint, organization authorization and a paid agent node. Its tools also cover project writes and deployment. [Official MCP](https://github.com/QuantConnect/mcp-server/blob/ddb05ab0b0c2e4d1f4f680e96e8cce28a7ab9abc/README.md) | Defer the hosted connection. The [local LEAN engine](https://github.com/QuantConnect/Lean/tree/58c3d0e53eae4e39b51afab36c58bba6a5fdd680) is a separate candidate for execution-rule comparison. |
| Third-party qlib-mcp | The server accepts caller-selected paths/providers, and its factor analysis pools dates. Package metadata declares MIT, but the reviewed tree lacks a license file. [Server](https://github.com/lsj210001/qlib-mcp/blob/f8c0f09f08d47b6fc7b12b2bbf514dd36dfb5421/server.py) · [Reviewed tree](https://github.com/lsj210001/qlib-mcp/tree/f8c0f09f08d47b6fc7b12b2bbf514dd36dfb5421) | Defer direct reuse. The upstream Qlib primitives preserve the project's decision-date and hash-binding contracts. |
