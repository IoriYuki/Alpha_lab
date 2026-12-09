# P0-A engineering verification receipt

- Scope: `engineering audit`.
- Provenance: RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY.
- Verification date: 2026-12-09 UTC (2026-12-10 Asia/Shanghai).
- Verification window: approximately 16:52–16:55 UTC.
- Checkout: `/workspace/Alpha_lab-mcp`.
- Branch: `feature/research-mcp`.
- HEAD observed: `28875179b9c0b3d531e3dde0fd8ba328960de081`.
- At the initial and final pre-report observations, `git status --short` was empty.
- This audit agent changed only this report. Existing source, tests, fixtures, databases and earlier receipts were not edited. Cargo's existing `target/` cache was used.

## 1. Authority and limits

Read the supplied attachment:

`/workspace/attachments/e8da531f-d7d9-45e4-9263-6320d6607ef4/AlphaLab_MCP_Agent_Architecture_Handoff_v0.1.md`

Its SHA-256 is `3c066abd77b0e8332671b81c0e93e13f4e368c741cebdd9296e88355c3217625`. It is a proposed architecture/development assessment, not an adopted production baseline. Sections 11–12 request P0-A first and distinguish it from later P0-B/C/D acceptance.

Read the checkout's `AGENTS.md` and the applicable existing security/state boundaries. The latest repository rule permits two local synthetic diagnostics in a trusted project MCP session; it does not authorize production research, a remote MCP deployment or real model execution.

This receipt records new, deliberately narrow checks of existing code. It does not inherit earlier full-suite pass counts. All stateful checks used newly allocated temporary directories. No original database, Site/D1, formal Register, remote business API, paid service or model was used. No dependencies were installed and no protection or authentication configuration was changed.

**Result:** the selected checks passed: **3 MCP tests, 7 individually selected Rust unit tests, and 14 HTTP assertion groups**. These are distinct granularities, not a claim that a full project suite passed.

**P0-B remains separate:** discovery found exactly the two existing synchronous tools, `research_pit_ic` and `research_portfolio_replay`. These are not three P0-B read-only domain tools, and this audit does not satisfy or declare P0-B acceptance.

## 2. Environment and fingerprints

| Component | Observed version/value |
|---|---|
| OS | Linux 6.18.64 x86_64, glibc 2.41 |
| Rust crate | alpha-lab 0.1.0 |
| cargo | 1.100.1 (3acc79c0c 2026-11-05) |
| rustc | 1.100.1 (20ddd0171 2026-11-25) |
| Python | 3.12.14 |
| Official MCP Python SDK | 1.29.0 |
| pandas | 2.2.3 |
| NumPy | 2.3.5 |
| SciPy | 1.17.0 |

| File relative to checkout | SHA-256 |
|---|---|
| `Cargo.lock` | `725556aed061630d33f31f105326b7b9d8c6aeb7c348fd85a5270d3b548ccf03` |
| `target/release/alpha-lab` | `ad9ca6535d64413447ec90f5a77c4b8abb0e8df83eece036a9390d77b8021177` |
| `integrations/research_mcp/server.py` | `fab878ac5c78a76cbe02aaf92368cb4cb920ba6535e94e773ce821917ab37353` |
| `tests/test_research_mcp.py` | `4f760383afa1764e09a215fc9b6b22b91e71928774f70ad5a7598fe9e9d62109` |
| `src/workspace.rs` | `5a8d2fad1a5de320bc8721ae92d820562ac6eaf4b47085c3494b31edbacf9fd0` |
| `src/store/tests.rs` | `9a9824e6711e9c83ec90de1447cd17a5cceb0e4e192cf75375de45645185e7db` |

The release executable, MCP server and MCP test fingerprints were read before and after the checks and were identical. `.ral/` did not exist in this checkout at the final check. The MCP tests also independently compared checkout runtime metadata and owned fixture bytes.

Version discovery initially invoked the Rust shims without their private toolchain environment and returned “no default is configured.” Correcting the command environment below succeeded; no `rustup default`, download or installation was performed. This was an environment probe issue, not a failed product test.

All commands below were run with working directory `/workspace/Alpha_lab-mcp`. Rust version commands:

```bash
CARGO_HOME=/workspace/.alphalab-rust/cargo RUSTUP_HOME=/workspace/.alphalab-rust/rustup /workspace/.alphalab-rust/cargo/bin/cargo --version
CARGO_HOME=/workspace/.alphalab-rust/cargo RUSTUP_HOME=/workspace/.alphalab-rust/rustup /workspace/.alphalab-rust/cargo/bin/rustc --version
```

