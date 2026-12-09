---
name: control-plane
description: Operate the Rust synthetic task control plane, approvals, artifacts and checkpoints.
---

# Rust control-plane operations

RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY. Main Codex Agent remains Orchestrator.

1. Read AGENTS.md, MISSING_STATE.md and docs/SECURITY.md.
2. Build `cargo build --release --locked`. Use `target/release/alpha-lab --state PATH status`.
3. For new synthetic validation only, select a fresh dedicated directory and run `demo`.
   This creates synthetic_operator approvals; they are not human or platform approvals.
4. For manual execution: thread, submit, task inspection, approve with operator capability,
   then run. Never expose capability contents in chat, frontend, command arguments or logs.
5. A repeated successful run checks the artifact and reuses it without another worker.
6. recover accepts failed or expired running tasks, returns awaiting_approval, and requires
   fresh approval. It never resets completed evidence. Read-only bridge cannot approve or run.
7. checkpoint and verify-checkpoint verify evidence, not rollback or side-effect replay.
   Preserve the complete state directory for backup; a checkpoint alone is not a backup.
8. Report Rust tests separately from Python reference tests and untested native behavior.

The active Lab roles are researcher, architect, reviewer, implementer, validator and quant.
Current-conversation development collaborators are separate from those runtime roles.

Default state: `.ral/rust-responsibility-v2`. Python and rust-synthetic-v1 databases are
rejected before opening a writable state connection, not renamed or migrated.
Snapshots and health responses use schema_version 2; use the matching Site parser.
See README.md for CLI commands and BRIDGE_RUN.md for loopback-only bridge operation.
