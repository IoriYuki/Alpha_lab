"""Real prior-release ledgers read by the new owner-scoped order evidence API.

Only disposable synthetic state is written, using the real prior executable.
New-release HTTP/MCP reads run without Python and never approve or recompute.
No blocked portfolio archive is fabricated: that branch is not a real fixture
produced by the fixed prior recipes in this acceptance.

Set ALPHALAB_PRIOR_RUN_BINARY to an explicitly preserved prior executable and
ALPHALAB_TEST_BINARY to the new executable. Without the prior path this upgrade
acceptance is skipped; a supplied invalid path is an error.
"""

from contextlib import asynccontextmanager, closing
from datetime import timedelta
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
_PRIOR_PATH = os.environ.get("ALPHALAB_PRIOR_RUN_BINARY")
PRIOR = Path(_PRIOR_PATH) if _PRIOR_PATH else None
OWNER = "archived-order-owner"
OTHER = "archived-order-other"
BASE = "/v1/workspace/research/runs"
ENDPOINT = BASE + "/attempt-orders"
_spec = importlib.util.spec_from_file_location("_archived_orders_http_fixture", ROOT / "tests/research_runs_http.py")
helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helper)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def tree_hashes(directory):
    return {str(path.relative_to(directory)): None if path.is_dir() else sha(path.read_bytes())
            for path in sorted(directory.rglob("*"))}


def workspace_rows(directory):
    with closing(sqlite3.connect(f"file:{directory / 'workspace.sqlite3'}?mode=ro", uri=True)) as db:
        return {"schema": db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall(),
                "sequences": db.execute("SELECT name,seq FROM sqlite_sequence ORDER BY name").fetchall(),
                "meta": db.execute("SELECT * FROM meta").fetchall(),
                "tasks": db.execute("SELECT * FROM tasks ORDER BY id").fetchall(),
                "events": db.execute("SELECT * FROM events ORDER BY seq").fetchall()}


def public_state_hashes(state):
    # Capabilities and their hashes are deliberately excluded from the report.
    return {"research_database_sha256": state["research"]["runs.sqlite3"],
            "workspace_database_sha256": state["workspace"]["workspace.sqlite3"]}


