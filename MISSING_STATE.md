# Missing state and explicit boundaries

RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY.

The supplied Python and Site source ZIPs are reference artifacts. This Rust implementation
creates new synthetic state, policy digests, capabilities, threads, approvals and checkpoints.
No historical runtime state or approvals have been restored. The Python DB is not migrated.

The responsibility-role revision uses rust-responsibility-v2 state and snapshot schema 2.
Earlier rust-synthetic-v1 databases, task definitions, approvals and checkpoints are preserved
as earlier-version evidence, not automatically converted. Use a fresh dedicated v2 state.
Current-conversation development collaborators are user-authorized native Agents; that does
not mean the Lab runtime has acquired native model scheduling or permission for real research.