Package versions were read through Python's `platform.python_version()` and `importlib.metadata.version()`, not inferred from a lockfile alone. The release binary was reused rather than rebuilt.

## 3. Official MCP stdio discovery, CLI equality and rejection

Relevant existing paths:

- `integrations/research_mcp/server.py`
- `tests/test_research_mcp.py`
- `examples/research/pit-ic/`
- `examples/research/portfolio/`

Complete selected-test command:

```bash
python3 -I -B tests/test_research_mcp.py ResearchMcpTests.test_initialize_lists_only_the_two_research_tools ResearchMcpTests.test_default_fixtures_match_complete_real_cli_receipts ResearchMcpTests.test_wrong_digests_and_unknown_query_fields_are_errors_then_recover
```

Observed result:

```text
test_initialize_lists_only_the_two_research_tools ... ok
test_default_fixtures_match_complete_real_cli_receipts ... ok
test_wrong_digests_and_unknown_query_fields_are_errors_then_recover ... ok
Ran 3 tests in 7.370s
OK
```

These tests start the actual local server through official `stdio_client` / `ClientSession`, initialize each session and list tools. The server command is `python3 -I -B <checkout>/integrations/research_mcp/server.py --binary <checkout>/target/release/alpha-lab`; no listening MCP network service is created.

Verified in this run:

1. Exactly the two named tools are discovered, with optional `input` object schemas.
2. Both no-argument fixture calls return `computed`; their complete JSON receipts equal separately invoked real CLI receipts, not mocked function results.
3. For both tools, a wrong score snapshot hash and an unknown query field return MCP errors.
4. `list_tools` and valid tool calls continue to work in the same session after those errors.
5. Test-owned input files, checkout fixture hashes and runtime metadata remain unchanged; the CLI references explicitly use a temporary state sentinel.

This is evidence for local adapter discovery, deterministic adapter/CLI agreement and these rejection paths. It does not establish remote authentication, external user identity, tool-level RBAC, durable research run IDs, research approval or research adoption.

The other four MCP tests (including explicit repeated inputs, legitimate blocked results, path/partial-input rejection and oversize limits) were **not rerun in this audit**. Their previous receipts are historical, not added to this run's count.

## 4. Representative approval, identity, idempotency and recovery checks

Inspected test implementations before selection. All selected test setups allocate `tempfile` directories. They exercise local SQLite and deterministic fixture execution; they do not call `workspace_runner::execute` or start Codex.

Complete command:

```bash
for alpha_audit_case in workspace::tests::identity_digest_and_idempotency workspace::tests::expiry_restart_and_single_instance store::tests::requires_operator_and_approval store::tests::task_idempotency_and_conflict store::tests::failed_execution_recovery_needs_new_approval store::tests::active_lease_cannot_recover_but_expired_can store::tests::successful_retry_does_not_spawn
do
  CARGO_HOME=/workspace/.alphalab-rust/cargo RUSTUP_HOME=/workspace/.alphalab-rust/rustup /workspace/.alphalab-rust/cargo/bin/cargo test --locked --offline --lib "$alpha_audit_case" -- --exact || exit "$?"
done
```

Observed: each command exited 0 and reported `1 passed; 0 failed; 66 filtered out`. Seven selected cases passed; the other 66 library cases were excluded on each invocation.

| Selected existing test | Evidence established by its assertions |
|---|---|
| `workspace::tests::identity_digest_and_idempotency` | Same owner/key returns the same task; changed content conflicts; another owner cannot read/approve it; wrong reviewed digest fails; repeated approval does not extend expiry; cancelled work is not claimed. |
| `workspace::tests::expiry_restart_and_single_instance` | Exclusive service lock refuses a second instance; expired approval is not claimed; recovery marks a claimed task interrupted; its stale lease cannot finish it. |
| `store::tests::requires_operator_and_approval` | No execution before approval; wrong operator capability fails; valid approval permits a deterministic synthetic mean calculation. |
| `store::tests::task_idempotency_and_conflict` | Identical task submission reuses the ID; conflicting content and cross-thread reuse of that global key fail. |
| `store::tests::failed_execution_recovery_needs_new_approval` | Simulated worker failure recovers to a state that still refuses execution until new approval; the subsequent synthetic attempt is counted as attempt 2. |
| `store::tests::active_lease_cannot_recover_but_expired_can` | Active execution cannot be recovered; an intentionally expired synthetic lease can; interrupted status and fresh-approval requirement are preserved. |
| `store::tests::successful_retry_does_not_spawn` | Retrying a completed valid task reuses its result without invoking the supplied worker callback and without adding a worker. |

