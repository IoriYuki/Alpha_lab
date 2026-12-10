# Assemble a point-in-time research input

`research-asof` answers one question about a single synthetic source. For every observation the caller specified before the decision, which revision was both published and received by that time? Use it to construct a numerical input panel for a later computation.

```sh
cargo build --release --locked
alpha_fixture=examples/research/asof
target/release/alpha-lab research-asof --snapshot "$alpha_fixture/snapshot.synthetic.json" < "$alpha_fixture/query.synthetic.json"
jq '.cutoff_utc_s = 350' "$alpha_fixture/query.synthetic.json" | target/release/alpha-lab research-asof --snapshot "$alpha_fixture/snapshot.synthetic.json"
```

At cutoff 300 the fixture yields net income 100 for the first instrument. Its revision to 120 was published at 200 and received at 350. At cutoff 350 it becomes selectable. Both panels contain the required historical instrument `SYNTHETIC_DELISTED_200` with value −50. The caller declares the required universe independently of the available rows. Removing a required instrument from the source blocks the entire panel.

## Data contract

- Supply a UTF-8 query on stdin (up to 65,536 bytes). Set `mode` to `synthetic_asof`, schema version to 1, and bind the expected source ID and the lowercase SHA-256 of the **original snapshot bytes**, including whitespace. The snapshot is a separate local file read once with the control plane's bounded regular-file reader (up to 2,000,000 bytes). See the checked-in [query](../examples/research/asof/query.synthetic.json) and [snapshot](../examples/research/asof/snapshot.synthetic.json).
- A required cell is an instrument, field and realized period end. Declare 1–512 distinct cells in the order needed downstream. Times are inclusive, whole Unix UTC seconds from 0 to 253402300799. A requested period must end by the decision cutoff. A known publication or receipt time must be at or after its period end. This contract handles realized facts, so forecasts require a separate contract.
- Source, instrument and field identifiers contain 1–128 ASCII letters, digits or characters from `._:-`. Each revision is an integer from 1 to 4294967295. A value row carries a JSON number. A withdrawal carries an explicit null. Unknown clocks must also be explicit nulls.

For each cell the engine skips a revision if either known clock is after the cutoff. Of the rows with two known eligible clocks, it selects the highest source revision. Identical rows at that revision count once. Differing rows at that revision produce `conflicting_revision`. A withdrawal produces `withdrawn`. A revision with an unknown clock and no known late clock produces `unknown_clock` if it could supersede or conflict with the highest visible revision. A cell with no eligible or potentially visible row yields `no_visible_revision`. The engine supplies neither a guessed timestamp nor a fallback value for blocked cells.

Read `status` before consuming `panel`. A `ready` response includes selected revisions, clocks, values and the SHA-256 of the compact JSON panel produced by the project's canonical serializer. A `blocked` response contains ordered per-cell reasons, coverage counts, and nulls for both panel fields. Both carry the cutoff, source, query and snapshot digests and selection-policy version. A changed raw query or snapshot changes its respective digest. Wrong digests, mismatched sources and malformed input fail the CLI with exit 2. A valid evaluation exits 0, including one reporting data gaps.

## Backend callers

Use authenticated `POST /v1/workspace/research/asof` on the Rust workspace service. Send exactly two fields, `query_json` and `snapshot_json`, containing the original UTF-8 texts. A client can construct the body with:

```sh
jq -n --rawfile query examples/research/asof/query.synthetic.json --rawfile snapshot examples/research/asof/snapshot.synthetic.json '{query_json: $query, snapshot_json: $snapshot}'
```

The HTTP gateway accepts at most 65,536 bytes for the **whole encoded envelope**, returns the same receipt as the CLI for the same inner bytes, and applies the workspace's bearer and user identity checks. This operation runs before the request handler opens SQLite. Use the CLI for larger snapshots.

This verifies agreement with bytes supplied by the caller. Source rights, the accuracy of the historical clocks, and completeness of the caller's chosen universe still need external evidence. An ambiguous clock can block a historical reconstruction. Coverage decisions derived from such ambiguity must not be used as historical trading signals. Scientific validation and deployment permission remain false.

## Historical universe membership

`research-universe-asof` builds the required panel from one independently supplied full roster and a list of field and period pairs. The observation snapshot supplies values and revisions. At cutoff 300 the bundled roster is eligible and requires both `SYNTHETIC_ACTIVE` and `SYNTHETIC_DELISTED_200`. The panel includes their net incomes of 100 and −50. If either member lacks a selectable value, the requested panel is blocked.

```sh
cargo build --release --locked
alpha_universe_fixture=examples/research/universe
alpha_snapshot=examples/research/asof/snapshot.synthetic.json
target/release/alpha-lab research-universe-asof \
  --roster "$alpha_universe_fixture/roster.synthetic.json" \
  --snapshot "$alpha_snapshot" < "$alpha_universe_fixture/query.synthetic.json"
```

- The [query](../examples/research/universe/query.synthetic.json) uses schema version 1 and mode `synthetic_universe_asof`. It binds `universe_id`, the two source identifiers and the SHA-256 digests of the original roster and snapshot bytes, including whitespace. It declares 1–32 distinct observation pairs. The CLI takes up to 65,536 bytes on stdin and reads each input file through the bounded regular-file reader, up to 2,000,000 bytes per file. It reaches the evaluator before accessing control-plane state.
- The [roster](../examples/research/universe/roster.synthetic.json) uses schema version 1 and mode `synthetic_full_roster`. It supplies 1–4,096 distinct instrument IDs. The cutoff must fall in the half-open interval `[effective_from_utc_s, effective_until_utc_s)`. Both whole-second publication and receipt clocks must be known and at or before the cutoff. Advance publication is allowed.
- When `roster_status` is `eligible`, the required cells are the full roster crossed with the requested observations, up to 8,192 cells. Cells are ordered by instrument ID in ASCII byte order, then by declared observation order. The ordinary revision and missing-cell rules apply to every cell.
- An ineligible roster reports `outside_effective_window`, `not_yet_available` or `unknown_clock`. The receipt has `status: "blocked"`, empty decisions and null member, required and selected counts, panel and panel digest. Both input digests and source bindings are still checked. A valid blocked result exits 0. Malformed inputs or binding mismatches exit 2.

