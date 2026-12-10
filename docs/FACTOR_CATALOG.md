# Read an authorized factor catalog

The Site can serve stored factor definitions and replay evidence from one explicitly granted D1 catalog. A project MCP session uses the same Site handler for all three reads. The existing PIT IC and portfolio tools still compute directly through the local Rust binary.

| Tool | Arguments | What to read from the receipt |
| --- | --- | --- |
| `search_factors` | Optional `keyword`, `limit` (1–25, default 10) and `cursor` | `items[].factor_ref`, name, revision digest and `next_cursor`. Reuse the same principal, catalog, filter and page size when continuing. |
| `get_factor` | `factor_ref` from a search result | `factor` contains the stored definition, hypothesis, percentile, source and missing version information. |
| `get_replay_evidence` | `factor_ref` and a calendar `day` in `YYYY-MM-DD` form | `evidence` separates historical scope from teaching observations. Profit fields are null with a reason. Missing evidence has no implied return. |

For example, ask a catalog-enabled project researcher “检索这个合成目录中名称含 momentum 的因子，读取第一个结果的定义。若指定日期有已存回放，分别报告教学观测、历史证据和缺失的收益。” A freshly computed IC or portfolio receipt cannot stand in for the requested stored replay.

## Source and local configuration

The [Site route](../site/app/api/factor-catalog/route.ts) and [D1 reader](../site/lib/factor-catalog.ts) are the two Site additions included here. Their paths are relative to the existing Site source root. The remainder of that project, its pinned dependencies and original migration live in the separate Site checkout. Use these two files at the same relative paths when applying this change to a matching full Site. The migration used for acceptance is `drizzle/0000_exotic_rick_jones.sql` (SHA-256 `b530592c4a9e3dd951ae86d6b8accb8f9694d4cb03f6d0a9e538d1122c24d29e`).

The P0-B delivery ZIP includes the matching Site source and lockfile under `site/`. After extracting the ZIP, use that directory as the full Site root in the commands below.

| Location | Host settings | Scope |
| --- | --- | --- |
| Local Site worker | `CATALOG_DB`, `CATALOG_ID`, `CATALOG_OWNER_ID`, `CATALOG_READER_TOKEN`, `CATALOG_SIGNING_KEY` | Bind a separate synthetic D1 database with a known owner. Use distinct random secrets for the reader and for signing server-issued references and cursors. The legacy `DB` binding has no catalog grant. |
| Project MCP process | `CATALOG_URL`, `CATALOG_READER_TOKEN` | Set the bare numeric loopback origin of the local reader and its dedicated reader secret in the host environment. Keep the signing key on the Site. Restart the project session to refresh its tool list. |
| Trusted Site ingress | Optional `CATALOG_SITE_IDENTITY=trusted-platform` | Enable browser reads only behind an independently verified Sites ingress that overwrites caller-supplied identity headers. Local acceptance uses test principals. The default reader path uses its own bearer credential. |

Each local MCP process represents one reader grant. Callers supply data arguments only. HTTP clients use `GET /api/factor-catalog?tool=…` with the same argument names. The server authenticates, checks the catalog, executes parameterized reads, and returns `schema_version: 1`, `catalog_id` and the tool-specific payload. Unknown or inaccessible references yield no data. A stale factor reference requires a fresh search. Rotating a catalog signing key invalidates its existing references and cursors.

Search caps result size and uses keyset pagination over a catalog. Pages reflect the stored state at each read. The source schema has no original data snapshot, protocol version, or per-row owner. Use a distinct granted binding for each catalog. A single joined query checks the factor revision when reading the replay. The receipt's `version_lineage.stored_result_sha256` identifies the UTF-8 bytes of the stored replay JSON, including whitespace; it changes if the stored result changes. Missing source lineage stays visible and a stored decision is never promoted to a validated strategy.

The Site returns private, non-cacheable responses and a request correlation ID. Audit metadata omits query contents and credentials. Its rate limiter is local to a worker isolate; a restarted or additional isolate has a separate allowance. The MCP client applies its own byte limit and deadline, refuses redirects, and forwards a dedicated bearer only to the configured loopback reader. A D1 read may finish after the response deadline. The API itself issues only SELECT statements.

## Reproduce the isolated check

Use the MCP and Qlib dependencies from [the existing tool setup](RESEARCH_TOOLS.md), the release Rust binary, and a matching full Site checkout with its locked Node dependencies. The acceptance fixture uses disposable catalogs and ephemeral reader credentials. It can run with the original Site services stopped.

```sh
cargo build --locked --release
ALPHALAB_SITE_ROOT=/absolute/path/to/complete/site python3 -I -B tests/test_catalog_mcp.py
python3 -I -B tests/test_catalog_transport.py
python3 -I -B tests/test_research_mcp.py
python3 -I -B tests/codex_mcp_smoke.py
```

To exercise the full Vinext route after building the matching Site, run the compiled
smoke. It copies the build into a temporary directory, applies the existing migration
to a new local D1 database, seeds a synthetic example and calls the five tools through
Codex App Server. The local server and test data are removed on exit.

```sh
python3 -I -B tests/compiled_catalog_smoke.py /absolute/path/to/built/site
```

For a separately prepared local synthetic catalog, the host check also accepts the
search keyword of a seeded factor and the day of its stored replay:

```sh
python3 -I -B tests/codex_mcp_smoke.py --catalog-fixture CompiledFixture 2024-12-16
```

This runs Codex App Server discovery and tool calls in an ephemeral profile, without a model turn. See [the acceptance receipt](evidence/factor-catalog.synthetic.json) for the limits of the checks. Disabling the catalog settings restores the default two-tool MCP inventory. No hosted Site update or production catalog grant is part of this increment.