The two state families retain their existing different semantics: workspace idempotency is owner-scoped, while this synthetic Store test enforces a global task key. Their passing tests do not prove a shared research job model across MCP, workspace and Store.

Recovery was tested through explicit fixture failure/expiry and existing recovery methods, **not** through a new host crash, real model interruption or cross-host resume exercise.

## 5. Actual loopback HTTP boundary with execution disabled

The existing `tests/workspace-contract.mjs` was inspected but deliberately **not executed**: it passes `--enable-execution` and requires a successful real Codex task. That exceeds this engineering audit's scope.

Instead, the following complete inline command started only this audit's own Rust loopback service in a fresh temporary directory, omitted `--enable-execution`, used fixed synthetic owner identities, and terminated the process in `finally`. The temporary capability was read only from that new directory, never printed, placed in a command argument or saved in this receipt. `http.client` connected directly to 127.0.0.1, without an environment HTTP proxy.

```bash
python3 -I -B - <<'PY'
import http.client
import json
from pathlib import Path
import selectors
import subprocess
import tempfile

root = Path('/workspace/Alpha_lab-mcp')
binary = root / 'target/release/alpha-lab'
checks = []
def check(name, condition):
    assert condition, name
    checks.append(name)

with tempfile.TemporaryDirectory(prefix='alphalab-p0a-workspace-') as temporary:
    runtime = Path(temporary) / 'runtime'
    with tempfile.TemporaryFile(mode='w+') as errors:
        process = subprocess.Popen(
            [str(binary), 'workspace', '--directory', str(runtime),
             '--cwd', str(root), '--port', '0'],
            stdout=subprocess.PIPE, stderr=errors, text=True)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=5), 'service readiness timeout'
            info = json.loads(process.stdout.readline())
            host, port = info['listening'].rsplit(':', 1)
            assert host == '127.0.0.1'
            token = (runtime / 'workspace.key').read_text()
            def call(method='GET', path='/v1/workspace', owner='audit-owner-a',
                     auth='valid', body=None, origin=None):
                headers = {}
                if auth is not None:
                    headers['Authorization'] = 'Bearer ' + (token if auth == 'valid' else 'invalid-fixture-token')
                if owner is not None:
                    headers['X-Alpha-User-Id'] = owner
                if origin is not None:
                    headers['Origin'] = origin
                payload = None
                if body is not None:
                    headers['Content-Type'] = 'application/json'
                    payload = json.dumps(body).encode()
                connection = http.client.HTTPConnection(host, int(port), timeout=5)
                try:
                    connection.request(method, path, body=payload, headers=headers)
                    response = connection.getresponse()
                    raw = response.read().decode()
                    assert token not in raw, 'token leaked in response'
                    return response.status, json.loads(raw)
                finally:
                    connection.close()

            check('missing-token-401', call(auth=None)[0] == 401)
            check('wrong-token-401', call(auth='wrong')[0] == 401)
            check('missing-owner-401', call(owner=None)[0] == 401)
            check('browser-origin-403', call(origin='https://untrusted.invalid')[0] == 403)
            body = {'role':'reviewer', 'title':'P0-A synthetic audit',
                    'instructions':'Fixture text only; execution is disabled.',
                    'context':'SYNTHETIC ONLY', 'idempotency_key':'p0a-one'}
            status, created = call('POST', '/v1/workspace/tasks', body=body)
            task = created['task']
            task_id = task['id']
            check('create-awaiting-approval', status == 201 and task['status'] == 'awaiting_approval')
            status, repeated = call('POST', '/v1/workspace/tasks', body=body)
            check('idempotent-create', status == 201 and repeated['task']['id'] == task_id)
            changed = dict(body, context='different synthetic definition')
            check('idempotency-conflict-409', call('POST', '/v1/workspace/tasks', body=changed)[0] == 409)
            status, other = call(owner='audit-owner-b')
            check('cross-owner-list-empty', status == 200 and other['tasks'] == [])
            check('cross-owner-cancel-404', call(
                'POST', '/v1/workspace/tasks/' + task_id + '/cancel',
                owner='audit-owner-b', body={})[0] == 404)
            check('approval-disabled-503', call(
                'POST', '/v1/workspace/tasks/' + task_id + '/approve',
                body={'definition_sha256':task['definition_sha256']})[0] == 503)
            status, current = call()
            check('no-execution-or-second-task', status == 200 and len(current['tasks']) == 1
                  and current['tasks'][0]['status'] == 'awaiting_approval')
            status, cancelled = call('POST', '/v1/workspace/tasks/' + task_id + '/cancel', body={})
            check('owner-can-cancel', status == 200 and cancelled['task']['status'] == 'cancelled')
            status, separate = call('POST', '/v1/workspace/tasks', owner='audit-owner-b', body=body)
            check('idempotency-scoped-to-owner', status == 201 and separate['task']['id'] != task_id)
            status_a, list_a = call()
            status_b, list_b = call(owner='audit-owner-b')
            check('lists-remain-separated', status_a == status_b == 200
                  and [t['id'] for t in list_a['tasks']] == [task_id]
                  and [t['id'] for t in list_b['tasks']] == [separate['task']['id']])
            print(json.dumps({'scope':'engineering_audit_synthetic_workspace_http',
                              'passed':True, 'checks':checks, 'count':len(checks),
                              'execution_enabled':False, 'real_model_tasks':0}))
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
PY
```

