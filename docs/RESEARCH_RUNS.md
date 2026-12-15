# Recover a synthetic research run

The research workspace links to `/research-runs`. Choose a question, a built-in fixture and a budget in invocation units. Submitting returns a run ID and a digest of the frozen definition. Review the displayed definition and approve it to queue one attempt. Use the ID to retrieve the run after closing the page or restarting the service. A completed, blocked or failed receipt belongs to the original attempt.

| Recipe | Fixed calculation |
| --- | --- |
| `pit_ic_v1` | Reconstruct the synthetic point-in-time cross-section and run Qlib IC. |
| `portfolio_v1` | Replay the synthetic portfolio and reconcile its ledger with Qlib Position. |
| `pit_ic_late_v1` | Deliver a score after the decision. The existing PIT selection rules return the blocking evidence. |
| `weighted_difference_v1` | Generate a score from two bundled raw fields with weights (1,1), check the generated inputs against the approved version and compute one PIT cross-sectional IC. |
| `factor_grid_11_v1`, `factor_grid_22_v1`, `factor_grid_12_v1` | Generate one weighted score per approval on the shared three-member PIT cross-section. |
| `portfolio_study_baseline_v1` | Replay the fixed baseline scores on the synthetic holdout. |
| `portfolio_study_candidate_v1` | Replay the baseline plus a fixed overlay on the same holdout with the same capital, lots and fees. |
| `component_baseline_v1`, `component_current_v1` | Run the pinned RD-Agent/Qlib reference component or the AlphaLab Qlib route on the same six-row IC panel. Each arm has its own approval and attempt. |
| `order_reference_v1`, `order_zero_capacity_v1`, `order_missing_ask_v1` | Freeze six order intentions per scenario and reconcile observed fills with Qlib Position. Each scenario requires one separate approval and allows one attempt. |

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

### Run the fixed factor through the backend

Use the project MCP for submission and the authenticated owner gateway for approval.
The current Site selector offers the original three fixtures. Submit this JSON to
`submit_research` in a local session with an owner run grant.

```json
{
  "idempotency_key": "weighted-difference-example",
  "question": "Can the fixed expression reproduce the synthetic decision-time scores?",
  "fixture": "weighted_difference_v1",
  "budget_units": 1
}
```

Read the expression, weights and input bindings before approving the returned
`definition_sha256` through `POST /v1/workspace/research/runs/{run_id}/approve`.
After execution, read `get_backtest_results` with the run ID and attempt number in
a session with research read tools enabled. A retry of a failed attempt requires
remaining budget and a fresh owner approval. Resubmitting the same request with
the same key retrieves the existing run.

### Read a three-setting factor study

Choose one owner, study key and question. Submit each point with
`budget_units: 1`. For example, use these three keys.

| Fixture | Key | Weights on the two raw fields |
| --- | --- | --- |
| `factor_grid_11_v1` | `spread-demo.w11` | (1,1) |
| `factor_grid_22_v1` | `spread-demo.w22` | (2,2) |
| `factor_grid_12_v1` | `spread-demo.w12` | (1,2) |

Each definition binds the shared plan, the owner’s study instance, the
archived engine version and the point’s eight input documents. Review and
approve each point separately. Each claimed invocation costs one unit.
The plan allows zero retries. Only approved work can reserve units.

In a grid-enabled owner session, call `get_factor_grid({"study_key":"spread-demo"})`.
The report lists all three points, individual ICs, pairwise exposure
correlations and the range across all settings. Missing or failed points
retain their reasons. A pair can be measured when both members are available.
The range requires all three measurements. A study without any registered
member for this owner returns HTTP 404. The standalone
[sensitivity script](RESEARCH_EXPERIMENTS.md) checks the same plan on the
same executable. The grid read uses archived evidence and issues no review signature.

### Count independently checked grid candidates

