# Synthetic research preflight v1

Implemented entry points: [`src/research.rs`](../src/research.rs) pure `evaluate` function,
`research-evaluate` CLI, authenticated Rust `POST /v1/workspace/research/evaluate`, and Site
`POST /api/research-admission` for `/research-workspace`. This checks declared synthetic
inputs only. It does not acquire data, execute research/models, reserve budget, register an
experiment, validate a strategy or authorize deployment.

## CLI usage

From the Rust project directory, build the binary if needed, then pass one JSON object on stdin:

```sh
cargo build --release --locked
target/release/alpha-lab research-evaluate < examples/research/draft.synthetic.json
```

No `init`, `demo`, operator capability or state path is required. The CLI returns before opening
the synthetic Store. An inherited/global `--state` argument does not cause this command to
open that state. It reads at most 65,536 input bytes; malformed/oversized requests produce an
error on stderr and exit 2. Any well-formed evaluation exits 0, including `blocked` and `fail`;
consumers must inspect `contract_status`, not just the process exit code.

The [checked-in fixture](../examples/research/draft.synthetic.json) is a complete request.
An equivalent small draft is:

```json
{
  "schema_version": 1,
  "mode": "synthetic_contract",
  "profile": {
    "market": "CN_A",
    "universe": "CSI1000 synthetic label; membership not loaded",
    "strategy": "factor_long_only",
    "capital": 100000,
    "currency": "CNY",
    "long_only": true,
    "leverage": 1,
    "budget": {"max_experiments": 10, "max_compute_seconds": 3600, "max_cost_units": 0}
  },
  "candidate": {"id": "synthetic-example", "hypothesis": "Unverified fixture, not a research finding."},
  "planned": {"experiments": 1, "compute_seconds": 60, "cost_units": 0},
  "bindings": {"code_sha256": null, "data_sha256": null, "protocol_sha256": null},
  "assertions": {
    "license": "unknown", "pit": "unknown", "delisted_coverage": "unknown",
    "lineage": "unknown", "lookahead": "unknown", "cost_model": "unknown",
    "liquidity": "unknown", "capacity": "unknown", "market_rules": "unknown",
    "independent_recompute": "unknown", "out_of_sample": "unknown", "multiple_testing": "unknown",
    "parameter_stability": "unknown", "marginal_alpha": "unknown", "failed_trials_retained": "unknown"
  },
  "f1_adv60": null
}
```

Expected selected output fields for this fixture (not a complete response):

```json
{
  "schema_version": 1,
  "scope": "synthetic_contract_check",
  "policy_version": "research-preflight-v1",
  "contract_status": "blocked",
  "status": "data_blocked",
  "validated": false,
  "deployment_permitted": false,
  "evidence_completeness": {"passed": 0, "total": 15, "ratio": 0.0, "scope": "synthetic_assertions"},
  "f1_adv60": {"status": "not_supplied", "mean": null}
}
```

`request_sha256` is computed from the parsed request using the project's JSON digest helper,
not from the input file's whitespace bytes. It is not an approval, attestation or a verification
of the three supplied artifact digests. The response also carries per-gate explanations,
`RECONSTRUCTED_FROM_CHAT` provenance and limitations.

## HTTP and Site boundary

The browser posts the same request to `/api/research-admission` with `application/json` from
the same Site origin. The existing server proxy obtains platform identity, validates the
request and calls the fixed backend route using server-only `ALPHA_WORKSPACE_URL` and
`ALPHA_WORKSPACE_TOKEN`. Do not put the capability in frontend JSON, a URL or a command line.
The response adds the existing proxy's identity wrapper.

The backend requires bearer authentication and exactly one trusted `X-Alpha-User-Id`, rejects
browser `Origin` headers, accepts only POST/JSON on this route, and evaluates before opening
the workspace SQLite connection for a request. Starting the enclosing workspace service
still performs its normal isolated-state initialization; this is not a new stateless HTTP
server. Reuse an appropriately configured private workspace service as described in
[SITE_WORKSPACE.md](../SITE_WORKSPACE.md), never initialize it over a preserved database.

Preflight works with native execution disabled and never enqueues or approves a native task.
Site requests retain the existing fixed HTTPS upstream, development-only loopback exception,
body/response bounds, timeout and redirect/error protections. Missing service configuration
is an error, not a fabricated successful evaluation. A valid `blocked` or `fail` evaluation
returns HTTP 200; malformed input is rejected rather than turned into a scientific failure.

## Exact request fields and technical bounds

All shown keys are required at every object level, including `f1_adv60` (use null to omit its
calculation). Additional or missing keys are rejected. JSON booleans and numbers must use
their proper types; numeric strings are not accepted. Text must be nonblank and contain no
NUL. The maximum input, including its JSON encoding, is 64 KiB.

