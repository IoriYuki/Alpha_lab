# Call AlphaLab's Qlib computations from an agent

The project registers one local MCP server, `alphalab`. By default it exposes two operations
over stdio. A tool request passes through the same Rust input and evidence checks as a
CLI request, then uses pinned Microsoft Qlib code for the calculation.

For isolated evidence reads, launch the same server with `--evidence-role
researcher` or `--evidence-role reviewer`. Each process exposes one tool,
`get_run_status` or `get_audit_evidence`, respectively. The Rust service issues
two distinct GET-only credentials when started with `--research-evidence-readers`,
a research owner and a different audit reviewer. Supply each process with its own
token in `ALPHALAB_EVIDENCE_TOKEN` and the loopback origin in `ALPHALAB_EVIDENCE_URL`.
Restarting the Rust service without the option disables both reader grants.
[Configuration, fixture and evaluation cases](RESEARCH_AGENT_EVAL.md)

An explicitly configured catalog adds three read-only tools to that session. They read
persisted rows through the Site API. [Catalog configuration and result types](FACTOR_CATALOG.md)

| MCP tool | Input documents | Bundled synthetic example |
| --- | --- | --- |
| `research_pit_ic` | Query, decision-date roster, scores and total-return prices | Three observations, Pearson IC 0.9607689228305228 and Rank IC 1. [PIT contract](PIT_IC.md) |
| `research_portfolio_replay` | Query, decision-date rosters in order, scores and quotes | Three decisions, terminal cash 2,070 minor units from 2,000, maximum drawdown 10.5% at the specified valuation times. [Portfolio contract](PORTFOLIO_REPLAY.md) |