With the same owner grant, call `get_factor_grid_outcomes({"study_key":"spread-demo"})`.
The HTTP equivalent is `POST /v1/workspace/research/runs/factor-grid-outcomes`
with the same JSON body. At least one registered member must belong to the caller.
The read uses the existing run archive and, when configured, a separate read-only
handle to the audit archive bound to that run store and reviewer.

The frozen formula is a weighted difference on the same inputs and cutoff.
Multiplying both weights by the same positive number preserves the relative
weights. The planned (1,1) and (2,2) runs therefore belong to one class and
(1,2) to a second. All three original run and factor identities remain
visible. This rule is fixed before scores are observed. It has no provision
for inferring equivalence from a sample correlation or across formulas.

A charged invocation contributes its work unit and any measured execution CPU
even when the worker fails or when another slot represents the same class.
The archive counts registrations and claimed attempts. HTTP request counts
require a separate client or server request log. A slot earns a match only
from the bound independent reviewer’s completed formula and PIT metric
verification. A class earns one match after every planned member succeeds
and matches. Missing or pending members can therefore leave a class with
one observed match and zero confirmed classes. An execution failure already
rules out its class. Any archived review of the failure remains visible.
The report labels an unconfigured audit store and identifies successes
awaiting a review. A current match count of zero may therefore reflect
unavailable evidence. Final ratios wait for terminal slots and a final
verdict on every success. A zero denominator or missing measurement has a
reason and a null value.

