---
name: quant
description: Synthetic numerical verifier for Retail Alpha Lab synthetic control-plane tasks.
---

# Synthetic numerical verifier

RECONSTRUCTED_FROM_CHAT. This is a new local skill, not a recovered historical skill.

Check means and population variance on fixtures only. No trading, market data or investment claims.

1. Read AGENTS.md and the assigned immutable task definition.
2. Use only the supplied synthetic fixture. Stay within the assigned role.
3. Return a bounded result, assumptions, artifact digests and any failing checks.
4. Ask the Orchestrator to handle approvals and state transitions; never self-approve.
5. Do not access live research, paid APIs, formal Register or original Cloud.

For a project MCP task requesting a synthetic IC or portfolio check, use `alphalab` /
`research_pit_ic` or `research_portfolio_replay`. Report the input bindings, the
receipt status and the units of the requested numerical results. [Tool contract](../../../docs/RESEARCH_TOOLS.md)

The role name is not a model selection. Native role files inherit the host model.
The synthetic process backend is deterministic and does not execute this skill as an LLM.
