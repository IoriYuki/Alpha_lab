# Recover a synthetic research run

The research workspace links to `/research-runs`. Choose a question, a built-in fixture and a budget in invocation units. Submitting returns a run ID and a digest of the frozen definition. Review the displayed definition and approve it to queue one attempt. Use the ID to retrieve the run after closing the page or restarting the service. A completed, blocked or failed receipt belongs to the original attempt.

| Recipe | Fixed calculation |
| --- | --- |
| `pit_ic_v1` | Reconstruct the synthetic point-in-time cross-section and run Qlib IC. |
| `portfolio_v1` | Replay the synthetic portfolio and reconcile its ledger with Qlib Position. |
| `pit_ic_late_v1` | Deliver a score after the decision. The existing PIT selection rules return the blocking evidence. |

The question records the purpose of the attempt. The named recipe determines the calculation. The definition binds the input bytes, compiled executable, dependency declaration, research question, policy, preflight and budget. Scientific admission remains blocked on missing evidence. Human economic judgment, live market research, independent validation and deployment belong to later stages.

## Run on the original Cloud

Build the existing release binary and install the locked Python dependencies described in [the research tool setup](RESEARCH_TOOLS.md). For a local acceptance session use an empty directory for each store.

```sh
cargo build --release --locked
alpha_session=$(mktemp -d)
target/release/alpha-lab workspace --cwd "$PWD" --port 8766 \
  --directory "$alpha_session/workspace" --research-state "$alpha_session/runs" \
  --research-agent-owner synthetic-researcher
```

Keep both directories to resume that session. The research directory has its own version marker and a database bound to the workspace credential. A directory lock permits one scheduler. The optional agent grant stays bound to one owner. Leaving out `--research-agent-owner` disables that grant. Leaving out `--research-state` disables the run endpoints. Native text execution has its own flag and stays disabled in the command above.

The server authenticates its existing Site gateway and derives the owner from its server-supplied user ID. The Site uses `ALPHA_WORKSPACE_URL` and `ALPHA_WORKSPACE_TOKEN` on the server. Enable `RESEARCH_RUN_SITE_IDENTITY=trusted-platform` only behind a verified ingress that overwrites browser identity headers. Without it, the new Site API reports that the trusted entry is unavailable. The built-worker acceptance test injects a synthetic principal on loopback.

A project MCP host can optionally set `SYNTHETIC_RUN_URL` to the bare numeric loopback origin and `SYNTHETIC_RUN_TOKEN` from the private `runs/research-agent-grant.json` file. This grants `submit_research` and `get_run_status` for the configured owner. The Site gateway credential stays out of MCP. A user approves the frozen digest through the Site.

## Approval, accounting and restart

| Request to the Rust backend | Meaning |
| --- | --- |
| `POST /v1/workspace/research/runs` | Submit `{idempotency_key,question,fixture,budget_units}`. An identical owner/key/request retrieves the stored run. A changed request under that key conflicts. |
| `GET /v1/workspace/research/runs/{id}` | Retrieve that owner's definition, status, attempts, measured use and stored outcome. |
| `POST /v1/workspace/research/runs/{id}/approve` | Submit `{definition_sha256}` to approve the initial attempt. Explicitly retry a failed or interrupted attempt by also supplying its `expected_attempt` number. |

The per-run cap is 1–10 fixed invocation units. Each owner has 10 units across runs in the same isolated store. Approval reserves one unit, claiming the attempt charges that unit, and a completed, failed, blocked or interrupted invocation keeps that charge. These units measure invocations. No inference about CPU time, API pricing or market performance follows from a unit. Repeated requests cannot spend it twice. The ledger holds up to 1,000 runs per owner and 30 approvals per run, including expired unused approvals. Reaching a cap still permits reading the existing attempts.

A queued attempt can proceed after restart while its approval is valid. Expiry before claim releases the reservation. An interrupted active attempt records its failure and prior charge. The owner may review it and authorize another attempt within the remaining budget. Retrying preserves the earlier manifest. Successful and data-blocked results remain readable by run ID. An executable or pinned-recipe change prevents silently executing a different version under an old approval.

## Verification

```sh
cargo test --locked
python3 -I -B tests/research_runs_http.py
python3 -I -B tests/test_research_run_tools.py
node tests/research_runs_site_smoke.mjs /absolute/path/to/target/release/alpha-lab /absolute/path/to/built/site --codex
```

The Site smoke uses the full Site checkout with its pinned Node dependencies and a production-mode local build. Set `ALPHA_BROWSER_EXECUTABLE` when using a system Chromium with its sandbox enabled. With `--codex`, a real Codex App Server submits through the restricted MCP grant, the browser approves as the fixture owner, and a second MCP session retrieves the same completed run. The test maps the Site’s fixed HTTPS service origin to the actual loopback Rust process. This verifies the application path with a synthetic login and local transport. Hosted login, production D1, deployment and scientific adoption require separate evidence. [Acceptance receipt](evidence/research-runs.synthetic.json)