This command evaluates the one pinned full roster provided with the request. Historical membership completeness and the accuracy of both clocks require independent source evidence. The receipt remains synthetic and carries `validated: false` and `deployment_permitted: false`.

### Historical universe HTTP contract

Use authenticated `POST /v1/workspace/research/universe-asof` with `Content-Type: application/json`. Supply exactly three named string fields holding the original UTF-8 texts. The following example streams the envelope to a running local Rust workspace service. Set `alpha_workspace_headers` to a protected local header file that contains the existing bearer capability and `X-Alpha-User-Id`.

```sh
jq -n \
  --rawfile query examples/research/universe/query.synthetic.json \
  --rawfile roster examples/research/universe/roster.synthetic.json \
  --rawfile snapshot examples/research/asof/snapshot.synthetic.json \
  '{query_json: $query, roster_json: $roster, snapshot_json: $snapshot}' |
curl --silent --show-error --fail-with-body \
  --header "@$alpha_workspace_headers" --header 'Content-Type: application/json' \
  --data-binary @- http://127.0.0.1:8766/v1/workspace/research/universe-asof
```

The 65,536-byte HTTP limit applies to the entire encoded envelope. Unknown or duplicate fields, positional arrays and path fields produce `400 invalid_input`, as do malformed inner inputs or binding mismatches. The route uses the existing authentication, server-only Origin, method and media-type checks. It returns the same receipt as the CLI for the same inner bytes before opening SQLite for the request. Use the CLI when the envelope would exceed the limit.


## Source admission

The synthetic evidence check asks whether this specific snapshot and roster
can be used at a stated **use time**, and whether the submitted roster and
observations cover the **decision time**. Those times can differ when inspecting
an earlier decision. Both times are explicit scenario inputs. The command
opens no research store and returns digests and coverage counts.

```sh
target/release/alpha-lab research-source-admission \
  --roster examples/research/universe/roster.synthetic.json \
  --snapshot examples/research/asof/snapshot.synthetic.json \
  --use-at-utc-s 300 < examples/research/universe/query.synthetic.json
```

| Gate | Evidence and check |
| --- | --- |
| `source_rights`, `roster_rights` | The bundled [use record](../examples/research/source-admission/rights.synthetic.json) names each source and original-byte SHA-256, the local synthetic purpose and the allowed use interval `[250,500)`. A submitted claim cannot change those bindings. |
| `historical_membership` | The [fixed membership reference](../examples/research/source-admission/historical-membership.synthetic.json) supplies an independent denominator for this fixture during `[250,400)`. All historical members count, including one that subsequently delists. The future outcome is withheld from the receipt and from decision-time selection. |
| `pit_inputs` | The existing universe evaluator checks the dated roster and requires each requested observation to have a visible published and received revision. |

At decision and use time 300, the eligible result binds the existing panel
by its digest. With the same decision and use time 500, use permission has
expired and the overall result is blocked. Any blocked gate withholds the
panel digest. An invalid query digest or a use time earlier than the decision
is an input error. The returned flags keep actual market-data admission,
research validation and deployment disabled.

The authenticated workspace route accepts `POST /v1/workspace/research/source-admission`.
Pass the same original `query_json`, `roster_json` and `snapshot_json` strings as
the historical universe route, plus the integer `use_at_utc_s`. In a trusted local
MCP session with research read tools enabled, use `check_data_admission`
with this tool input:

```json
{"input":{"mode":"synthetic_source_admission","cutoff_utc_s":300,"use_at_utc_s":300}}
```

The MCP adapter selects the bundled files. The Rust CLI and authenticated
gateway can additionally check supplied synthetic originals against the same
built-in evidence. All three use the Rust evaluator.

## Compare a panel's reported availability with the source clocks

For the two registered PIT IC recipes, the clock check reads the frozen
[panel claims](../examples/research/source-admission/pit-score-clock-claims.synthetic.json)
and independently resolves the vintage visible for each decision-time roster member.
Use the CLI or the existing source-admission HTTP route. The MCP tool
`check_data_admission` accepts the same object under `input`.

```sh
target/release/alpha-lab research-panel-clocks --fixture pit_ic_late_v1
```

```json
{"mode":"synthetic_panel_clock_check","fixture":"pit_ic_late_v1"}
```

The receipt identifies the instrument, reporting period, claimed revision,
decision cutoff, publication time and receipt time. Availability requires both
source clocks. In the timely fixture all three claims match. In the late fixture
the panel still claims 210 for `SYNTHETIC_A`; the source revision was published
at 200 and received at 301, after decision 300. Its visible revision is null.
These times diagnose the conflict retrospectively. Rows omit score values
and future returns.

For each query, roster and score source, `embedded_source_sha256` identifies
the repository bytes and `sha256` identifies the bytes actually used by the
registered recipe. The late fixture's transformation changes the first receipt
time and rebinds the query's score digest. `fixture_inputs_sha256` identifies
the full recipe input and `claims_sha256` identifies the reported panel. Only
these two fixed synthetic recipes are supported. Source rights and historical
coverage have a separate admission check above.
