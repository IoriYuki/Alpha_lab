"""Closed MCP boundary for a selected archived order attempt."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryFile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tests" / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


transport = load("attempt_orders_transport", "test_research_run_tools.py")
runs = load("attempt_orders_runs", "research_runs_http.py")
READ = "ALPHALAB_RESEARCH_READ_TOOLS"
ORDER = "ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"
TOOL = "get_portfolio_order_evidence"
POST = "/v1/workspace/research/runs/attempt-orders"
TOKEN = "b" * 64
OWNER = "synthetic-mcp-attempt-orders"
BASE = {"research_pit_ic", "research_portfolio_replay"}
LOCAL_READ = {"check_data_admission", "list_datasets"}
RUNS = {"get_run_status", "submit_research"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def completed_receipt(run):
    attempt = run["attempts"][0]
    manifest = attempt["manifest"]
    replay = attempt["result"]
    result = replay["result"]
    orders = []
    for number, row in enumerate(result["executions"], 1):
        order = {name: row[name] for name in (
            "period", "instrument", "side", "quantity", "price_minor", "fee_minor", "cash_after_minor",
        )}
        orders.append({**order, "ordinal": number, "tick_utc_s": row["execution_utc_s"], "execution_sha256": digest(row)})
    ledger = {name: result[name] for name in ("engine", "engine_commit", "worker_sha256", "input_sha256")}
    return {
        "schema_version": 1, "scope": "synthetic_archived_portfolio_orders", "run_id": run["run_id"],
        "attempt": 1, "fixture": "portfolio_v1", "attempt_status": "succeeded",
        "definition_sha256": run["definition_sha256"], "approval_sha256": manifest["approval_sha256"],
        "manifest_sha256": attempt["manifest_sha256"], "result_sha256": manifest["result_sha256"],
        "inputs_sha256": run["definition"]["inputs"]["sha256"], "query_sha256": replay["query_sha256"],
        "coverage": "archived_fills", "orders": orders, "ledger": {**ledger, "fill_count": len(orders)},
        "block": None, "error": None, "archived_fill_count": len(orders), "predeclared_intent_count": None,
        "unreached_count": None, "fully_known_fill_rate": None, "recomputed": False,
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
    }


def terminal_archive(original, receipt, raw_result=None):
    archive = copy.deepcopy(original)
    attempt = archive["attempts"][0]
    manifest = attempt["manifest"]
    result_sha = digest(raw_result) if raw_result is not None else None
    status, error = receipt["attempt_status"], receipt["error"]
    manifest.update(status=status, error=error, result_sha256=result_sha)
    manifest_sha = digest(manifest)
    attempt.update(status=status, result=raw_result, manifest_sha256=manifest_sha)
    archive.update(status=status, error=error, result=raw_result, manifest=manifest,
                   manifest_sha256=manifest_sha)
    return {**receipt, "result_sha256": result_sha, "manifest_sha256": manifest_sha}, archive


class AttemptOrderMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_inventory_requires_both_flags_and_an_owner_grant(self):
        with transport.endpoint(lambda *_: (500, {})) as (origin, calls):
            for read, order, owner in ((False, False, False), (True, False, True),
                                       (False, True, True), (True, True, False), (True, True, True)):
                env = {}
                if read:
                    env[READ] = "1"
                if order:
                    env[ORDER] = "1"
                if owner:
                    env.update(SYNTHETIC_RUN_URL=origin, SYNTHETIC_RUN_TOKEN=TOKEN)
                names = BASE | (LOCAL_READ if read else set()) | (RUNS if owner else set())
                if read and owner:
                    names.add("get_backtest_results")
                if read and order:
                    names.add("inspect_portfolio_orders")
                if read and order and owner:
                    names.add(TOOL)
                with self.subTest(read=read, order=order, owner=owner), TemporaryFile() as log:
                    async with transport.connected(env, log) as session:
                        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                        self.assertEqual(set(tools), names)
                        if TOOL not in tools:
                            continue
                        self.assertTrue(tools[TOOL].annotations.readOnlyHint)
                        self.assertFalse(tools[TOOL].inputSchema["additionalProperties"])
                        for invalid in ({"run_id": "b" * 32, "attempt": True}, {"run_id": "x", "attempt": 1},
                                        {"run_id": "b" * 32, "attempt": 31}, {"run_id": "b" * 32, "attempt": 0},
                                        {"run_id": "b" * 32, "attempt": 1, "owner": TOKEN}):
                            self.assertTrue((await session.call_tool(TOOL, invalid)).isError)
            self.assertEqual(calls, [])

    async def test_selected_attempt_rejects_wrong_scope_order_contents_and_fill_proofs(self):
        runs.ResearchRunsHttpTests.setUpClass()
        h = runs.ResearchRunsHttpTests()
        h.setUp()
        try:
            h.start(agent_owner=OWNER)
            run = h.submit(h.definition("portfolio_v1", "order-wire"), owner=OWNER)
            h.approve(run, owner=OWNER)
            archived = h.terminal(run["run_id"], "succeeded", owner=OWNER)
            reference = completed_receipt(archived)
        finally:
            h.tearDown()
        failed = {**reference, "attempt_status": "failed", "coverage": "no_archived_result",
                  "result_sha256": None, "orders": [], "ledger": None, "archived_fill_count": None,
                  "error": "lease_expired"}
        failed, failed_archive = terminal_archive(archived, failed)
        corrupted = [
            {**reference, "run_id": "a" * 32}, {**reference, "attempt": 2},
            {**reference, "query_sha256": "0" * 64}, {**reference, "inputs_sha256": "0" * 64},
            {**reference, "archived_fill_count": len(reference["orders"]) - 1},
            {**reference, "predeclared_intent_count": len(reference["orders"])},
            {**reference, "recomputed": True}, {**reference, "owner_principal": "foreign-owner"},
            {**reference, "coverage": "no_archived_result"},
            {**failed, "error": "service_restarted"}, {**failed, "result_sha256": "0" * 64},
        ]
        for field, value in (("tick_utc_s", 1), ("execution_sha256", "0" * 64), ("cash_after_minor", 0)):
            forged = copy.deepcopy(reference)
            forged["orders"][0][field] = value
            corrupted.append(forged)
        for field in ("input_sha256", "worker_sha256"):
            forged = copy.deepcopy(reference)
            forged["ledger"][field] = "0" * 64
            corrupted.append(forged)
        blocked = {**reference, "attempt_status": "blocked", "coverage": "archived_block",
                   "orders": [], "ledger": None, "archived_fill_count": None,
                   "block": {"stage": "buy", "reason": "incomplete_panel", "period": 1,
                             "tick_utc_s": 310, "instrument": "SYNTHETIC_A", "block_sha256": "c" * 64}}
        raw_block = {k: v for k, v in blocked["block"].items() if k != "block_sha256"}
        raw_block["cells"] = [{"key": {"instrument": "SYNTHETIC_A", "field": "ask_minor",
                                     "period_end_utc_s": 310}, "reason": "no_visible_revision"}]
        blocked["block"]["block_sha256"] = digest(raw_block)
        raw_result = {**archived["result"], "status": "blocked", "result": None, "block": raw_block}
        blocked, blocked_archive = terminal_archive(archived, blocked, raw_result)
        valid = [(reference, archived), (failed, failed_archive), (blocked, blocked_archive)]
        invalid = [(forged, archived) for forged in corrupted]
        invalid.extend([
            ({**blocked, "block": {**blocked["block"], "reason": "unexpected_secret"}}, blocked_archive),
            ({**blocked, "block": {**blocked["block"], "block_sha256": "0" * 64}}, blocked_archive),
            ({**failed, "attempt_status": "interrupted"}, failed_archive),
            ({**reference, "orders": [], "ledger": {**reference["ledger"], "fill_count": 0},
              "archived_fill_count": 0}, archived),
            ({**reference, "approval_sha256": "0" * 64}, archived),
            ({**reference, "manifest_sha256": "0" * 64}, archived),
            ({**reference, "result_sha256": "0" * 64}, archived),
        ])
        responses = []
        for receipt, source in [*valid, *invalid]:
            responses.extend([(200, receipt), (200, source)])
        responses.append((404, {"error": TOKEN}))
        replies = iter(responses)
        with transport.endpoint(lambda *_: next(replies)) as (origin, calls), TemporaryFile() as diagnostics:
            env = {READ: "1", ORDER: "1", "SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN}
            async with transport.connected(env, diagnostics, runs.ResearchRunsHttpTests.binary) as session:
                payload = {"run_id": reference["run_id"], "attempt": 1}
                for expected, _ in valid:
                    accepted = await session.call_tool(TOOL, payload)
                    self.assertFalse(accepted.isError, accepted.content)
                    self.assertEqual(accepted.structuredContent, expected)
                for _ in range(len(invalid) + 1):
                    rejected = await session.call_tool(TOOL, payload)
                    self.assertTrue(rejected.isError)
                    self.assertIsNone(rejected.structuredContent)
                    self.assertNotIn(TOKEN, rejected.model_dump_json())
            for index, (method, path, headers, body) in enumerate(calls):
                if index % 2 == 0:
                    self.assertEqual((method, path, body), ("POST", POST, payload))
                else:
                    self.assertEqual((method, path, body), ("GET", runs.BASE + "/" + payload["run_id"], None))
                self.assertEqual(headers["authorization"], "Bearer " + TOKEN)
                self.assertNotIn("x-alpha-user-id", headers)
                self.assertNotIn("origin", headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