Execution CPU covers the measured execution thread and its numerical workers.
The work unit, execution CPU and recorded paid API spend each have their own
unit. Total financial cost including data, review and infrastructure is
unknown. This grid measures reproduction on one synthetic cross-section.
[Evaluation scope](BASELINE_PROTOCOL.md#metrics-and-complete-outcome-accounting)

### Compare two approved portfolio arms

Call `submit_research` twice with the same owner grant and question. Choose a
study key of 1–110 ASCII letters, digits, dots, colons, underscores or hyphens.
Each of these rows gives the three fields that accompany the shared question.

| fixture | idempotency_key | budget_units |
| --- | --- | --- |
| `portfolio_study_baseline_v1` | `overlay-example.baseline` | 1 |
| `portfolio_study_candidate_v1` | `overlay-example.candidate` | 1 |

Inspect both frozen definitions. Their instance digests must agree. Each
definition binds eight documents including the original study plan and
observations. Approve each definition digest through the owner gateway.
Approval reserves one unit per arm. A worker claim consumes that unit. The
second arm can remain pending if the owner's budget has been exhausted.
Each arm's fixed plan permits one attempt and zero retries. Repeating the
same submission retrieves the original run.

With history enabled, call `compare_factors` using the two run IDs, each
with `attempt: 1`. Either argument order reports the difference as candidate
minus baseline. A terminal failure remains in the history and withholds the
comparison. A draft has no attempt to read. The archived comparison can be
read after restart with the numerical worker unavailable. The standalone
[portfolio study](RESEARCH_EXPERIMENTS.md) uses the same synthetic originals
and remains available for checking the numbers.

### Archive the RD-Agent/Qlib component comparison

Choose a study key of 1–108 ASCII letters, digits or `._:-`. Use one owner and
the same research question for both submissions. Each key below identifies
one invocation with `budget_units: 1`.

| Fixture | Example idempotency key | Calculation |
| --- | --- | --- |
| `component_baseline_v1` | `ic-check.ic_baseline` | RD-Agent's pinned index evaluator checks the six keys, then its pinned Qlib version computes the two IC periods. |
| `component_current_v1` | `ic-check.ic_current` | The existing Rust IC route runs its pinned Qlib worker on the same panel bytes. |

Review the two definition digests and approve each through the existing owner
gateway. Each claim consumes one invocation. Repeating a submission with the
same key retrieves its original run. This fixed study allows one attempt per
arm. A failed arm keeps its error and measured usage in the ledger.

New approvals bind `fixed-ic-component-v2`. The baseline and current arm
each get one fixed numerical worker with a five-second process CPU limit
and a fifteen-second elapsed limit. CPU includes its threads. Elapsed time
includes Python startup and imports. Each arm has its own allowance, and an
unused allowance cannot be transferred to the other arm. The approval wait,
Rust orchestration and other arms fall outside these limits.

Linux supervises the direct worker with its process CPU clock, a monotonic
elapsed clock, a kernel CPU limit and an alarm. The frozen numerical programs
run without child processes. Operating-system scheduling affects when the
worker is reaped. The receipt therefore records the full observed use, which
can exceed the threshold. If the recorded clocks cannot substantiate a CPU
limit, the failed attempt retains its measurements and a generic worker error.

A CPU or elapsed stop seals a failed attempt with `component_cpu_limit` or
`component_wall_limit`. Its invocation stays spent. Read the measured times
from the attempt manifest, including any supervisor or scheduling delay.
The comparison withholds both IC differences when either arm fails.
If the approval or lease expires before the scheduler records a stop, the
manifest carries the expiry and the event chain retains the observed stop.
Stored v1 plans and comparisons retain their original shape. Use a new study
key to start a v2 pair if an earlier build registered the first arm.
The [worker limit receipt](evidence/component-worker-limits.synthetic.json)
includes the two stops, an ordinary worker error, a successful comparison and
byte-for-byte reads of a ledger created by the v1 release.

With the existing owner run grant and `ALPHALAB_COMPONENT_STUDY_TOOLS=1`, call
`get_component_comparison({"study_key":"ic-check"})`. The backend also exposes
`POST /v1/workspace/research/runs/component-study` with that body. The report
reads the stored attempts. It compares Pearson IC and rank IC for each decision
against the shared absolute tolerance of `1e-12`. A missing, pending or failed
arm gives `incomplete`. An owner with no such study gets 404. When citing a
result, include the study and plan digests and each arm's run ID, attempt
number and manifest digest.

These arms use the [component panel](../examples/research/qlib/ic.synthetic.json).
The standalone comparison, factor history and portfolio studies have their
own input contracts. [Pinned upstream sources](RDAGENT_BASELINE.md)

### Share a resource budget across component rounds

To run several approved attempts on this panel, add `component_campaign` to
the existing submission. For example, send this body to `submit_research` or
`POST /v1/workspace/research/runs`.

```json
{
  "idempotency_key": "ic-budget.r1.ic_baseline",
  "component_campaign": "ic-budget",
  "fixture": "component_baseline_v1",
  "question": "How much numerical-worker time do repeated fixed IC calculations consume?",
  "budget_units": 1
}
```

Use 1–100 ASCII letters, digits or `._:-` for the campaign key. Keep the same
question, executable and plan across the campaign. Each arm has up to three
ordered slots, numbered `r1` through `r3`. The baseline suffix is
`ic_baseline` and the current suffix is `ic_current`. Each slot still needs
its own owner approval. Retrying the same submission retrieves the same run.

Each arm starts with 5,000,000 µs of process CPU and 15,000,000,000 ns of
elapsed time for its numerical workers. After a terminal round, the ledger
deducts actual reaped-worker use, including use by failed workers. The next
definition freezes the remaining CPU and elapsed allowances and a digest of
the predecessor evidence. The supervisor compares CPU in microseconds and
elapsed time in nanoseconds against that grant. The Linux backup timers round
up to whole seconds. Polling, scheduling and reaping can put observed usage
above the cutoff, especially when the supervisor is delayed.
Remaining allowance bottoms out at zero. A missing observation on a charged
attempt blocks further allocation for that arm.

The service rechecks predecessor evidence at approval and again before launch.
A damaged predecessor prevents approval. If damage appears after approval,
the queued slot closes with `campaign_evidence_mismatch`, spends zero units
and releases its reservation. Unrelated eligible runs can still proceed.

With the owner run grant and `ALPHALAB_COMPONENT_STUDY_TOOLS=1`, call
`get_component_campaign({"campaign_key":"ic-budget"})`, or send that body to
`POST /v1/workspace/research/runs/component-campaign`. The response reports
both arms, each registered or missing round, measured and remaining resources,
and whether the arm's cumulative budget and round order allow another
submission. Submission also checks the frozen executable and plan. Approval
still requires an available owner invocation unit. For IC values from one
round, call `get_component_comparison({"study_key":"ic-budget.r1"})`. An
enrolled pair uses comparison v3 and shows each registered arm's allocation.
Standalone v1/v2 studies retain their original comparison contracts.

## Approval, accounting and restart

| Request to the Rust backend | Meaning |
| --- | --- |
| `POST /v1/workspace/research/runs` | Submit `{idempotency_key,question,fixture,budget_units}`. An identical owner/key/request retrieves the stored run. A changed request under that key conflicts. |
| `POST /v1/workspace/research/runs/factor-grid` | Read one owner’s registered study with `{study_key}` on the read-only research connection. |
| `POST /v1/workspace/research/runs/factor-grid-outcomes` | Reconcile the owner’s three grid slots with independent audit receipts using `{study_key}`. |
| `GET /v1/workspace/research/runs/{id}` | Retrieve that owner's definition, status, attempts, measured use and stored outcome. |
| `POST /v1/workspace/research/runs/{id}/approve` | Submit `{definition_sha256}` to approve the initial attempt. Explicitly retry a failed or interrupted attempt by also supplying its `expected_attempt` number. |

The per-run cap is 1–10 fixed invocation units. Each owner has 10 units across runs in the same isolated store. Approval reserves one unit, claiming the attempt charges that unit, and a completed, failed, blocked or interrupted invocation keeps that charge. These units measure invocations. No inference about CPU time, API pricing or market performance follows from a unit. Repeated requests cannot spend it twice. The ledger holds up to 1,000 runs per owner and 30 approvals per run, including expired unused approvals. Reaching a cap still permits reading the existing attempts.

### Measured resource use for an attempt

For each newly executed recipe that returns to the scheduler, the service seals
`manifest.resource_usage` in the same transaction as the status and result.
Use the run ID and attempt number to read the original observation after a restart.
A worker error or an expired lease can still have a measurement. An approved
retry gets a separate observation. A pre-claim expiry, cancellation, recovery
after service interruption, or older manifest can have no observation. Leave
its CPU and wall time unknown.

| Field | Measurement |
| --- | --- |
| `wall_ns` | Monotonic elapsed nanoseconds around recipe execution, including validation and waiting. The queue and database transactions fall outside that interval. |
| `thread` | User and system CPU microseconds of the executing Rust thread from Linux `getrusage(RUSAGE_THREAD)`. |
| `subprocesses` | For each fixed Python invocation, its worker digest, launch/exit state, wall time and CPU of the specified child and descendants it reaped. The parent waits for that PID with `wait4`. |
| `total_cpu_us` | Observed execution-thread and reaped-child CPU. An unavailable required reading leaves the total null. Helper threads and unaccounted descendants fall outside this scope. |

Read the two archived portfolio arms through `compare_factors`. When either
attempt has an observation, the response includes its per-arm summary and
manifest digest. Reversing the arguments preserves the baseline and candidate
labels. These readings apply to the fixed portfolio replay. The separate
[RD-Agent/Qlib IC comparison](RDAGENT_BASELINE.md#measure-the-two-component-processes)
uses its own six-row input and child-process meter. A CPU measurement alone
does not enforce a study budget.

A queued attempt can proceed after restart while its approval is valid. Expiry before claim releases the reservation. An interrupted active attempt records its failure and prior charge. The owner may review it and authorize another attempt within the remaining budget. Retrying preserves the earlier manifest. Successful and data-blocked results remain readable by run ID. An executable or pinned-recipe change prevents silently executing a different version under an old approval.

The owner can read an older definition with a newer release. Approving a new
attempt for a definition pinned to another executable returns HTTP 409. If the
old executable already queued it, the new worker records `worker_build_mismatch`
before claim, releases its reservation and spends zero units. An attempt that
had already started retains its original charge. Use a fresh submission key to
review a definition for the new release.

## Cancel before a synthetic worker starts

On first use of a **fresh research directory**, add `--research-cancel-owner synthetic-researcher` to the workspace command. This opts into the v2 ledger and issues a dedicated owner-bound file, `research-cancel-grant.json`. Existing v1 directories continue to use their original format. To resume cancellation on v2, configure the same owner and store. For a project MCP session, set `ALPHALAB_RESEARCH_CANCEL_TOOLS=1`, `SYNTHETIC_CANCEL_URL` and `SYNTHETIC_CANCEL_TOKEN` from the dedicated grant through the host environment.

Use `cancel_run` with `run_id`, `definition_sha256` and `expected_attempt`. Use zero for a draft and the active approval number for a queued attempt. A matching repeat returns the original cancellation receipt. Queue cancellation releases the reserved work unit and preserves the approval and attempt manifest. A running worker or a previously finished run returns a conflict. A successful receipt records `execution_state=never_started`. Ordinary submit/read credentials and gateway credentials cannot issue this operation.

## Ask the researcher for directions and select a calculation

This workflow lives under `/v1/workspace` on the loopback Rust service with
`--research-state`. Use the owner gateway credential and the server-supplied
`X-Alpha-User-Id`. Keep the credential out of agent prompts, MCP and clients.
The ordinary run grant can inspect its own numerical runs. It cannot select
directions, read private text tasks or approve any step.

| Owner request under `/v1/workspace` | Result |
| --- | --- |
| `POST /research/directions` with `{"focus":"排序与交易费用","budget_units":2,"idempotency_key":"example-1"}` | An unapproved `researcher` task with a frozen catalog and an owner history and budget snapshot. Replay the same request to recover it. |
| `GET /tasks/{task_id}` | Check the exact task definition, status, verified output and artifact digest. |
| `POST /tasks/{task_id}/approve` with `{"definition_sha256":"…"}` | Authorize one text task. Native text work requires explicit host opt-in with `--enable-execution` and a ChatGPT login. The default service returns 503 for this approval. |
| `GET /research/directions/{researcher_id}` | Read the task, validated suggestions, current eligibility, linked run IDs and remaining selection units. A pending task has `directions: null`. A researcher may return an empty list. |
| `POST /research/directions/{researcher_id}/select` with `{"artifact_sha256":"…","candidate_ids":["rank-signal","fixed-lot"]}` | Recheck the recipe identities, owner history and budget. Create all selected drafts atomically. A retry returns the same IDs. |
| `GET /research/runs/{run_id}`, then `POST /research/runs/{run_id}/approve` with its `{"definition_sha256":"…"}` | Inspect and approve each one-unit run separately. Poll the same GET for the sealed attempt. |
| `POST /research/directions/{researcher_id}/analysis` with `{"run_id":"…","manifest_sha256":"…"}` | Create a pending `quant` task from that selection's verified completed or blocked receipt. Inspect and approve it through the text task endpoints. |

The default synthetic options are `rank-signal` (PIT rank IC), `fixed-lot`
(portfolio replay with fees) and `weighted-difference` (fixed formula and IC).
The researcher returns a JSON array encoded in the text result's `output`
field. Each entry has a unique eligible `candidate_id`, a `reason`, a
`mechanism` and a `falsifying_observation`. The last three fields are single
lines of 1–100 characters. A malformed list returns HTTP 422. The host chooses
all executable inputs from the registered recipes. Review the scientific fit
of the hypothesis before approving an attempt.

### Select and compare portfolio optimizers

The owner can inspect three fixed choices before requesting an Agent. Use
`GET /v1/workspace/research/directions/portfolio-optimization`. Each entry in
`snapshot.catalog` includes the mechanism, a falsifying observation, `details`,
history and the proposed fixture. This read creates no task, model request
or run. Check `history_complete` and refresh eligibility before selecting.

Use the same direction workflow above with a request such as

```json
{"topic":"portfolio_optimization","focus":"比较合成组合的扣费后持仓与换手","budget_units":2,"idempotency_key":"allocation-1"}
```

The available IDs are `minimum-variance`, `mean-variance` and `turnover-stress`.
Only select options actually returned by the approved researcher. Bind
`candidate_ids` to the exact `artifact_sha256`. Each approved run consumes
one unit and permits one attempt. A later `analysis` task binds the full
`optimizer_evidence`. A blocked attempt carries a reason and no usable
portfolio, even when a complete simulated ledger is available.

For a model-free path, `plan_research` accepts up to three candidates per
request. Use `submit_research` and `get_run_status` with the existing grant and
owner approvals. All [eight cases](PORTFOLIO_REPLAY.md#check-one-optimized-rebalance)
use `optimizer_{case}_v1`, for example `optimizer_gmv_v1`. The optional
cash preview is outside this frozen contract. The solver has a CPU limit of
5 seconds and an elapsed limit of 15 seconds. The separate Qlib Position
check retains its 20-second timeout. A failed worker is recorded once and
does not release an allocation. Archived reads need no fresh solve.

To compare approved attempts, use [`compare_factors`](RESEARCH_HISTORY.md)
or `POST /v1/workspace/research/runs/compare` with the following shape.

```json
{"left":{"run_id":"<gmv-run-id>","attempt":1},"right":{"run_id":"<mvo-run-id>","attempt":1}}
```

The response under `synthetic_optimizer_comparison` gives the right side
minus the left for cash, NAV, rebalance fees and gross rebalance notional.
The fixed example produces −390, +10, −10 and −1,600 minor units respectively.
The NAV difference reflects fees in this simulation. A missing allocation,
same objective or mismatch of input, executable, environment or derived quotes
suppresses the entire delta. None of this establishes future performance.
[Review contract](RESEARCH_AUDIT.md) · [Synthetic evidence](evidence/portfolio-optimizer.synthetic.json)

### Weekly usage check for direction tasks

Run `target/release/alpha-lab codex-usage` to inspect a sanitized decision
without opening a research database. Read `can_start` in the result. An
unavailable reading leaves the percentage and reset time null.

Immediately before dispatching either direction role, the Rust workspace
starts a local Codex App Server and calls `account/rateLimits/read`. It
identifies the 10,080-minute Codex window by duration in either position.
The account's weekly usage must be below 20%, the reset must be in the
future and the service must confirm ordinary usage. A denial, timeout,
conflicting reading or missing window returns the task to
`awaiting_approval` and releases its lease. A fresh approval is required.
The host never retries a model turn, resets credits or substitutes paid API keys.

The local login indicator alone cannot confirm that the service accepts the
credential. On a correlated HTTP 401 the reader requests one official
`account/read` with `refreshToken=true`. Only a successful fresh
`account/rateLimits/read` can clear the check. Both calls share the original
12-second deadline. The host discards raw RPC errors and account details.
See the [Codex account processor](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/app-server/src/request_processors/account_processor.rs#L1116-L1247).

| Reason | Next step |
| --- | --- |
| `weekly_usage_login_missing` or `weekly_usage_sign_in_required` | Sign in to the intended ChatGPT account in a trusted host terminal and check the result again. |
| `weekly_usage_forbidden` or `weekly_usage_throttled` | Check account access or wait for the service rate limit to clear. These errors do not trigger a login refresh. |
| `weekly_usage_timeout` or `weekly_usage_unavailable` | Check the host CLI, connectivity and window shape. Keep execution disabled while unknown. |
| `weekly_usage_limit` or `ordinary_usage_unconfirmed` | The observed account is over the configured boundary or the service cannot confirm ordinary use. Do not dispatch. |

To protect an existing CLI profile, run this once in an interactive terminal
on the same Cloud. Device login grants that host a Codex CLI session. Enter the
short-lived code only on the official page shown by the CLI. Keep the profile
private and use the same `CODEX_HOME` when starting the AlphaLab workspace.

```sh
bash integrations/reauthorize_codex.sh
```

The helper invokes the [official device login](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/login/src/device_code_auth.rs#L99-L155)
in a new private directory and runs the read-only check. It requires a TTY
and leaves the default shell profile alone. For later checks or workspace
launches, use the printed `export CODEX_HOME=...` in the intended terminal.
Run `target/release/alpha-lab codex-usage` for subsequent reads. Keep
credentials outside the checkout.

This check covers the `synthetic_directions_v1` researcher and quant launches.
It cannot reserve account capacity, predict the cost of one turn or meter
this chat, independent CLI sessions or legacy text tasks. Keep native
execution disabled when an absolute account-wide ceiling is required.

### Select a registered order case

Send this owner request to `POST /v1/workspace/research/directions`.

```json
{"topic":"order_constraints","focus":"区分流动性不足与缺报价","budget_units":2,"idempotency_key":"constraints-1"}
```

The topic is part of the owner's immutable request. Omitting it retains the
original `general` catalog. For the order topic the researcher can suggest
`order-reference`, `zero-capacity` and `missing-ask`. Use the approval and
selection sequence above. The arithmetic is also available independently
through `plan_research`, `submit_research` and `get_run_status` with the
existing scoped MCP grant. Only an owner can approve a numerical run.

Before approval, `definition.order_plan` in the MCP response identifies
the six intentions, intervention, quote and query digests, and counting
rules. The Rust definition preserves the original bytes and protocol.
After approval, `result.case` reports all six rows, including unattempted
orders. `ledger_proof` covers only the reconciled fills. The numerical
engine is the pinned Qlib Position worker from the existing
[order audit](PORTFOLIO_REPLAY.md#audit-the-denominator-of-the-synthetic-order-test).
Missing quotes leave the order unknown. A zero capacity produces a rejection.
Neither blocked path yields a fully known fill rate. A failed worker leaves
no accepted result. Historical fill-only archives keep their original scope.
For a selected case the quant context carries this receipt in `order_evidence`.
An owner can also assign the sealed attempt to a [separate reviewer](RESEARCH_AUDIT.md)
for a same-engine replay. The review leaves the original outcome and budget intact.

The selection budget is 1–3 one-unit drafts. Creating drafts spends and
reserves zero units. Each numerical approval rechecks the owner's allowance.
Above the 64-run history limit, prior links remain readable and new proposals
and selections are blocked. Text tasks cannot authorize a run, use tools
or confer research validation or deployment permission.

Run the following after a release build. The test isolates the text runner
on a private PATH containing a deterministic substitute. The optional real
Codex App Server reads the same portfolio manifest and checks the late-data
block via MCP with a temporary profile and zero model turns.

```sh
ALPHALAB_DIRECTIONS_APP_SERVER=1 python3 -I -B tests/research_directions_http.py -v
ALPHALAB_ORDER_APP_SERVER=1 python3 -I -B tests/test_durable_order_cases.py -v
```

## Plan before submitting another run

The authenticated `POST /v1/workspace/research/runs/plan` reads the owner's existing ledger and invocation budget in one snapshot. In a trusted MCP project with the owner's run grant, `ALPHALAB_RESEARCH_PLANNING_TOOLS=1` exposes the same operation as `plan_research`. Supply a budget of 0–10 units and up to three candidates. Each names a bundled fixture, a candidate ID, the proposed mechanism and an observation that would falsify it.

```json
{
  "budget_units": 1,
  "candidates": [{
    "candidate_id": "cost-overlay",
    "fixture": "portfolio_v1",
    "mechanism": "Additional turnover can consume a gross return advantage.",
    "falsifying_observation": "The fixed portfolio keeps its advantage after all modeled fees."
  }]
}
```

The advice identifies relevant prior attempts, version changes, duplicate proposals, active work, known late data and remaining budget. The mechanism and falsifier are supplied by the researcher. Matching a fixture does not verify that it tests the proposed mechanism. Equally eligible proposals go back to the researcher for selection. Above the 64-run per-owner planning scan limit, incomplete history blocks a new recommendation. The ledger can still retain additional runs. The planning call neither reserves units nor changes execution state. [Verification receipt](evidence/research-workflow.synthetic.json)

For either registered PIT IC fixture, add `"include_source_clocks": true` to
the top-level plan request to receive policy `bounded-fixed-research-plan-v2`.
The first proposal for each such fixture includes the same `source_clocks`
receipt as the [standalone check](RESEARCH_ASOF.md#compare-a-panels-reported-availability-with-the-source-clocks).
Match its input digest to `fixed_recipe_identity.inputs` before citing the row.
A blocked clock excludes that proposal from the eligible list. Omitted or
false selects the v1 response shape. Both forms check the same source records.

## Verification

```sh
cargo test --locked
python3 -I -B tests/research_runs_http.py
python3 -I -B tests/test_research_run_tools.py
node tests/research_runs_site_smoke.mjs /absolute/path/to/target/release/alpha-lab /absolute/path/to/built/site --codex
```

The Site smoke uses the full Site checkout with its pinned Node dependencies and a production-mode local build. Set `ALPHA_BROWSER_EXECUTABLE` when using a system Chromium with its sandbox enabled. With `--codex`, a real Codex App Server submits through the restricted MCP grant, the browser approves as the fixture owner, and a second MCP session retrieves the same completed run. The test maps the Site’s fixed HTTPS service origin to the actual loopback Rust process. This verifies the application path with a synthetic login and local transport. Hosted login, production D1, deployment and scientific adoption require separate evidence. [Acceptance receipt](evidence/research-runs.synthetic.json)

## Read the orders recorded for one approved portfolio attempt

Use the owner's run grant with the existing local workspace. The attempt number
starts at one. The service reads the original sealed attempt, so asking for a
failed first attempt after a successful retry still returns the first failure.

```http
POST /v1/workspace/research/runs/attempt-orders
Content-Type: application/json

{"run_id":"<32 lowercase hexadecimal characters>","attempt":1}
```

In a project MCP session with the same grant and both
`ALPHALAB_RESEARCH_READ_TOOLS=1` and `ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS=1`,
`get_portfolio_order_evidence` accepts those same two fields. Supported recipes
are `portfolio_v1`, `portfolio_study_baseline_v1` and
`portfolio_study_candidate_v1`. Each result cites its frozen input, query,
definition, approval, attempt manifest and stored calculator result where present.

| Coverage | What the selected archive supplies |
| --- | --- |
| `archived_fills` | The original executions and the ledger recorded at execution time. Each row identifies its instrument, side, time, quantity, price, fee, remaining cash and execution digest. A null period marks final liquidation. |
| `archived_block` | The recorded blocking stage and reason, with the original block digest. The archive provides no confirmed count for an unstored execution prefix. |
| `no_archived_result` | An approved attempt ended without a calculator result. The original error and approval remain visible. |

These archives have no independently recorded list of all order intentions.
`predeclared_intent_count`, `unreached_count` and `fully_known_fill_rate` therefore
remain null, including for successful attempts. A run awaiting its first
approval has no terminal attempt to retrieve. HTTP 404 covers missing attempts
and other owners' runs. Missing required archive materials produce HTTP 409.
The reader checks archived executions and cash movements against the frozen
inputs and ledger. A mismatch fails the read. `recomputed: false` means the
query started no new research run or numerical worker. The
[fixed order test](PORTFOLIO_REPLAY.md#audit-the-denominator-of-the-synthetic-order-test)
has its own preregistered intentions and denominator.
