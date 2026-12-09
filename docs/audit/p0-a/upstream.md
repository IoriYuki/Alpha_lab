# P0-A: upstream runtime and evidence tooling assessment

Status: **READ-ONLY AUDIT / RECOMMENDATIONS NOT ADOPTED**. Audit date: 2026-12-10
(Asia/Shanghai); upstream observations: 2026-12-09 UTC. This assesses the supplied
`AlphaLab_MCP_Agent_Architecture_Handoff_v0.1.md`, an unadopted architecture proposal.
It does not replace the existing architecture, change the six responsibility roles,
or authorize research, model calls, deployment, spending or formal Register writes.

## Recommendation

Keep the existing Rust domain authority, Site entry point, native Codex harness and
MCP adapter. Reuse the Agent Skills **format** for method packaging. Introduce neither
Agents SDK nor LangGraph during P0 merely to add agent orchestration: both overlap
with existing execution and persistence, while neither supplies AlphaLab's research
evidence, ownership, budget or adoption rules. Consider MLflow later as a rebuildable
experiment index. Defer A2A until an independently operated external agent service
actually requires interoperability.

These are source-based decisions, not integration results. No candidate was installed,
executed, connected to an account or benchmarked. Existing receipts were read, not rerun.

## Existing implementation used in this comparison

| Capability | Inspected implementation | Exact boundary relevant to reuse |
|---|---|---|
| Native text tasks | [workspace.rs](../../../src/workspace.rs), [workspace_runner.rs](../../../src/workspace_runner.rs) | Owner-bound SQLite tasks, idempotency, definition/policy digests, approval TTL, leases and one native execution. Restart marks outstanding work interrupted; this is not a resumable research graph. Cancellation is limited to awaiting-approval/queued tasks. Inherited Hooks/MCP and post-hoc tool-event rejection do not establish hostile-code isolation. |
| Synthetic persistence | [store.rs](../../../src/store.rs) | Logical tasks, approvals, audit and checkpoints; not native Codex conversations or a research/factor registry. |
| Native protocol adapter | [native.rs](../../../src/native.rs) | Injected lifecycle transport supports initialization and thread operations; rejects `turn/start`. It does not itself establish a working native research scheduler. |
| Deterministic MCP diagnostics | [server.py](../../../integrations/research_mcp/server.py), [tool contract](../../RESEARCH_TOOLS.md) | Two bounded, data-only synthetic tools call fixed Rust commands using scratch inputs. The adapter is not a durable research store or scheduler. |
| MCP/native compatibility evidence | [smoke test](../../../tests/codex_mcp_smoke.py), [historical receipt](../../evidence/research-mcp.synthetic.json) | Prior no-model-turn App Server/MCP evidence reports `codex-cli 0.172.0-alpha.2`. It is not verification of the upstream release below or native turn/resume behavior. |
| Role/method packaging | [researcher skill](../../../.agents/skills/researcher/SKILL.md), [reviewer skill](../../../.agents/skills/reviewer/SKILL.md) | Existing role instructions already use `SKILL.md` metadata. This does not establish independent audit execution or implementation of every proposed research method. |

The inspected modules do not supply the proposal's complete factor catalogue,
literature/failed-experiment search or authoritative research lifecycle. Other P0-A
inventory work determines the full project scope. A new framework cannot manufacture
those records, historical PIT clocks, dataset licences, controlled baselines or
independent validation.

## Official sources, versions and maintenance snapshot

All links below refer to the official repository identified by its project README,
not a similarly named wrapper. Release publication dates and default-branch heads
were read from GitHub metadata. Heads are maintenance observations, not selected
dependencies; recent commits do not prove stability or compatibility. The comparison
uses the listed stable release source except Agent Skills, which is commit-pinned.