Observed exit code: `0`. The printed receipt contained `passed=true`, `count=14`, `execution_enabled=false`, `real_model_tasks=0`, with these assertion groups:

| Assertion group | Observed behavior |
|---|---|
| `missing-token-401` | No capability rejected. |
| `wrong-token-401` | Wrong capability rejected. |
| `missing-owner-401` | Valid capability without owner rejected. |
| `browser-origin-403` | Browser Origin request rejected. |
| `create-awaiting-approval` | New synthetic task remained awaiting approval. |
| `idempotent-create` | Identical owner/key submission reused the same task. |
| `idempotency-conflict-409` | Changed content with that key conflicted. |
| `cross-owner-list-empty` | Other owner could not list the first owner's task. |
| `cross-owner-cancel-404` | Other owner could not cancel that task. |
| `approval-disabled-503` | Approval endpoint could not enable execution on a disabled service. |
| `no-execution-or-second-task` | First owner still had one unexecuted task. |
| `owner-can-cancel` | Correct owner could cancel its unstarted task. |
| `idempotency-scoped-to-owner` | Another owner could use the same key for a distinct task. |
| `lists-remain-separated` | Each owner saw only its own task afterwards. |

The script additionally asserted loopback binding and absence of the temporary capability in every HTTP response. It created, approved no task for execution, cancelled only its own synthetic task, and cleaned its temporary service/state. It did not touch any earlier runtime.

**Identity limit:** these are fixture values in the trusted `X-Alpha-User-Id` proxy header, coupled with the service capability. The test does not prove ChatGPT/Sites authentication or make that header safe for untrusted callers who possess the service capability.

## 6. What these checks do not establish

- No full Rust, Python, Site, browser or deployment regression was performed. No frontend rendering, actual Site proxy/TLS or platform login flow was exercised.
- No real/native model task, model judgment eval, scientific research, external data acquisition, production D1 access or financial adoption occurred.
- No remote MCP exposure, external authentication, per-user MCP authorization, rate/budget enforcement or hostile multi-tenant sandbox was verified.
- The two synchronous research MCP tools do not by themselves provide persistent `submit -> run_id -> status -> results`, factor/evidence search, registered factor retrieval or formal Register writes.
- Approval and owner isolation in existing Store/Workspace tests do not establish independent Research/Audit roles or “authors cannot approve their own research.” The fixture owner can approve its own workspace text task under existing semantics; a research author/auditor separation policy requires its own contract and tests.
- Simulated lease expiry/recovery does not prove power-loss recovery, native thread resume, cancellation of a live model/process tree or cross-host restoration.
- CLI equality proves that this adapter returns the existing deterministic synthetic evaluator's receipt. It does not independently validate data licences, market realism, economic conclusions, holdout validity or research acceptance.
- No old database/checkpoint migration, original study recovery or existing remote Site version/ACL verification was attempted.

## 7. Audit outcome

**Already present and verified:** the two local synchronous MCP diagnostics, selected deterministic computation delegation, workspace capability/owner boundaries, and representative existing approval/idempotency/recovery behaviors.

**Executed with new evidence:** the exact selected commands and results above; only new isolated synthetic state was used.

**Not adopted / not completed by this receipt:** the attachment's target architecture, P0-B's minimum three-tool slice, P0-C's persistent research loop and P0-D's independent research-author/auditor governance.

This document is the sole repository artifact written by this verification task. It embeds the commands and observed result counts; no extra raw logs or temporary capabilities were committed.