The portfolio tool also accepts `{"qlib_risk":true}` with the bundled inputs
or alongside the original `input` object. A strict boolean opts into
[Qlib after-fee risk statistics](PORTFOLIO_REPLAY.md#optional-qlib-risk-analysis).
The default response and the two-tool inventory are unchanged. Test the
complete local App Server → MCP → Rust → Qlib path with
`python3 -I -B tests/codex_mcp_smoke.py --qlib-risk` without a model turn.

## Start a client

From the checkout root on Linux, use Rust 1.85 or later, GNU timeout and Python 3.12.
Build the trusted binary and install the fixed worker and MCP dependencies into a virtual
environment. Keep the environment's `python3` first on the client's `PATH`.

```sh
cargo build --release --locked
python3 -m pip install -r workers/qlib_ic/requirements.txt -r integrations/research_mcp/requirements.txt
```

Start Codex from the checkout root with the trusted project's normal configuration.
The entry in [.codex/config.toml](../.codex/config.toml) makes both tools available to
a new project session. A sample request for a project agent is “用内置合成样例调用
`research_pit_ic`，报告观测数、Rank IC 和证据状态。”

For another stdio MCP client, configure the absolute path to the prepared Python
interpreter as its command, and supply these arguments separately:

```text
-I
-B
/absolute/Alpha_lab/integrations/research_mcp/server.py
```

The default Rust binary is `target/release/alpha-lab` in the checkout containing
the server. A host can set an absolute alternative with `--binary`. The tool request
schema accepts only synthetic data. No network listener, account or API token is required.

## Requests and results

After `initialize` and `tools/list`, the following `tools/call` runs the bundled PIT sample.
Change the tool name to run the portfolio sample.

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"research_pit_ic","arguments":{}}}
```

For supplied inputs, send one `input` object containing all the fields for that tool.
Each field holds the original UTF-8 JSON document as a string. Preserve whitespace,
line endings and final newlines so that hashes in the query still match the source.

- PIT IC uses `query_json`, `roster_json`, `scores_json` and `prices_json`.
- Portfolio replay uses `query_json`, `rosters_json` (an ordered array of 1–8 strings),
  `scores_json` and `quotes_json`.
- Omitting `input` or sending `null` selects the complete bundled example.
  An empty object, partial inputs, unknown fields and file paths are rejected.
- The decoded query limit is 64 KiB and the total decoded input limit is 512 KiB.
  The server runs up to two calls at once and gives each Rust command 30 seconds.
  These application limits apply after receipt by the local SDK. Use a trusted client.

The MCP response contains the Rust receipt in `structuredContent`, plus JSON text.
Use `status` to distinguish `computed` from `blocked`. For example, a missing required
score yields a normal blocked receipt with its reason. Invalid inputs, hash mismatches
and worker errors yield MCP errors. Both normal statuses retain `synthetic_only: true`,
`research_validated: false` and `deployment_permitted: false`. Calls use disposable
scratch files. They do not require a research database or write a formal Register entry.

## Verify in the checkout

```sh
python3 -I -B tests/test_research_mcp.py
python3 -I -B tests/codex_mcp_smoke.py
```

The first check uses the official MCP SDK client and compares whole receipts with the
Rust CLI. The second requires a local Codex CLI with `mcpServer/tool/call` support.
It starts an ephemeral App Server thread with an isolated profile and the same MCP
registration, discovers both tools and calls each. It never sends a model turn.
The Site workspace text runner continues to enforce its existing tool-use policy.
The receipt records the scope and versions actually tested. [Verification receipt](evidence/research-mcp.synthetic.json)

An optional owner-scoped grant adds `submit_research` and `get_run_status` for persisted synthetic runs. The user reviews the definition and approves attempts in the research workspace. [Recoverable runs](RESEARCH_RUNS.md)

## Inspect datasets and archived results

Set `ALPHALAB_RESEARCH_READ_TOOLS=1` on a trusted local MCP host to inspect the release's embedded dataset metadata with `list_datasets` or evaluate a draft with `check_data_admission`. With an owner run grant, `get_backtest_results` also reads one explicitly named stored attempt (`run_id`, `attempt`). It returns the archived manifest and result digests. An earlier failure remains readable after a later success.

An attempt with a measured execution also returns `resource_usage`. Its
manifest binds the worker exit states, CPU microseconds and elapsed nanoseconds.
Using the same run and attempt after a restart returns the stored observation.
Older and interrupted attempts retain their original manifests.
[Measurement scope](RESEARCH_RUNS.md#measured-resource-use-for-an-attempt)

`alpha-lab research-datasets` lists exactly the same registry used by the Rust worker, including the distinct derived score and query digests for the late fixture. The catalog supplies metadata only. A preflight receipt reports the status of its declarations; real data rights and research adoption require separate evidence.

For a reported availability time, pass `{"mode":"synthetic_panel_clock_check","fixture":"pit_ic_late_v1"}`
under `input` to `check_data_admission`. A researcher can request the same row-level
evidence by setting `include_source_clocks` on `plan_research`. [PIT source-clock contract](RESEARCH_ASOF.md#compare-a-panels-reported-availability-with-the-source-clocks)

## Search prior runs

For an owner with an existing run grant, setting `ALPHALAB_RESEARCH_HISTORY_TOOLS=1`
adds `search_research`, `compare_factors` and `search_factor_history` for prior synthetic attempts. These tools
read from the original ledger. [Arguments, examples and scope](RESEARCH_HISTORY.md)

## Inspect an assigned synthetic audit

For a reviewer session, set `RESEARCH_AUDIT_URL` to the Rust service's bare numeric
loopback origin and supply its dedicated `RESEARCH_AUDITOR_TOKEN`. The service binds
the credential to the reviewer and checks assignment. Keep this credential in the
reviewer's host configuration. If either setting is absent or invalid, the audit
tools stay unavailable. The other MCP tools retain their own configuration.

1. Call `get_audit_evidence` with the assigned `review_id` and examine the returned
   archived synthetic documents and their digests.
2. Call `verify_research_attempt` with the same `review_id`, `definition_sha256`
   and `manifest_sha256`. The backend verifies the bound attempt and supplies the
   immutable outcome. A completed check has `status: reviewed`. Its `verdict` can
   be `matched`, `mismatch` or `blocked`. Repeat the same request to read the
   recorded check.

The tools accept no role, actor, local path, external URL, or free-text verdict.
The outcome concerns the archived synthetic attempt and grants no research,
adoption, Register or deployment permission.

Set `ALPHALAB_BASELINE_TOOLS=1` to expose `compare_upstream_fixture` when the
pinned comparison adapter is present. It runs the fixed bundled synthetic IC
fixture and returns coefficient differences, source bindings and zero model and
paid API costs. Pass the optional boolean `measure_resources` to include each
component process's observed user CPU, system CPU and elapsed time. The fixed
fixture and both executable choices remain host-owned. [Measurement scope](RDAGENT_BASELINE.md#measure-the-two-component-processes)

Both calculation paths share the
same pinned upstream Qlib implementation. The tool reports component agreement
and an RD-Agent coverage check. A full RD-Agent workflow and a controlled
baseline study remain unrun.

A trusted host can expose `get_factor_grid` with `ALPHALAB_RESEARCH_GRID_TOOLS=1` and the existing owner-bound `SYNTHETIC_RUN_URL` / `SYNTHETIC_RUN_TOKEN` grant. The tool reads one study key from the local backend. It returns all three settings, including missing rows, and reports which metrics can be calculated from archived attempts. [Study and approvals](RESEARCH_RUNS.md)

The grid switch and owner grant also expose `get_factor_grid_outcomes`. Supply the
same `study_key` to see how many runs were registered, how many attempts were
charged, which slots received a matching independent review, and how many
distinct weight classes those reviews cover. Each cost ratio identifies its
numerator and denominator. [Outcome contract](RESEARCH_RUNS.md#count-independently-checked-grid-candidates)

For approved IC component arms, enable `ALPHALAB_COMPONENT_STUDY_TOOLS=1` with
the owner run grant. `get_component_comparison` reads the archived reference
and current arms by `study_key`. Their run IDs also work with `get_run_status`.
The comparison uses the two original attempts and starts no numerical workers.
[Component study contract](RESEARCH_RUNS.md#archive-the-rd-agentqlib-component-comparison)

With the same grant and switch, `get_component_campaign` reads the six possible
slots for one owner's enrolled campaign. It shows whether each arm can submit
its next round and how much CPU and elapsed time it has left. Supply
`component_campaign` on `submit_research` to enroll a slot before approval.
[Submission example and budget rules](RESEARCH_RUNS.md#share-a-resource-budget-across-component-rounds)

The existing `check_data_admission` accepts the optional `synthetic_source_admission` mode for the bundled source/roster pair, with an explicit decision cutoff and use time. It returns the four source checks and exact evidence references. Omitting `input` retains the draft contract preflight. [Input and evidence](RESEARCH_ASOF.md#source-admission)

`ALPHALAB_BASELINE_PLAN_TOOLS=1` enables the read-only `check_baseline_plan` on a trusted local host. It checks two planned arms against the bundled synthetic source and pinned comparator. The plan check requires no run credential or model call. [Example and scope](BASELINE_PROTOCOL.md#check-the-proposed-arms-before-execution)

## Inspect the frozen portfolio order test

On the trusted local host, enable both `ALPHALAB_RESEARCH_READ_TOOLS=1` and
`ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS=1` to expose `inspect_portfolio_orders`.
It takes no arguments and computes the three registered synthetic paths through
the Rust CLI. Each case identifies the original inputs, intervention and
Qlib ledger proof. Report the confirmed fraction and the fully known rate
separately, and keep unknown, unreached and unassessed intentions in the
denominator. [Orders and counting rules](PORTFOLIO_REPLAY.md#audit-the-denominator-of-the-synthetic-order-test)

The MCP command has a 30-second overall timeout. If the transport fails or the
whole command times out, the caller receives a tool error without order counts.
When the Rust command returns a receipt, all 18 intentions are present, including
any case whose numerical worker failed.

With both order-test flags and an owner-bound run grant,
`get_portfolio_order_evidence(run_id, attempt)` reads one approved terminal
portfolio attempt. The MCP adapter also opens the same owner's archived run
to check the selected attempt, approval, result and each projected order or
block against the originals. The returned fields include the original digests
and mark unavailable counts as null. Cite the attempt number when a
run has retries. [Archived order contract](RESEARCH_RUNS.md#read-the-orders-recorded-for-one-approved-portfolio-attempt)

## Check a synthetic portfolio proposal

Set `ALPHALAB_PORTFOLIO_OPTIMIZER_TOOLS=1` for the general project MCP
server before starting the session. This adds `research_portfolio_optimize`
to the default tools. It needs no catalog, grant or owner database. Isolated
evidence roles retain their single read tool. No Lab model turn is needed.

Pass `{"case":"gmv"}`, substituting any of the eight registered
[case names](PORTFOLIO_REPLAY.md#check-one-optimized-rebalance). Only `gmv` and
`mvo` accept an optional integer `capital_minor` for a separate
[cash-only estimate](PORTFOLIO_REPLAY.md#cash-only-lot-estimates), for example
`{"case":"gmv","capital_minor":10000}`. This value never changes the approved
recipe. The tool accepts no path, price, constraint override or command.

```bash
target/release/alpha-lab research-portfolio-optimize --plan-only
target/release/alpha-lab research-portfolio-optimize --case tight_turnover
target/release/alpha-lab research-portfolio-optimize --case gmv --capital-minor 10000
python3 -I -B tests/codex_mcp_smoke.py --optimizer
```

Only `computed` carries a non-null `result`. Report the `reason` of a
`blocked` case even when the ledger verified every simulated fill. MCP checks
the pinned protocol, sources, fixed ledger facts and runtime. For these
interior solutions it checks objective stationarity and rederives lots and
post-fee limits. A missing executable, solver error, unexpected numerical
path or inconsistent receipt yields a tool error without a portfolio.
These checks complement the independent analytic tests. They do not constitute
an owner-approved attempt or a separate reviewer's research decision.

When present, `capital_preview.status` is `estimated` or `blocked`. Only the
former has an `estimate`. Its cash, fees, lot counts and NAV are separate
from the rebalance. For durable work use [plan, submit, approve and compare](RESEARCH_RUNS.md#select-and-compare-portfolio-optimizers).
That workflow stores the eight fixed cases only. Its comparison uses the two
archived attempts and never invokes either allocator.

## Check two levels of synthetic liquidity

In a general MCP session, `ALPHALAB_PORTFOLIO_DEPTH_TOOLS=1` adds
`research_portfolio_depth` independently of the optimizer tool. It accepts
`{"case":"gmv","scenario":"reference","capital_minor":4810}`. The scenario
and capital default to `reference` and 10,000. Check the outer status first.
The initial cash estimate can succeed while the simulated entry is blocked.
[Setup, six scenarios, limits and receipt fields](PORTFOLIO_DEPTH.md)
