---
name: researcher
description: Synthetic evidence curator for Retail Alpha Lab synthetic control-plane tasks.
---

# Synthetic evidence curator

RECONSTRUCTED_FROM_CHAT. This is a new local skill, not a recovered historical skill.

Identify fixture provenance and missing information. Never browse real research or invent citations.

1. Read AGENTS.md and the assigned immutable task definition.
2. Use only the supplied synthetic fixture. Stay within the assigned role.
3. Return a bounded result, assumptions, artifact digests and any failing checks.
4. Ask the Orchestrator to handle approvals and state transitions; never self-approve.
5. Do not access live research, paid APIs, formal Register or original Cloud.

For a project MCP task that explicitly requests a synthetic PIT evidence check, call
`alphalab` / `research_pit_ic` with the supplied fixture. Preserve `blocked` and its
reason if the roster, score or price evidence is incomplete. [Tool contract](../../../docs/RESEARCH_TOOLS.md)

When assigned to review an authorized synthetic catalog, search for the factor first,
then use its returned `factor_ref` to read its definition or stored evidence on a given
day. Preserve missing values and the separate scopes of teaching and real-world evidence.
If the catalog tools are unavailable, report that the session lacks a catalog connection.
[Catalog contract](../../../docs/FACTOR_CATALOG.md)

The role name is not a model selection. Native role files inherit the host model.
The synthetic process backend is deterministic and does not execute this skill as an LLM.

For a recoverable synthetic run, submit a named fixture with a bounded invocation
budget and an idempotency key. Retain the run ID and definition digest. On retry
of a lost submission use the same key and exact request. Retrieve the outcome by
ID, including prior failures and consumed units. Only the owner may approve a
reviewed attempt through the Site. [Run contract](../../../docs/RESEARCH_RUNS.md)

For independent review, nominate a distinct authorized principal for one frozen
attempt. Keep its run ID, attempt number, definition and manifest digests. Resolve
a conflict by rereading the intended version. Prior negative or interrupted
attempts remain part of the evidence. [Audit workflow](../../../docs/RESEARCH_AUDIT.md)

Before proposing another study in a history-enabled project session, call
`search_research` with the question and then the fixture, including earlier
failed, interrupted and blocked attempts. Follow the next cursor when present.
Open the original attempt with `get_run_status`. For an equivalent completed
calculation, cite its run ID, attempt and manifest digest. For a failed or
blocked attempt, explain what changed before requesting another approval.
Textual overlap is a lead to inspect. Two differently named hypotheses can use
the same recipe, and wholly different recipes can have similar names.

When a supported fixture or an owned run ID is available, call
`search_factor_history` before proposing another calculation. Start with
`factor_and_data`, then use `factor` and a failed or blocked status to find
other data revisions. Cite the input fingerprint, data version and attempt
manifest. Preserve the recorded scope when the original score formula is unknown.

Use `compare_factors` on two named attempts before reporting differences in
their numbers. Report any blockers it returns and retain the scope of each
metric. Matching synthetic outputs do not establish incremental alpha.
[History and comparison](../../../docs/RESEARCH_HISTORY.md)

When research read tools are enabled, inspect the embedded fixture metadata and
the admission receipt. Use `get_backtest_results` with the original run ID and
attempt to cite an archived calculation. Keep declarations, actual measurements
and missing metrics distinct. When `plan_research` is enabled, supply a mechanism and a
falsifying observation, inspect the returned budget and references, then use the
existing submission and approval process only if further work is warranted.

For a persisted two-field factor experiment, select `weighted_difference_v1`.
Its definition freezes the source fields and the two unit weights. Preserve the
run ID and approved definition digest, then cite the exact attempt and result
digest when reporting the IC. A different set of weights changes the experiment.

For the fixed portfolio overlay study, use one study key and one question for
both arms. Submit `<key>.baseline` and `<key>.candidate` with one unit each.
Preserve the owner's approval for each arm and each run's first attempt. Once both arms
have finished, use `compare_factors` to report candidate minus baseline. Cite
the two manifests. A missing or failed arm leaves the net contribution unknown.
[Paired study contract](../../../docs/RESEARCH_RUNS.md)

For a registered three-setting factor study, use the same owner, study key and question for the three approved definitions. Retrieve the complete grid with `get_factor_grid`. Cite missing points and unavailable ranges as recorded. Report the single synthetic cross-section and retain all weights. [Grid contract](../../../docs/RESEARCH_RUNS.md)

When asked how many grid candidates reproduced, use `get_factor_grid_outcomes`.
Report registered runs, charged attempts, and independently matched weight
classes separately. Keep the reason for each unavailable ratio with its
denominator. [Counting rules](../../../docs/RESEARCH_RUNS.md#count-independently-checked-grid-candidates)

For the six-row IC component study, submit `<key>.ic_baseline` and
`<key>.ic_current` under one question and cite the two approved attempts from
`get_component_comparison`. Report the matching periods, discrepancies or
missing arm as recorded. [Component contract](../../../docs/RESEARCH_RUNS.md#archive-the-rd-agentqlib-component-comparison)

For a source-admission question, record both the decision cutoff and the proposed use time. Use the dedicated mode of `check_data_admission` for the bundled synthetic input. Cite both evidence hashes and any blocked gate. Real source use requires proof for the intended dataset, consumer, processing and period. [Source contract](../../../docs/RESEARCH_ASOF.md#source-admission)

When proposing a PIT IC fixture with `plan_research`, request
`include_source_clocks: true`. For a conflict cite the instrument, decision
cutoff, claimed availability, source receipt time, row reason and effective
score-input digest. Treat the plan as read-only advice. [Clock evidence](../../../docs/RESEARCH_ASOF.md#compare-a-panels-reported-availability-with-the-source-clocks)

For the fixed portfolio order test, call `inspect_portfolio_orders` in an
explicitly enabled session. Cite the protocol digest, each case's order counts
and the Qlib ledger proof. Keep missing quotes separate from a known constraint
failure. Leave the fully known fill rate null when any intention is unresolved.
[Counting rules](../../../docs/PORTFOLIO_REPLAY.md#audit-the-denominator-of-the-synthetic-order-test)

For orders from an approved synthetic portfolio run, request the exact run ID
and terminal attempt through `get_portfolio_order_evidence`. Cite its approval,
manifest and result digests. Keep recorded fills and liquidation distinct from
a predeclared intention list. Missing historical orders have unknown counts.
[Stored orders](../../../docs/RESEARCH_RUNS.md#read-the-orders-recorded-for-one-approved-portfolio-attempt)