| Field | Accepted v1 shape |
| --- | --- |
| `schema_version`, `mode` | Exactly `1`, `"synthetic_contract"` |
| `profile.market` | `CN_A`, `US_EQUITY` or `OTHER` |
| `profile.universe` | Nonblank text, at most 200 Unicode characters; a label, not a verified universe manifest |
| `profile.strategy` | `factor_long_only` or `portfolio_long_only` |
| `profile.currency` | `CNY` or `USD`; no FX or market/currency consistency calculation |
| `profile.capital` | Finite JSON number, greater than 0, at most 9,007,199,254,740,991 |
| `profile.long_only`, `profile.leverage` | Boolean and finite number in [0, 9,007,199,254,740,991]; the contract gate passes only with `true` and leverage <= 1 |
| `budget.max_experiments` | Integer 1..100,000 |
| `budget.max_compute_seconds` | Integer 1..31,536,000 |
| `budget.max_cost_units` | Finite number 0..9,007,199,254,740,991 |
| `planned.experiments` | Integer 1..9,007,199,254,740,991 |
| `planned.compute_seconds` | Integer 0..9,007,199,254,740,991 |
| `planned.cost_units` | Finite number 0..9,007,199,254,740,991 |
| `candidate.id`, `candidate.hypothesis` | Nonblank text, at most 80 and 2,000 Unicode characters |
| `bindings` | Exactly `code_sha256`, `data_sha256`, `protocol_sha256`, each null or 64 lowercase hexadecimal characters |
| `assertions` | Exactly the 15 names in the request example, each `pass`, `fail` or `unknown` |
| `f1_adv60` | null, or exactly `amounts` and `proven_zero`, each an array of length 60 |

These are JSON/JavaScript interoperability and input-size bounds, not economic thresholds.
Decimal-valued fields use binary floating-point; they are not an exact money ledger. Current
`cost_units` are declared synthetic accounting units, not inferred currency prices, token
costs or reserved spend. Zero in the sample is a literal fixture value, never a substitute
for unknown real cost. Each planned value is compared with its corresponding declared cap.
There is no runtime budget enforcement in this evaluator.

There are no timestamp, expiration, historical-universe version, market-rule version, data
retrieval or source-document fields. The `pit`, `license` and other assertions do not verify
those subjects. Valid-looking digest strings are accepted without reading referenced bytes.

## Status truth table

The evaluator emits 22 gates without the optional ADV60 gate: one retail-constraint gate,
three budget gates, three binding-presence gates and 15 supplied assertions. It adds one
ADV60 gate only when that fixture is supplied.

| Evaluated condition, in priority order | `contract_status` | `status` | Meaning |
| --- | --- | --- | --- |
| Any gate is fail | `fail` | `validation_failed` | Synthetic preflight failed; not a performed market-validation failure |
| No fail, at least one gate blocked | `blocked` | `data_blocked` | A required declared input/assertion is unknown or optional ADV60 is unusable |
| All evaluated gates pass | `pass` | `research_candidate` | Synthetic contract is internally ready; no scientific claim |

A null binding or `unknown` assertion blocks. A declared failed assertion, shorting/leverage
incompatibility or budget overrun fails. Fail dominates blocked. Ill-formed values instead
return an input error, with no valid evaluation payload.

Every valid response has `validated=false`, `deployment_permitted=false`, and all six metrics
null (`net_return`, `out_of_sample_return`, `max_drawdown`, `capacity`, `factor_redundancy`,
`marginal_contribution`). Completeness counts only the 15 asserted passes, not verified evidence,
bindings or other gates; even a ratio of 1 cannot overrule a failed gate or grant authority.
The client cannot supply output status, metrics or authorization fields in the request.

## F1 ADV60 fixture: arithmetic only

Each `amounts` item is null or a finite number from 0 to 9,007,199,254,740,991; each matching
`proven_zero` item is a boolean. A positive amount marked `true` is invalid. A null amount
remains unknown even if its flag is true. A zero with a false flag is unknown.

- 59 amounts equal to 60 and one zero marked true produce `mean=59`, status pass.
- One null or unevidenced zero produces `mean=null`, status blocked.
- 60 evidenced zeros produce `mean=0`, status blocked: zero is not a usable denominator.
- 59 or 61 slots, negative/nonfinite amounts or nonboolean flags are invalid input.
- Omitting the calculation with `f1_adv60=null` returns `not_supplied` and adds no ADV60 gate.

The implementation computes a floating-point sum of amount/60. It accepts no dates, identity,
calendar or evidence references. It does not prove distinct days, business-day eligibility,
missing-day coverage, clock alignment, source rights or the truth of a zero-volume assertion.
F1 remains unadopted; F2 original rules are unverified; F4 rules retain source-specific scope.

For actual command/build/test/visual evidence, see [RESEARCH_VALIDATION.md](../RESEARCH_VALIDATION.md).
This usage document describes behavior, not a substitute acceptance receipt or deployment.
