"""Actual workerd/persisted D1 -> Site domain API -> official MCP stdio tests.

ALPHALAB_SITE_ROOT must identify a full Site checkout with its existing
node_modules, migration and lib/factor-catalog.ts. No packages are installed.
Test-only browser identities are injected by catalog_fixture.mjs, never by the
product endpoint or the MCP client. No platform authentication is claimed.
"""
from contextlib import asynccontextmanager
from datetime import timedelta
import base64
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError

ROOT = Path(__file__).resolve().parents[1]
NEW_TOOLS = {"search_factors", "get_factor", "get_replay_evidence"}
OLD_TOOLS = {"research_pit_ic", "research_portfolio_replay"}
ALL_TOOLS = NEW_TOOLS | OLD_TOOLS


class CatalogMcpTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = Path(os.environ.get("ALPHALAB_SITE_ROOT", str(ROOT / "site"))).resolve()
        for relative in ("node_modules", "drizzle/0000_exotic_rick_jones.sql", "lib/factor-catalog.ts"):
            if not (cls.site / relative).exists():
                raise RuntimeError("Set ALPHALAB_SITE_ROOT to a complete Site checkout with its installed dependencies")
        cls.binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
        if not cls.binary.is_absolute() or not cls.binary.is_file():
            raise RuntimeError("ALPHALAB_TEST_BINARY must identify an existing absolute Rust binary")
        cls.storage = tempfile.TemporaryDirectory(prefix="alphalab-catalog-e2e-")
        cls.errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        cls.tokens = {"primary": secrets.token_hex(32), "foreign": secrets.token_hex(32)}
        environment = {"PATH": os.environ.get("PATH", os.defpath), "ALPHALAB_SITE_ROOT": str(cls.site),
                       "ALPHALAB_CATALOG_FIXTURE_DIR": cls.storage.name,
                       "CATALOG_READER_TOKEN": cls.tokens["primary"],
                       "CATALOG_FIXTURE_FOREIGN_TOKEN": cls.tokens["foreign"]}
        # Signing keys are generated inside the D1 fixture and not exported here.
        cls.process = subprocess.Popen(
            ["node", str(ROOT / "tests/catalog_fixture.mjs")], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=cls.errors, text=True, env=environment, cwd=ROOT,
        )
        cls.lines = queue.Queue()
        cls.audit_events = []
        def read_stdout():
            for line in cls.process.stdout:
                cls.lines.put(line)
            cls.lines.put(None)
        cls.reader = threading.Thread(target=read_stdout, daemon=True)
        cls.reader.start()
        try:
            cls.metadata = cls.read_line()
            assert cls.metadata["ready"] is True
            cls.baseline = cls.command("snapshot")
            assert len(cls.baseline["data"]["primary"]["factors"]) == 6
            assert len(cls.baseline["data"]["foreign"]["factors"]) == 2
        except BaseException:
            cls.shutdown(check=False)
            raise

    @classmethod
    def read_line(cls):
        while True:
            try:
                line = cls.lines.get(timeout=40)
            except queue.Empty as error:
                raise RuntimeError("D1 fixture readiness/command timeout") from error
            if line is None:
                cls.errors.seek(0)
                diagnostic = cls.errors.read()[-5000:]
                for token in cls.tokens.values():
                    diagnostic = diagnostic.replace(token, "[redacted]")
                raise RuntimeError("D1 fixture stopped: " + diagnostic)
            value = json.loads(line)
            if value.get("fixture_control") is True:
                return value
            # Workerd forwards the actual domain audit sink on stdout. Keep it
            # separate from control frames and verify the production whitelist.
            assert set(value) == {"schema_version", "request_id", "catalog_id",
                                  "subject_sha256", "tool", "code", "status"}
            assert value["schema_version"] == 1
            assert isinstance(value["request_id"], str)
            for token in cls.tokens.values():
                assert token not in line
            assert "DO_NOT_EXPOSE_SYNTHETIC_RAW" not in line
            cls.audit_events.append(value)

    @classmethod
    def command(cls, command):
        cls.process.stdin.write(json.dumps({"command": command}) + "\n")
        cls.process.stdin.flush()
        result = cls.read_line()
        assert result.get("ok") is True
        return result

    @classmethod
    def shutdown(cls, check=True):
        try:
            if cls.process.poll() is None:
                if check:
                    result = cls.command("stop")
                    assert result["snapshot_sha256"] == cls.baseline["sha256"]
                    cls.process.stdin.close()
                else:
                    cls.process.stdin.close()
                try:
                    cls.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    cls.process.terminate()
                    cls.process.wait(timeout=5)
            if check:
                assert cls.process.returncode == 0
                print(json.dumps({"catalog_e2e": "real_workerd_persisted_d1",
                                  "versions": cls.metadata["versions"],
                                  "module_sha256": cls.metadata["module_sha256"],
                                  "migration_sha256": cls.metadata["migration_sha256"],
                                  "logical_data_sha256": cls.baseline["sha256"],
                                  "persisted_sqlite_files": len(cls.metadata["sqlite_files"]),
                                  "stored_data_unchanged": True,
                                  "sanitized_audit_events": len(cls.audit_events),
                                  "platform_identity_verified": False}))
        finally:
            if cls.process.poll() is None:
                cls.process.kill()
                cls.process.wait(timeout=5)
            for pipe in (cls.process.stdin, cls.process.stdout):
                if pipe and not pipe.closed:
                    pipe.close()
            cls.reader.join(timeout=1)
            cls.errors.close()
            cls.storage.cleanup()

    @classmethod
    def tearDownClass(cls):
        cls.shutdown()

    def setUp(self):
        # Fresh worker isolates reset rate buckets, while the same on-disk D1 is
        # reopened without migrations or seeding. The fixture compares all rows.
        self.__class__.metadata = self.command("restart")
        self.assertEqual(self.metadata["snapshot_sha256"], self.baseline["sha256"])

    def tearDown(self):
        current = self.command("snapshot")
        self.assertEqual(current["sha256"], self.baseline["sha256"])
        self.assertEqual(current["data"], self.baseline["data"])
        self.assertGreaterEqual(len(current["sqlite_files"]), 2)

    def api(self, parameters, *, catalog="primary", token="configured", path="/api/factor-catalog",
            method="GET", headers=None):
        origin = urlsplit(self.metadata[catalog + "_url"])
        self.assertEqual(origin.hostname, "127.0.0.1")
        request_headers = dict(headers or {})
        actual_token = self.tokens[catalog] if token == "configured" else token
        if actual_token is not None:
            request_headers["Authorization"] = "Bearer " + actual_token
        connection = http.client.HTTPConnection(origin.hostname, origin.port, timeout=15)
        try:
            connection.request(method, path + "?" + urlencode(parameters), headers=request_headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            for secret in self.tokens.values():
                self.assertNotIn(secret, raw)
            self.assertEqual(response.getheader("Cache-Control"), "private, no-store")
            self.assertTrue(response.getheader("X-Request-Id"))
            return response.status, json.loads(raw)
        finally:
            connection.close()

    def search(self, *, keyword="", limit=10, catalog="primary", **kwargs):
        status, body = self.api({"tool":"search_factors", "keyword":keyword, "limit":limit}, catalog=catalog, **kwargs)
        self.assertEqual(status, 200, body)
        return body

    def named_ref(self, name):
        return next(item["factor_ref"] for item in self.search()["items"] if item["name"] == name)

    @asynccontextmanager
    async def mcp(self, *, catalog="primary", token="configured", configured=True):
        with tempfile.TemporaryDirectory(prefix="alphalab-catalog-mcp-") as working:
            sentinel = Path(working) / "unchanged-sentinel"
            sentinel.write_text("synthetic catalog MCP fixture", encoding="utf-8")
            environment = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE":"1"}
            if configured:
                environment.update({"CATALOG_URL":self.metadata[catalog + "_url"],
                                    "CATALOG_READER_TOKEN": self.tokens[catalog] if token == "configured" else token})
            parameters = StdioServerParameters(command=sys.executable,
                args=["-I","-B",str(ROOT / "integrations/research_mcp/server.py"),"--binary",str(self.binary)],
                env=environment, cwd=working)
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errors:
                async with stdio_client(parameters, errlog=errors) as (reader, writer):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=40)) as session:
                        await session.initialize()
                        yield session
            self.assertEqual(sentinel.read_text(), "synthetic catalog MCP fixture")
            self.assertEqual([p.name for p in Path(working).iterdir()], [sentinel.name])

    def unwrap(self, result):
        self.assertFalse(result.isError, "Catalog tool returned an MCP error")
        if result.structuredContent is not None:
            body = result.structuredContent
        else:
            texts = [block.text for block in result.content if block.type == "text"]
            self.assertEqual(len(texts), 1)
            body = json.loads(texts[0])
        self.assertIsInstance(body, dict)
        for token in self.tokens.values():
            self.assertNotIn(token, json.dumps(body))
        return body

    async def rejected(self, session, tool, arguments):
        try:
            reply = await session.call_tool(tool, arguments)
        except McpError:
            return
        self.assertTrue(reply.isError, "Invalid catalog call was accepted")
        message = " ".join(block.text for block in reply.content if block.type == "text")
        for token in self.tokens.values():
            self.assertNotIn(token, message)
        self.assertNotIn("DO_NOT_EXPOSE_SYNTHETIC_RAW", message)

    async def test_all_three_tools_match_real_d1_api_receipts(self):
        async with self.mcp(configured=False) as session:
            self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, OLD_TOOLS)
        async with self.mcp() as session:
            self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, ALL_TOOLS)
            expected = self.search()
            actual = self.unwrap(await session.call_tool("search_factors", {"keyword":"", "limit":10}))
            self.assertEqual(actual, expected)
            self.assertEqual(actual["schema_version"], 1)
            self.assertEqual(actual["catalog_id"], self.metadata["catalog_id"])
            self.assertEqual(len(actual["items"]), 6)
            self.assertEqual(actual["items"][0]["name"], "Boundary Max SYNTHETIC")
            factor_ref = next(item["factor_ref"] for item in actual["items"] if item["name"] == "Momentum Alpha SYNTHETIC")
            for tool, arguments, key in [
                ("get_factor", {"factor_ref":factor_ref}, "factor"),
                ("get_replay_evidence", {"factor_ref":factor_ref,"day":"2024-12-13"}, "evidence"),
            ]:
                status, expected = self.api({"tool":tool, **arguments})
                self.assertEqual(status, 200)
                actual = self.unwrap(await session.call_tool(tool, arguments))
                self.assertEqual(actual, expected)
                self.assertEqual(actual[key]["factor_ref"], factor_ref)

    async def test_signed_pagination_binds_keyword_limit_subject_and_signing_key(self):
        initial = self.search(keyword="Momentum", limit=1)
        cursor = initial["next_cursor"]
        self.assertIsInstance(cursor, str)
        names = [initial["items"][0]["name"]]
        while cursor is not None:
            status, page = self.api({"tool":"search_factors","keyword":"Momentum","limit":1,"cursor":cursor})
            self.assertEqual(status, 200)
            names.extend(item["name"] for item in page["items"])
            cursor = page["next_cursor"]
        self.assertEqual(names, ["Momentum Delta SYNTHETIC", "Momentum Beta SYNTHETIC", "Momentum Alpha SYNTHETIC"])
        self.assertEqual(len(set(names)), 3)
        cursor = initial["next_cursor"]
        async with self.mcp() as session:
            arguments = {"keyword":"Momentum","limit":1,"cursor":cursor}
            self.assertEqual(self.unwrap(await session.call_tool("search_factors", arguments)), self.api({"tool":"search_factors",**arguments})[1])
            for bad in [{**arguments,"keyword":"Value"}, {**arguments,"limit":2}, {**arguments,"cursor":cursor+"x"}]:
                self.assertEqual(self.api({"tool":"search_factors",**bad})[0], 400)
                await self.rejected(session,"search_factors",bad)
        owner_page = self.search(limit=1,token=None,path="/__fixture/browser-owner")
        self.assertEqual(self.api({"tool":"search_factors","limit":1,"cursor":owner_page["next_cursor"]})[0],400)
        self.assertEqual(len(self.search(keyword="%_")["items"]),1)
        self.assertEqual(self.search(keyword="' OR 1=1 --")["items"],[])
        # Knowing the reader capability must not permit signing modified refs.
        reference = self.named_ref("Momentum Alpha SYNTHETIC")
        purpose, payload, _ = reference.split(".")
        decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        decoded[1] = 2
        payload = base64.urlsafe_b64encode(json.dumps(decoded,separators=(",", ":")).encode()).decode().rstrip("=")
        signature = base64.urlsafe_b64encode(hmac.new(self.tokens["primary"].encode(),(purpose+"."+payload).encode(),hashlib.sha256).digest()).decode().rstrip("=")
        forged = purpose+"."+payload+"."+signature
        self.assertEqual(self.api({"tool":"get_factor","factor_ref":forged})[0],404)

    async def test_capability_owner_foreign_catalog_and_forged_identity_are_isolated(self):
        query = {"tool":"search_factors"}
        for token in [None, "0"*64, self.tokens["foreign"]]:
            self.assertEqual(self.api(query,token=token)[0],401)
        self.assertEqual(self.api(query,token=None,headers={"X-Alpha-User-Id":"fixture-owner-primary","oai-authenticated-user-id":"fixture-owner-primary"})[0],401)
        self.assertEqual(self.api(query,token=None,path="/__fixture/browser-owner")[0],200)
        self.assertEqual(self.api(query,token=None,path="/__fixture/browser-other")[0],403)
        self.assertEqual(self.api(query,token=None,path="/__fixture/untrusted-owner")[0],401)
        self.assertEqual(self.api(query,token="0"*64,path="/__fixture/browser-owner")[0],401)
        self.assertEqual(self.api(query,path="/__fixture/no-catalog-db")[0],503)
        reference = self.named_ref("Momentum Alpha SYNTHETIC")
        foreign_page = self.search(catalog="foreign",limit=1)
        foreign_ref = foreign_page["items"][0]["factor_ref"]
        self.assertEqual(self.api({"tool":"get_factor","factor_ref":reference},catalog="foreign")[0],404)
        self.assertEqual(self.api({"tool":"get_factor","factor_ref":foreign_ref})[0],404)
        self.assertEqual(self.api({"tool":"search_factors","limit":1,"cursor":foreign_page["next_cursor"]})[0],400)
        async with self.mcp() as session:
            await self.rejected(session,"get_factor",{"factor_ref":foreign_ref})
            await self.rejected(session,"get_factor",{"factor_ref":"1"})
        async with self.mcp(token=self.tokens["foreign"]) as session:
            await self.rejected(session,"search_factors",{})

    async def test_invalid_arguments_missing_evidence_and_limits_fail_without_breaking_session(self):
        reference = self.named_ref("Momentum Alpha SYNTHETIC")
        bad = [
            ("search_factors",{"limit":0}), ("search_factors",{"limit":26}),
            ("search_factors",{"limit":1.5}), ("search_factors",{"keyword":"x"*81}),
            ("search_factors",{"cursor":"x"*513}), ("search_factors",{"owner":"other"}),
            ("get_factor",{}), ("get_factor",{"factor_ref":1}),
            ("get_factor",{"factor_ref":reference,"path":"ignored.sqlite"}),
            ("get_replay_evidence",{"factor_ref":reference,"day":"2024-02-30"}),
        ]
        async with self.mcp() as session:
            for tool, arguments in bad:
                await self.rejected(session,tool,arguments)
            await self.rejected(session,"get_replay_evidence",{"factor_ref":reference,"day":"2024-12-14"})
            self.assertEqual(self.unwrap(await session.call_tool("get_factor",{"factor_ref":reference}))["factor"]["name"],"Momentum Alpha SYNTHETIC")
        self.assertEqual(self.api({"tool":"get_replay_evidence","factor_ref":reference,"day":"2024-12-14"})[0],404)
        for parameters in [[("tool","search_factors"),("limit","1"),("limit","2")],
                           [("tool","search_factors"),("owner","other")]]:
            self.assertEqual(self.api(parameters)[0],400)
        self.assertEqual(self.api({"tool":"search_factors"},method="POST")[0],405)
        self.assertIn(self.api({"tool":"get_factor","factor_ref":"forged-raw-id-1"})[0],(400,404))

    async def test_teaching_and_sparse_rows_never_create_returns_or_adoption(self):
        async with self.mcp() as session:
            for name, populated in [("Momentum Alpha SYNTHETIC",True),("Momentum Beta SYNTHETIC",False)]:
                reference = self.named_ref(name)
                arguments = {"factor_ref":reference,"day":"2024-12-13"}
                reply = self.unwrap(await session.call_tool("get_replay_evidence",arguments))
                self.assertEqual(reply,self.api({"tool":"get_replay_evidence",**arguments})[1])
                evidence = reply["evidence"]
                self.assertEqual(evidence["teaching"]["kind"],"deterministic_teaching_sample")
                self.assertEqual(evidence["real"]["kind"],"unverified_historical_scope")
                self.assertEqual(evidence["profits"],{"gross_return":None,"net_return":None,"pnl":None,"reason":"no_backtest_profit_evidence"})
                self.assertIs(evidence["research_validated"],False)
                self.assertIs(evidence["deployment_permitted"],False)
                self.assertNotIn("DO_NOT_EXPOSE_SYNTHETIC_RAW",json.dumps(reply))
                factor_id = next(row["id"] for row in self.baseline["data"]["primary"]["factors"] if row["name"] == name)
                stored = next(row for row in self.baseline["data"]["primary"]["replays"]
                              if row["factor_id"] == factor_id and row["day"] == "2024-12-13")
                self.assertEqual(evidence["version_lineage"]["stored_result_sha256"],
                                 hashlib.sha256(stored["result"].encode("utf-8")).hexdigest())
                self.assertIs(evidence["version_lineage"]["research_version_verified"],False)
                if populated:
                    self.assertEqual(evidence["teaching"]["ratio"],0.65)
                    self.assertEqual(evidence["teaching"]["cutoff"],1)
                else:
                    self.assertIsNone(evidence["teaching"]["ratio"])
                    self.assertIsNone(evidence["teaching"]["cutoff"])
                    self.assertIsNone(evidence["real"]["status"])

    async def test_workerd_restart_reads_the_same_actual_persisted_d1_files(self):
        before = self.search(limit=2)
        old_files = [item["path"] for item in self.metadata["sqlite_files"]]
        self.__class__.metadata = self.command("restart")
        self.assertEqual(self.metadata["snapshot_sha256"],self.baseline["sha256"])
        self.assertEqual([item["path"] for item in self.metadata["sqlite_files"]],old_files)
        for item in self.metadata["sqlite_files"]:
            self.assertGreater(item["bytes"],0)
            self.assertTrue((Path(self.storage.name)/item["path"]).is_file())
        self.assertEqual(self.search(limit=2),before)
        async with self.mcp() as session:
            self.assertEqual(self.unwrap(await session.call_tool("search_factors",{"limit":2})),before)

    async def test_rate_limit_refuses_reads_without_changing_stored_data(self):
        for _ in range(60):
            self.assertEqual(self.api({"tool":"search_factors","limit":1})[0],200)
        status, body = self.api({"tool":"search_factors","limit":1})
        self.assertEqual(status,429)
        self.assertEqual(body,{"error":{"code":"RATE_LIMITED"}})
        async with self.mcp() as session:
            await self.rejected(session,"search_factors",{"limit":1})


if __name__ == "__main__":
    unittest.main(verbosity=2)