class ArchivedOrderTests(unittest.IsolatedAsyncioTestCase):
    observations = {}

    @classmethod
    def setUpClass(cls):
        if PRIOR is None:
            raise unittest.SkipTest("Set ALPHALAB_PRIOR_RUN_BINARY to an explicitly preserved prior release")
        helper.ResearchRunsHttpTests.setUpClass()
        cls.binary = helper.ResearchRunsHttpTests.binary
        if not PRIOR.is_absolute() or not PRIOR.is_file():
            raise RuntimeError("Select the preserved absolute ALPHALAB_PRIOR_RUN_BINARY")
        cls.h = helper.ResearchRunsHttpTests("runTest")
        cls.h.setUp()
        try:
            cls.prepare_old_ledger()
        except BaseException:
            cls.h.tearDown()
            raise

    @classmethod
    def prepare_old_ledger(cls):
        h = cls.h
        h.binary = PRIOR
        worker_dir = h.root / "trusted-old-worker-failure"
        worker_dir.mkdir()
        marker = worker_dir / "calls"
        executable = worker_dir / "python3"
        executable.write_text("#!/bin/sh\nprintf 'failed\\n' >> '" + str(marker) + "'\nexit 7\n")
        executable.chmod(0o700)
        h.path_override = str(worker_dir)
        h.start(agent_owner=OWNER)
        failed = h.submit({"idempotency_key": "historical-retry", "question": "Preserve an earlier synthetic worker failure.",
                           "fixture": "portfolio_v1", "budget_units": 2}, owner=OWNER)
        h.approve(failed, owner=OWNER)
        failed = h.terminal(failed["run_id"], "failed", owner=OWNER)
        h.assertEqual(marker.read_text().splitlines(), ["failed"])
        h.assertEqual(failed["manifest"]["error"], "worker_failed")
        h.assertEqual(failed["manifest"]["resource_usage"]["subprocesses"][0]["exit_code"], 7)
        h.stop()
        h.path_override = None
        h.start(agent_owner=OWNER, without_python=False)
        code, _ = h.call("POST", BASE + "/" + failed["run_id"] + "/approve",
                         {"definition_sha256": failed["definition_sha256"], "expected_attempt": 1}, owner=OWNER)
        h.assertEqual(code, 200)
        retried = h.terminal(failed["run_id"], "succeeded", owner=OWNER, spent=2, attempts=2)
        h.assertEqual(retried["attempts"][0], failed["attempts"][0])
        cls.ids = {"retry": retried["run_id"]}
        for arm in ("baseline", "candidate"):
            run = h.submit({"idempotency_key": f"archived-pair.{arm}",
                            "question": "Preserve a common synthetic paired portfolio archive.",
                            "fixture": f"portfolio_study_{arm}_v1", "budget_units": 1}, owner=OWNER)
            h.approve(run, owner=OWNER)
            run = h.terminal(run["run_id"], "succeeded", owner=OWNER)
            cls.ids[arm] = run["run_id"]
        cls.foreign = h.submit({"idempotency_key": "foreign-pending", "question": "PRIVATE_FOREIGN_ORDER_DRAFT",
                                "fixture": "portfolio_v1", "budget_units": 1}, owner=OTHER)
        cls.pending = h.submit({"idempotency_key": "owner-pending", "question": "Unapproved synthetic portfolio draft.",
                                "fixture": "portfolio_v1", "budget_units": 1}, owner=OWNER)
        cls.runs = {name: h.get(run_id, owner=OWNER) for name, run_id in cls.ids.items()}
        cls.pending = h.get(cls.pending["run_id"], owner=OWNER)
        cls.foreign = h.get(cls.foreign["run_id"], owner=OTHER)
        h.stop()
        cls.old_state = {"workspace": tree_hashes(h.workspace), "research": tree_hashes(h.research)}
        cls.raw_archives = {}
        # Read the original stored TEXT bytes, before any new binary is started.
        with closing(sqlite3.connect(f"file:{h.research / 'runs.sqlite3'}?mode=ro", uri=True)) as db:
            for name, run_id in cls.ids.items():
                definition_raw, definition_sha = db.execute("SELECT definition,digest FROM runs WHERE id=?", (run_id,)).fetchone()
                for attempt, manifest_raw, manifest_sha, result_raw in db.execute(
                        "SELECT attempt,manifest,sha256,result FROM run_attempts WHERE run_id=? ORDER BY attempt", (run_id,)):
                    approval_raw, approval_sha = db.execute(
                        "SELECT document,sha256 FROM run_approvals WHERE run_id=? AND attempt=?", (run_id, attempt)).fetchone()
                    cls.raw_archives[(run_id, attempt)] = {
                        "definition_raw": definition_raw, "definition_sha": definition_sha,
                        "approval_raw": approval_raw, "approval_sha": approval_sha,
                        "manifest_raw": manifest_raw, "manifest_sha": manifest_sha, "result_raw": result_raw,
                    }
        h.assertTrue({"workspace": tree_hashes(h.workspace), "research": tree_hashes(h.research)} == cls.old_state,
                     "Reading original SQL TEXT changed state bytes")
        old_workspace_rows = workspace_rows(h.workspace)
        h.binary = cls.binary
        startup_after = time.time()
        h.start(agent_owner=OWNER, without_python=True)
        cls.assert_startup_only(cls.old_state, old_workspace_rows, startup_after)
        cls.work = h.root / "readonly-mcp-cwd"
        cls.work.mkdir()
        (cls.work / "sentinel").write_bytes(b"Read old portfolio evidence without writing caller state.\n")
        cls.observations["prior_release_setup"] = {
            "prior_binary": str(PRIOR), "prior_binary_sha256": sha(PRIOR.read_bytes()),
            "new_binary": str(cls.binary), "new_binary_sha256": sha(cls.binary.read_bytes()),
            "old_run_ids": cls.ids, "terminal_attempts": 4, "owner_spent_units": 4,
            "explicit_prior_worker_exit_code": 7, "approved_after_upgrade": 0,
            "research_database_sha256": cls.old_state["research"]["runs.sqlite3"],
            "workspace_startup_recovery_events_added": 1,
            "archived_block_coverage": "not_exercised_no_fabricated_blocked_portfolio_archive",
        }

    @classmethod
    def assert_startup_only(cls, before, old_workspace_rows, earliest):
        h = cls.h
        after = {"workspace": tree_hashes(h.workspace), "research": tree_hashes(h.research)}
        h.assertTrue(after["research"] == before["research"], "Research state bytes changed across restart")
        h.assertTrue({k: v for k, v in after["workspace"].items() if k != "workspace.sqlite3"}
                     == {k: v for k, v in before["workspace"].items() if k != "workspace.sqlite3"},
                     "Non-database workspace bytes changed across restart")
        current = workspace_rows(h.workspace)
        h.assertEqual(current["schema"], old_workspace_rows["schema"])
        h.assertEqual(current["meta"], old_workspace_rows["meta"])
        h.assertEqual(current["tasks"], old_workspace_rows["tasks"])
        h.assertEqual(current["events"][:-1], old_workspace_rows["events"])
        event = current["events"][-1]
        h.assertEqual(event[0], old_workspace_rows["events"][-1][0] + 1)
        h.assertEqual(event[1:4], ("service", "system", "startup_recovery"))
        h.assertEqual(current["sequences"], [("events", event[0])])
        h.assertEqual(old_workspace_rows["sequences"], [("events", event[0] - 1)])
        h.assertIsInstance(event[4], (int, float))
        h.assertLessEqual(earliest, event[4])
        h.assertLessEqual(event[4], time.time())
        return after

    @classmethod
    def tearDownClass(cls):
        try:
            target = os.environ.get("ALPHALAB_ARCHIVED_ORDERS_REPORT")
            if target:
                Path(target).write_text(json.dumps({"scope": "isolated_prior_release_portfolio_order_acceptance",
                    "cases": cls.observations, "real_model_calls": 0, "scientific_validation": False},
                    ensure_ascii=False, indent=2) + "\n")
        finally:
            cls.h.tearDown()

    def setUp(self):
        self.before = self.state_hashes()

    def tearDown(self):
        self.assertTrue(self.state_hashes() == self.before, "State bytes changed during read-only API calls")
        self.assertTrue(self.state_hashes()["research"] == self.old_state["research"],
                        "Original research archive bytes changed")

    def state_hashes(self):
        return {"workspace": tree_hashes(self.h.workspace), "research": tree_hashes(self.h.research)}

    @asynccontextmanager
    async def client(self, *, token=None):
        parameters = StdioServerParameters(command=sys.executable,
            args=["-I", "-B", str(SERVER), "--binary", str(self.binary)], cwd=self.work,
            env={"PATH": str(self.h.root / "no-mcp-worker"), "ALPHALAB_RESEARCH_READ_TOOLS": "1",
                 "ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS": "1",
                 "SYNTHETIC_RUN_URL": f"http://{self.h.host}:{self.h.port}",
                 "SYNTHETIC_RUN_TOKEN": self.h.agent_token if token is None else token})
        before = tree_hashes(self.work)
        with tempfile.TemporaryFile() as diagnostics:
            async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=15)) as session:
                    await session.initialize()
                    self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, {
                        "research_pit_ic", "research_portfolio_replay", "submit_research", "get_run_status",
                        "check_data_admission", "list_datasets", "get_backtest_results",
                        "inspect_portfolio_orders", "get_portfolio_order_evidence"})
                    yield session
        self.assertEqual(tree_hashes(self.work), before)

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        self.assertIsInstance(response.structuredContent, dict)
        self.assertEqual([json.loads(block.text) for block in response.content if block.type == "text"], [response.structuredContent])
        for secret in (self.h.token, self.h.agent_token):
            self.assertNotIn(secret, response.model_dump_json())
        return response.structuredContent

    def direct(self, body=None, *, method="POST", owner=None, token=None, raw=None):
        headers = {"Authorization": "Bearer " + (self.h.agent_token if token is None else token)}
        if owner is not None:
            headers["X-Alpha-User-Id"] = owner
        if raw is None and body is not None:
            raw = encode(body)
        if raw is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(self.h.host, self.h.port, timeout=10)
        try:
            connection.request(method, ENDPOINT, body=raw, headers=headers)
            response = connection.getresponse()
            content = response.read()
            for secret in (self.h.token, self.h.agent_token):
                self.assertNotIn(secret.encode(), content)
            return response.status, json.loads(content), content
        finally:
            connection.close()

    def assert_original_archive(self, run, attempt):
        raw = self.raw_archives[(run["run_id"], attempt)]
        definition = json.loads(raw["definition_raw"])
        approval = json.loads(raw["approval_raw"])
        manifest = json.loads(raw["manifest_raw"])
        result = None if raw["result_raw"] is None else json.loads(raw["result_raw"])
        self.assertEqual(sha(raw["definition_raw"].encode()), raw["definition_sha"])
        self.assertEqual(sha(raw["approval_raw"].encode()), raw["approval_sha"])
        self.assertEqual(sha(raw["manifest_raw"].encode()), raw["manifest_sha"])
        self.assertEqual(None if raw["result_raw"] is None else sha(raw["result_raw"].encode()), manifest["result_sha256"])
        self.assertEqual(raw["definition_sha"], run["definition_sha256"])
        self.assertEqual(manifest["definition_sha256"], raw["definition_sha"])
        self.assertEqual(manifest["approval_sha256"], raw["approval_sha"])
        self.assertEqual(manifest["run_id"], run["run_id"])
        self.assertEqual(manifest["attempt"], attempt)
        self.assertEqual(approval["owner"], OWNER)
        self.assertEqual(manifest["work_units"], 1)
        docs = definition["inputs"]["documents"]
        self.assertEqual(sha(encode(docs)), definition["inputs"]["sha256"])
        parsed = {}
        for document in docs:
            contents = document["content"].encode()
            self.assertEqual(len(contents), document["bytes"])
            self.assertEqual(sha(contents), document["sha256"])
            self.assertEqual(document["encoding"], "utf-8")
            parsed[document["slot"]] = json.loads(contents)
        query_doc = next(document for document in docs if document["slot"] == "query")
        return raw, definition, approval, manifest, result, parsed, query_doc

    def independent_fills(self, query, quotes, result):
        cash = query["initial_cash_minor"]
        positions, ledger, rows, fills = {}, [], [], []
        for ordinal, execution in enumerate(result["executions"], 1):
            instrument, side, tick = execution["instrument"], execution["side"], execution["execution_utc_s"]
            self.assertLessEqual(query["rule_from_utc_s"], tick)
            self.assertLess(tick, query["rule_until_utc_s"])
            prefix = "ask" if side == "buy" else "bid"
            selected = {}
            for field in (prefix + "_minor", prefix + "_lots"):
                matches = [record for record in quotes["records"] if record["key"] == {
                    "instrument": instrument, "field": field, "period_end_utc_s": tick}]
                self.assertEqual(len(matches), 1)
                record = matches[0]
                self.assertEqual(record["state"], "value")
                self.assertLessEqual(record["published_at_utc_s"], tick)
                self.assertLessEqual(record["received_at_utc_s"], tick)
                selected[field] = record["value"]
            quantity = query["lot_size"] * query["lots"]
            price = selected[prefix + "_minor"]
            self.assertGreaterEqual(selected[prefix + "_lots"], query["lots"])
            self.assertIs(type(price), int)
            fee = max(query["minimum_fee_minor"],
                      (quantity * price * query["buy_fee_bps" if side == "buy" else "sell_fee_bps"] + 5000) // 10000)
            if side == "buy":
                self.assertNotIn(instrument, positions)
                positions[instrument] = quantity
                cash -= quantity * price + fee
            else:
                self.assertEqual(positions.pop(instrument), quantity)
                cash += quantity * price - fee
            self.assertGreaterEqual(cash, 0)
            period = execution["period"]
            if period is None:
                self.assertEqual(tick, query["liquidation_utc_s"])
            else:
                self.assertEqual(tick, query["periods"][period - 1]["execution_utc_s"])
            self.assertEqual(execution["quantity"], quantity)
            self.assertEqual(execution["price_minor"], price)
            self.assertEqual(execution["fee_minor"], fee)
            self.assertEqual(execution["cash_after_minor"], cash)
            rows.append({"ordinal": ordinal, "period": period, "tick_utc_s": tick, "instrument": instrument,
                         "side": side, "quantity": quantity, "price_minor": price, "fee_minor": fee,
                         "cash_after_minor": cash, "execution_sha256": sha(encode(execution))})
            ledger.append({"cash": cash, "positions": dict(positions)})
            fills.append({"instrument": instrument, "side": side, "quantity": quantity, "price": price, "fee": fee})
        self.assertEqual(positions, {})
        self.assertEqual(result["ending_cash_minor"], cash)
        self.assertEqual(result["ledger"], ledger)
        self.assertEqual(result["total_fees_minor"], sum(row["fee_minor"] for row in rows))
        self.assertEqual(result["worker_input"], {"initial_cash": query["initial_cash_minor"], "fills": fills})
        self.assertEqual(result["input_sha256"], sha(encode(result["worker_input"])))
        self.assertIs(result["ledger_verified"], True)
        return rows

    def assert_receipt(self, value, run, attempt):
        raw, definition, approval, manifest, result, documents, query_doc = self.assert_original_archive(run, attempt)
        self.assertEqual(set(value), {"schema_version", "scope", "run_id", "attempt", "fixture", "attempt_status",
            "definition_sha256", "approval_sha256", "manifest_sha256", "result_sha256", "inputs_sha256", "query_sha256",
            "coverage", "orders", "ledger", "block", "error", "archived_fill_count", "predeclared_intent_count",
            "unreached_count", "fully_known_fill_rate", "recomputed", "synthetic_only", "research_validated", "deployment_permitted"})
        self.assertEqual(value["schema_version"], 1)
        self.assertEqual(value["scope"], "synthetic_archived_portfolio_orders")
        self.assertEqual(value["run_id"], run["run_id"])
        self.assertEqual(value["attempt"], attempt)
        self.assertEqual(value["fixture"], definition["fixture"])
        self.assertEqual(value["attempt_status"], manifest["status"])
        self.assertEqual(value["definition_sha256"], raw["definition_sha"])
        self.assertEqual(value["approval_sha256"], raw["approval_sha"])
        self.assertEqual(value["manifest_sha256"], raw["manifest_sha"])
        self.assertEqual(value["result_sha256"], manifest["result_sha256"])
        self.assertEqual(value["inputs_sha256"], definition["inputs"]["sha256"])
        self.assertEqual(value["query_sha256"], query_doc["sha256"])
        self.assertIsNone(value["predeclared_intent_count"])
        self.assertIsNone(value["unreached_count"])
        self.assertIsNone(value["fully_known_fill_rate"])
        self.assertIs(value["recomputed"], False)
        self.assertIs(value["synthetic_only"], True)
        self.assertIs(value["research_validated"], False)
        self.assertIs(value["deployment_permitted"], False)
        self.assertEqual(value["error"], manifest["error"])
        self.assertIsNone(value["block"])
        if result is None:
            self.assertEqual(manifest["status"], "failed")
            self.assertEqual(value["coverage"], "no_archived_result")
            self.assertEqual(value["orders"], [])
            self.assertIsNone(value["ledger"])
            self.assertIsNone(value["archived_fill_count"])
        else:
            self.assertEqual(manifest["status"], "succeeded")
            self.assertEqual(value["coverage"], "archived_fills")
            self.assertEqual(result["query_sha256"], query_doc["sha256"])
            self.assertEqual(documents["query"]["quote_snapshot_sha256"],
                             next(d["sha256"] for d in definition["inputs"]["documents"] if d["slot"] == "quotes"))
            rows = self.independent_fills(documents["query"], documents["quotes"], result["result"])
            self.assertEqual(value["orders"], rows)
            self.assertEqual(value["archived_fill_count"], len(rows))
            self.assertEqual(value["ledger"], {**{field: result["result"][field] for field in
                              ("engine", "engine_commit", "worker_sha256", "input_sha256")}, "fill_count": len(rows)})

    async def test_prior_failure_retry_and_paired_archives_are_exact_attempt_reads(self):
        selected = [("retry", 1), ("retry", 2), ("baseline", 1), ("candidate", 1)]
        observations = {}
        async with self.client() as session:
            for name, attempt in selected:
                run = self.runs[name]
                body = {"run_id": run["run_id"], "attempt": attempt}
                status, http_value, raw = self.direct(body)
                self.assertEqual(status, 200, http_value)
                self.assert_receipt(http_value, run, attempt)
                actual = self.unwrap(await session.call_tool("get_portfolio_order_evidence", body))
                self.assertEqual(actual, http_value)
                self.assertEqual(self.unwrap(await session.call_tool("get_portfolio_order_evidence", body)), actual)
                self.assertEqual(self.direct(body)[2], raw)
                compatible = self.unwrap(await session.call_tool("get_backtest_results", body))
                archived = run["attempts"][attempt - 1]
                self.assertEqual(compatible["attempt_status"], actual["attempt_status"])
                self.assertEqual(compatible["manifest"], archived["manifest"])
                self.assertEqual(compatible["manifest_sha256"], actual["manifest_sha256"])
                self.assertEqual(compatible["result_sha256"], actual["result_sha256"])
                self.assertIs(compatible["recomputed"], False)
                if attempt == 1 and name == "retry":
                    self.assertIsNone(compatible["result"])
                    self.assertEqual(compatible["error"], "worker_failed")
                else:
                    self.assertEqual(compatible["result"]["result"]["ending_cash_minor"], actual["orders"][-1]["cash_after_minor"])
                observations[f"{name}:{attempt}"] = actual
        self.assertNotEqual(observations["retry:1"]["manifest_sha256"], observations["retry:2"]["manifest_sha256"])
        self.assertEqual(observations["retry:1"]["attempt_status"], "failed")
        self.assertEqual(observations["retry:2"]["orders"][-1]["cash_after_minor"], 2070)
        self.assertEqual(len(observations["retry:2"]["orders"]), 6)
        self.observations["exact_archives"] = observations

    async def test_closed_requests_owner_scope_pending_and_unknown_attempts(self):
        good = {"run_id": self.ids["retry"], "attempt": 2}
        invalid = [{"run_id": good["run_id"]}, {"attempt": 2}]
        invalid += [{**good, "attempt": value} for value in (0, 31, True, 1.0, "1", None)]
        invalid += [{**good, key: value} for key, value in (("owner", OTHER), ("token", "not-a-grant"),
                   ("path", "/etc/passwd"), ("url", "https://example.invalid"), ("fixture", "portfolio_v1"))]
        invalid += [{**good, "run_id": "A" * 32}, {**good, "run_id": "../foreign"}]
        missing = [{"run_id": self.foreign["run_id"], "attempt": 1},
                   {"run_id": self.pending["run_id"], "attempt": 1},
                   {"run_id": self.ids["retry"], "attempt": 3}, {"run_id": "0" * 32, "attempt": 1}]
        async with self.client() as session:
            for body in invalid:
                self.assertEqual(self.direct(body)[0], 400)
                error = await session.call_tool("get_portfolio_order_evidence", body)
                self.assertTrue(error.isError)
                self.assertIsNone(error.structuredContent)
            for body in missing:
                self.assertEqual(self.direct(body)[0], 404)
                error = await session.call_tool("get_portfolio_order_evidence", body)
                self.assertTrue(error.isError)
                self.assertNotIn("PRIVATE_FOREIGN_ORDER_DRAFT", error.model_dump_json())
            self.assertEqual(self.direct(good, owner=OTHER, token=self.h.token)[0], 404)
            self.assertEqual(self.direct(good, owner=OWNER, token=self.h.token)[0], 200)
            self.assertEqual(self.direct(good, owner=OWNER)[0], 403)
            self.assertEqual(self.direct(good, token="bad-synthetic-capability")[0], 401)
            self.assertEqual(self.direct(method="GET")[0], 405)
            self.assertEqual(self.direct(good, method="PUT")[0], 405)
            duplicate = ('{"run_id":"' + good["run_id"] + '","attempt":1,"attempt":2}').encode()
            self.assertEqual(self.direct(raw=duplicate)[0], 400)
            self.assert_receipt(self.unwrap(await session.call_tool("get_portfolio_order_evidence", good)), self.runs["retry"], 2)
        self.observations["request_boundary"] = {"invalid_inputs": len(invalid), "not_found_cases": len(missing),
            "duplicate_json_key_rejected": True, "owner_and_gateway_scope_checked": True}

    async def test_workerless_restart_preserves_raw_http_and_database_bytes(self):
        bodies = [{"run_id": run_id, "attempt": attempt} for name, run_id in self.ids.items()
                  for attempt in ((1, 2) if name == "retry" else (1,))]
        old_http = {json.dumps(body, sort_keys=True): self.direct(body)[2] for body in bodies}
        old_runs = {run_id: self.h.get(run_id, owner=OWNER) for run_id in self.ids.values()}
        before = self.state_hashes()
        old_workspace_rows = workspace_rows(self.h.workspace)
        self.h.stop()
        startup_after = time.time()
        self.h.start(agent_owner=OWNER, without_python=True)
        after_start = self.assert_startup_only(before, old_workspace_rows, startup_after)
        self.before = after_start
        async with self.client() as session:
            for body in bodies:
                status, value, raw = self.direct(body)
                self.assertEqual(status, 200)
                self.assertEqual(raw, old_http[json.dumps(body, sort_keys=True)])
                self.assertEqual(self.unwrap(await session.call_tool("get_portfolio_order_evidence", body)), value)
        self.assertEqual({run_id: self.h.get(run_id, owner=OWNER) for run_id in self.ids.values()}, old_runs)
        self.assertTrue(self.state_hashes() == after_start, "Read operations changed state after restart")
        self.observations["read_only_upgrade_and_restart"] = {
            "before_restart": public_state_hashes(before), "after_restart": public_state_hashes(after_start),
            "after_reads": public_state_hashes(self.state_hashes()),
            "workspace_startup_recovery_events_added": 1,
            "http_sha256": {key: sha(raw) for key, raw in old_http.items()},
            "byte_identical_http": True, "unchanged_archived_runs": True, "numeric_worker_available": False}


if __name__ == "__main__":
    unittest.main(verbosity=2)
