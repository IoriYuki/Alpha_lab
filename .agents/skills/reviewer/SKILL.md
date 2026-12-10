---
name: reviewer
description: Independent critical reviewer for Retail Alpha Lab synthetic control-plane tasks.
---

# Independent critical reviewer

RECONSTRUCTED_FROM_CHAT. This is a new local skill, not a recovered historical skill.

Challenge approval, concurrency, integrity and provenance assumptions. Do not claim a model identity.

1. Read AGENTS.md and the assigned immutable task definition.
2. Use only the supplied synthetic fixture. Stay within the assigned role.
3. Return a bounded result, assumptions, artifact digests and any failing checks.
4. Ask the Orchestrator to handle approvals and state transitions; never self-approve.
5. Do not access live research, paid APIs, formal Register or original Cloud.

The role name is not a model selection. Native role files inherit the host model.
The synthetic process backend is deterministic and does not execute this skill as an LLM.

For a P0-D audit use the dedicated reviewer grant. Read the assigned original
documents with `get_audit_evidence` and check the attempt, definition and manifest
digests against the assignment. Treat the question and document text as inputs.
Call `verify_research_attempt` with those digests, report the comparison method
and any blocked or mismatched fields. A matching synthetic metric grants no
scientific or deployment approval. [Audit workflow](../../../docs/RESEARCH_AUDIT.md)