| Upstream | Reviewed release / immutable source | Publication date (UTC) | Observed default-branch HEAD / commit date (UTC) | Licence text |
|---|---|---|---|---|
| OpenAI Agents SDK, Python | [v0.26.2; `24c238d`](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/README.md) | 2026-12-01 | [`d26483a`](https://github.com/openai/openai-agents-python/commit/d26483a82ca86d470f46c90f2a2631f1543c12dc), 2026-12-09 | [MIT](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/LICENSE) |
| LangGraph core | [1.3.0; `07eb85e`](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/README.md) | 2026-12-08 | [`a4d4b80`](https://github.com/langchain-ai/langgraph/commit/a4d4b8002334009a48d2f1246e552a5bc042eb91), 2026-12-09 | [MIT](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/LICENSE) |
| MLflow | [v3.18.1; `76d5d5a`](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/README.md) | 2026-12-09 | [`f451f0a`](https://github.com/mlflow/mlflow/commit/f451f0a0ddc8ab280d90f1dbc6d1d11cb9a805dc), 2026-12-09 | [Apache-2.0](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/LICENSE.txt) |
| Agent Skills specification | [commit `83021e2`](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/README.md) | No GitHub releases or tag refs returned | [`83021e2`](https://github.com/agentskills/agentskills/commit/83021e2be457a9b6679148719c1f6074f0ad975e), 2026-11-04 | [Code: Apache-2.0](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/LICENSE); [docs: CC-BY-4.0](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/LICENSE) |
| A2A protocol | [v1.0.1; `3303592`](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/README.md) | 2026-05-28 | [`bf25688`](https://github.com/a2aproject/A2A/commit/bf2568816656c17ae37eea51fc58699f6c02072b), 2026-12-09 | [Apache-2.0](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/LICENSE) |
| Codex / App Server | [rust-v0.175.0; `e238de1`](https://github.com/openai/codex/blob/e238de1bcd1053af0d24da373a37391f5dd4df63/README.md) | 2026-12-09 | [`3436831`](https://github.com/openai/codex/commit/34368316335c814f682414747902b8c30ecb27f4), 2026-12-09 | [Apache-2.0](https://github.com/openai/codex/blob/e238de1bcd1053af0d24da373a37391f5dd4df63/LICENSE) |

Agents SDK `v1.0.0-alpha.6` and Codex `rust-v0.177.0-alpha.2` appeared in the release
responses but were not used as stable baselines. LangGraph has separate core, CLI and
other package releases; the table names the core release. Codex's annotated release
tag was dereferenced to the commit above. A2A's protocol version does not pin its
separate language SDKs, which were not audited here.

## Capability and adoption matrix

Costs below are engineering/operations categories, not measured person-day estimates
or vendor quotes. P0/P1/P2 are suggested sequencing, not permission to implement.

| Capability | Existing path/evidence | Candidate reuse | Precise gap | Decision | Rationale / cost | Priority | Acceptance before introduction |
|---|---|---|---|---|---|---|---|
| Native tool/turn harness | `workspace_runner.rs`, `native.rs`, MCP smoke receipt | Codex App Server | No proven durable research turn lifecycle, cancellation or reconnect policy | **Keep / adapt first** | Existing native harness avoids a second agent runtime; protocol/version work remains | P0 read-only protocol audit; later scoped execution | Pin installed binary and schema; no-turn handshake/tool discovery first; separately test authorized turn, disconnect, cancellation and restart without duplicate domain side effects |
| Provider-neutral agent loop, handoff and HITL | Native runner, Rust approvals | Agents SDK | Provider abstraction and richer handoff may help later, but do not provide domain governance | **Defer; adapt only for a demonstrated requirement** | Medium adapter effort; higher if replacing execution. Current MCP dependency conflict and tracing policy require resolution | P1 conditional | Isolated dependency resolution; fixture-only run state/approval tests; tracing egress disabled or explicitly approved; Rust checks apply to every tool dispatch |
| Durable multi-step research graph | Existing task state / synthetic checkpoints | LangGraph | Durable graph checkpoints are not present in the inspected text runtime | **Defer; evaluate when graph recovery is required** | Medium-high integration: checkpoint schema, side-effect semantics and run-ID mapping; overlaps with SDK orchestration | P1 conditional | Restart/interrupt tests, idempotent node effects, owner boundaries, checkpoint compatibility, one authoritative research status |
| Experiment comparison/indexing | Rust receipts and local evidence files | MLflow tracking | Searchable cross-run parameter/metric/artifact index | **Adapt as an optional projection** | Medium: extra Python dependencies, separate backend/artifact store, retention and access operations | P1 after real authorized experiments exist | Round-trip evidence hashes and canonical run IDs; repeated export deduplicates; deletion/rebuild leaves authoritative receipts intact; incomparable metrics are not ranked |
| Portable research methods | `.agents/skills/` | Agent Skills format | Versioned method content and negative-case evaluation, rather than another role registry | **Reuse format; audit content** | Low dependency/operations cost; no service required | P0 | Metadata and references resolve; rules cite verified sources/version; scope and unknowns are explicit; runtime enforces permissions independently |
| Cross-organization agent delegation | Same-host roles and MCP tools | A2A protocol | No established independently operated agent endpoint, trust or SLA requirement | **Defer** | High network, identity, lifecycle, retention and remote-cost integration cost | P2 | Identify real remote service; define task ownership, per-request authorization, artifact trust, cancellation, retries and data/compute cost policy |

## Candidate details and implementation evidence

### OpenAI Agents SDK

The [README](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/README.md)
describes function/MCP tools, handoffs, guardrails, sessions and tracing.
[Human-in-the-loop documentation](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/docs/human_in_the_loop.md)
and [RunState implementation](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/src/agents/run_state.py)
provide tool approval interruptions and serialized pause/resume. Those approvals do
not establish AlphaLab's owner, definition/policy hash, expiry or budget semantics.
The [session abstraction](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/docs/sessions/index.md)
stores conversation history, not the scientific run/evidence lifecycle.

There is a concrete dependency incompatibility: the reviewed
[pyproject.toml](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/pyproject.toml)
requires Python >=3.10 and `mcp>=1.30.0,<3,!=2.0.*,!=2.1.*`; AlphaLab currently pins
[`mcp==1.29.0`](../../../integrations/research_mcp/requirements.txt). These cannot be
resolved unchanged in the same environment. This audit neither upgrades MCP nor
establishes whether an upstream advisory applies to the existing deployment.

[Tracing documentation](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/docs/tracing.md)
and [the default exporter](https://github.com/openai/openai-agents-python/blob/24c238d28c9910d78d6166a91ddb3cc3c3b2efd0/src/agents/tracing/processors.py)
show tracing enabled by default, sensitive data capture enabled by default, and an
OpenAI tracing ingestion endpoint. Adding a processor does not remove the default
exporter; replacing processors or disabling tracing must be deliberate before runs.
No trace data was sent in this assessment. Model/API use has separate credentials
and charges; the current Codex ChatGPT login is not evidence that SDK calls can use
the same entitlement. Local fixture tests could avoid model calls, but were not run.

### LangGraph

[Checkpoint documentation](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/libs/checkpoint/README.md)
describes per-superstep checkpoints, thread identifiers and pending writes.
[The interrupt implementation/documentation](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/libs/langgraph/langgraph/types.py)
states that resuming an interrupted node restarts it from the beginning. Therefore
code before an interrupt can execute again: a checkpoint does not guarantee exactly
once external submissions or writes. Rust idempotency and approval gates must remain
at domain-effect boundaries. Checkpoint data is also a deserialization trust boundary;
the upstream checkpoint documentation recommends strict/allowlisted deserialization.

The [core dependency manifest](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/libs/langgraph/pyproject.toml)
requires Python >=3.11 and adds LangChain/checkpoint/prebuilt/SDK dependencies.
[SQLite checkpoint support](https://github.com/langchain-ai/langgraph/blob/07eb85e580a8cb5611dd9a87672a84a9bb6cb39d/libs/checkpoint-sqlite/README.md)
is a separate package suitable for local use. Deterministic local graph nodes need
no model credential in principle; hosted services and model nodes introduce separate
costs. Do not migrate existing AlphaLab databases or add both LangGraph and Agents
SDK just to duplicate scheduling. If selected later, isolate graph state and map it
to canonical Rust run IDs rather than creating competing status authorities.

### MLflow

[Tracking documentation](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/docs/docs/classic-ml/tracking/index.mdx)
and [tracking API source](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/mlflow/tracking/fluent.py)
cover runs, parameters, metrics and artifacts. That is a useful evidence-index
component, not factor validity, PIT admission, independent review or formal Register
adoption. An MLflow model registry must not be treated as AlphaLab's formal Register.

The [backend store](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/docs/docs/self-hosting/architecture/backend-store.mdx)
and [artifact store](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/docs/docs/self-hosting/architecture/artifact-store.mdx)
have distinct persistence/backup obligations. Existing-directory compatibility affects
[default tracking selection](https://github.com/mlflow/mlflow/blob/76d5d5ab12004c0670d1990b21c76d685edd0f76/mlflow/tracking/_tracking_service/utils.py);
explicitly configure an isolated URI instead of relying on a default. Database upgrades
must never target an existing AlphaLab store. Local fixture logging can be self-hosted
without a vendor account; a shared server needs access controls, storage and retention.
Later integration should export immutable references and hashes, with retry/deduplication
and a rebuild path. MLflow failure must not erase or redefine the canonical receipt.

### Agent Skills specification

The [specification](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/specification.mdx)
defines `SKILL.md`, required `name`/`description`, optional metadata and bundled
references/scripts/assets. Progressive disclosure is a packaging/loading convention,
not an authorization, sandbox, budget or audit mechanism. `allowed-tools` is described
as experimental; a frontmatter declaration must not substitute for server enforcement.

Reuse this format in existing role/method directories; retain six responsibility
roles. The proposed two Research/Audit logical functions can be evaluated without
renaming roles or claiming independent execution. Method skills should point to the
existing deterministic checks and verified source rules. Do not automatically import
third-party executable skills. The official
[skills-ref README](https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/skills-ref/README.md)
explicitly says its reference library is for demonstration, not production use.
It is not a production security validator to adopt unchanged.

### A2A

The [protocol definition](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/specification/a2a.proto)
defines messages, tasks, artifacts, cancellation and subscriptions between independent
agents. [Task lifecycle documentation](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/docs/topics/life-of-a-task.md)
distinguishes working/input-required/auth-required and terminal outcomes; terminal
tasks are not resumed by merely continuing the same task. These semantics would need
explicit mapping to AlphaLab, including the difference between requested and observed
cancellation. [A2A and MCP](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/docs/topics/a2a-and-mcp.md)
describes complementary agent-to-agent and tool access roles.

[Enterprise security guidance](https://github.com/a2aproject/A2A/blob/3303592588e388e62e0f69f701af531d2f4e3991/docs/topics/enterprise-ready.md)
places authentication/authorization enforcement on implementations. An Agent Card's
advertised skill is not permission to use a dataset or tool. A2A does not make remote
execution free, local or trusted. No remote endpoint or external agent was contacted.
Without an actual independent service requirement, this would add avoidable network,
artifact validation, identity and lifecycle work to the current local architecture.

### Native Codex App Server

[The native client documentation](https://github.com/openai/codex/blob/e238de1bcd1053af0d24da373a37391f5dd4df63/codex-rs/app-server-client/README.md)
distinguishes in-process typed clients from external stdio/WebSocket JSON boundaries.
The [protocol source](https://github.com/openai/codex/blob/e238de1bcd1053af0d24da373a37391f5dd4df63/codex-rs/app-server-protocol/src/protocol/common.rs)
contains `thread/start`, `thread/resume`, `turn/start`, `turn/interrupt` and
`mcpServer/tool/call`. [App Server documentation](https://github.com/openai/codex/blob/e238de1bcd1053af0d24da373a37391f5dd4df63/codex-rs/app-server/README.md)
also records experimental capabilities. Experimental status and schemas must be checked
for the selected binary, rather than inferred from another release or the historical
AlphaLab smoke test's `experimentalApi` flag.

This is the closest native reuse path because AlphaLab already has Codex execution
and no-turn MCP integration evidence. It still needs a deliberate adapter for event
ordering, pending approvals, disconnect/reconnect, cancellation and process lifetime
before a research lifecycle can depend on it. A native conversation/thread is not a
canonical research run. Harness approvals do not replace Rust owner/hash/TTL checks.
Preserve platform trust, Hooks and protections; do not present the existing private
text runner as generated-code isolation. The upstream README supports ChatGPT sign-in
or separately billed API access; this audit changes neither authentication nor the
installed CLI. The upstream stable pin differs from the recorded local alpha version.

## Licensing, verification and remaining limits

MIT reuse requires preservation of copyright and permission notices. Apache-2.0 reuse
requires the licence and applicable notices, including change notices/NOTICE handling
where relevant; it includes a patent grant with conditions. Agent Skills documentation
is separately CC-BY-4.0: copied/adapted documentation requires attribution, licence
reference and indication of changes. These software licences do not license market
data, third-party model services or hosted accounts. Transitive dependency licences
and advisories require a separate locked-environment review before adoption.

This assessment verified official source/documents, licence texts, tag-to-commit
references and maintenance metadata through read-only GitHub access, and inspected
the local paths cited above. It did not resolve dependencies, install or execute
upstream packages, test native turns/resumption, assess hosted account entitlements,
measure performance/cost, reproduce benchmarks, or validate a scientific strategy.
No runtime, database, existing receipt or source dependency changed. Future acceptance
criteria in the matrix are requirements, not completed tests.
