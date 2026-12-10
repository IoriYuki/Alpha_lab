"""Exercise the MCP transport boundary with synthetic loopback responses.

Run with python3 -I -B tests/test_catalog_transport.py.
The D1 storage and authorization checks live in the catalog integration tests.
"""

from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from tempfile import TemporaryFile
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


SERVER = Path(__file__).resolve().parents[1] / "integrations/research_mcp/server.py"
LEGACY_TOOLS = {"research_pit_ic", "research_portfolio_replay"}
CATALOG_TOOLS = {"search_factors", "get_factor", "get_replay_evidence"}
TOKEN = "synthetic-fixture-bearer-not-a-real-credential"
CATALOG = "transport-fixture"
REF = "fc1.fixture." + "a" * 43
OTHER_REF = "fc1.other." + "b" * 43


@contextmanager
def endpoint(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            code, headers, body = respond(self.path)
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


@asynccontextmanager
async def connected(environment, diagnostics):
    # Catalog methods must not execute this binary. It is only a host path for startup.
    options = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", str(SERVER), "--binary", sys.executable],
        env=environment,
    )
    async with stdio_client(options, errlog=diagnostics) as (rx, tx):
        async with ClientSession(rx, tx, read_timeout_seconds=timedelta(seconds=10)) as session:
            await session.initialize()
            yield session


def factor_receipt(reference=REF):
    return {
        "schema_version": 1,
        "catalog_id": CATALOG,
        "factor": {
            "factor_ref": reference,
            "name": "Synthetic fixture",
            "definition_version": None,
            "revision_sha256": "0" * 64,
            "evidence_type": "stored_factor_metadata",
            "created_at": "2024-03-01",
            "definition": "Fixture definition",
            "hypothesis": "Fixture hypothesis",
            "parameters": {"percentile": 25},
            "source": {"kind": "isolated_catalog", "catalog_id": CATALOG},
            "missing_version_info": ["data_snapshot", "protocol", "authoritative_definition_version"],
        },
    }


class CatalogTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_absent_or_invalid_configuration_preserves_legacy_tools(self):
        local = "http://127.0.0.1:45001"
        for environment in (
            {},
            {"CATALOG_URL": local},
            {"CATALOG_READER_TOKEN": TOKEN},
            {"CATALOG_URL": local, "CATALOG_READER_TOKEN": "too-short"},
            {"CATALOG_URL": local + "/injected", "CATALOG_READER_TOKEN": TOKEN},
            {"CATALOG_URL": "http://192.0.2.1", "CATALOG_READER_TOKEN": TOKEN},
        ):
            with self.subTest(setting_count=len(environment)), TemporaryFile() as diagnostics:
                async with connected(environment, diagnostics) as session:
                    self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, LEGACY_TOOLS)
                diagnostics.seek(0)
                warning = diagnostics.read()
                self.assertEqual(bool(warning), bool(environment))
                self.assertNotIn(TOKEN.encode(), warning)

    async def test_redirect_cannot_send_reader_token_to_a_different_origin(self):
        with endpoint(lambda _: (200, {}, b"")) as (target, other_requests):
            def redirect(_):
                return 302, {"Location": target + "/unexpected"}, TOKEN.encode()

            with endpoint(redirect) as (origin, requests), TemporaryFile() as diagnostics:
                config = {"CATALOG_URL": origin, "CATALOG_READER_TOKEN": TOKEN}
                async with connected(config, diagnostics) as session:
                    self.assertEqual(
                        {tool.name for tool in (await session.list_tools()).tools},
                        LEGACY_TOOLS | CATALOG_TOOLS,
                    )
                    result = await session.call_tool("get_factor", {"factor_ref": REF})
                    self.assert_clean_error(result)
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0][1], "Bearer " + TOKEN)
                self.assertEqual(other_requests, [])

    async def test_success_shape_binding_and_secret_checked_before_passthrough(self):
        def respond(path):
            query = parse_qs(urlsplit(path).query)
            reference = query["factor_ref"][0]
            marker = reference.split(".")[1]
            receipt = factor_receipt(reference)
            if marker == "extra":
                receipt["factor"]["parameters"]["leaked"] = "unapproved field"
            elif marker == "mismatch":
                receipt["factor"]["factor_ref"] = OTHER_REF
            elif marker in {"secret", "escaped"}:
                receipt["factor"]["hypothesis"] = TOKEN
            encoded = json.dumps(receipt).encode()
            if marker == "escaped":
                encoded = encoded.replace(TOKEN.encode(), b"\\u0073" + TOKEN[1:].encode())
            return 200, {"Content-Type": "application/json"}, encoded

        with endpoint(respond) as (origin, _), TemporaryFile() as diagnostics:
            config = {"CATALOG_URL": origin, "CATALOG_READER_TOKEN": TOKEN}
            async with connected(config, diagnostics) as session:
                baseline = await session.call_tool("get_factor", {"factor_ref": REF})
                self.assertFalse(baseline.isError)
                self.assertEqual(baseline.structuredContent, factor_receipt())
                for marker in ("extra", "mismatch", "secret", "escaped"):
                    with self.subTest(marker=marker):
                        reference = f"fc1.{marker}." + "a" * 43
                        bad = await session.call_tool("get_factor", {"factor_ref": reference})
                        self.assert_clean_error(bad)

    async def test_replay_evidence_requires_stored_result_digest(self):
        day = "2024-02-29"
        digest = "ab" * 32
        assessment = {"label": None, "status": None, "reason": None}

        def respond(path):
            reference = parse_qs(urlsplit(path).query)["factor_ref"][0]
            marker = reference.split(".")[1]
            lineage = {
                "factor_revision_sha256": "0" * 64,
                "record_date_match": True,
                "definition_match": True,
                "research_version_verified": False,
                "missing_fields": ["data_snapshot", "protocol", "authoritative_research_version"],
            }
            if marker != "missing":
                lineage["stored_result_sha256"] = digest.upper() if marker == "uppercase" else digest
            receipt = {
                "schema_version": 1,
                "catalog_id": CATALOG,
                "evidence": {
                    "factor_ref": reference, "day": day, "evidence_type": "stored_replay_evidence",
                    "real": {**assessment, "scope": None, "kind": "unverified_historical_scope"},
                    "teaching": {
                        "kind": "deterministic_teaching_sample", "ratio": None, "cutoff": None, "rows": [],
                    },
                    "source_revision": None, "definition": "Fixture definition", "created_at": "2024-03-01",
                    "version_lineage": lineage,
                    "profits": {
                        "gross_return": None, "net_return": None, "pnl": None,
                        "reason": "no_backtest_profit_evidence",
                    },
                    "research_validated": False, "deployment_permitted": False,
                },
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(receipt).encode()

        with endpoint(respond) as (origin, _), TemporaryFile() as diagnostics:
            config = {"CATALOG_URL": origin, "CATALOG_READER_TOKEN": TOKEN}
            async with connected(config, diagnostics) as session:
                baseline = await session.call_tool("get_replay_evidence", {"factor_ref": REF, "day": day})
                self.assertFalse(baseline.isError)
                self.assertEqual(baseline.structuredContent["evidence"]["version_lineage"]["stored_result_sha256"], digest)
                for marker in ("missing", "uppercase"):
                    with self.subTest(marker=marker):
                        reference = f"fc1.{marker}." + "a" * 43
                        bad = await session.call_tool("get_replay_evidence", {"factor_ref": reference, "day": day})
                        self.assert_clean_error(bad)

    def assert_clean_error(self, result):
        self.assertTrue(result.isError)
        self.assertIsNone(result.structuredContent)
        self.assertNotIn(TOKEN, result.model_dump_json())


if __name__ == "__main__":
    unittest.main(verbosity=2)
