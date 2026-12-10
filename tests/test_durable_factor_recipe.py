"""SDK-to-Rust acceptance for the archived weighted-difference recipe.

Run: python3 -I -B tests/test_durable_factor_recipe.py
The existing HTTP fixture owns fresh temporary state and all service lifecycle
operations. Approval is an explicit synthetic gateway call. No retained state,
Site, native model, external data, or production service is used.
"""

import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
import unittest


ROOT = Path(__file__).resolve().parents[1]
OWNER = "durable-factor-owner"
OTHER = "durable-factor-other-owner"
FIXTURE = "weighted_difference_v1"


def load_helper(name, path):
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


history = load_helper("_durable_history_fixture", ROOT / "tests/research_history_http.py")
transport = load_helper("_durable_sdk_fixture", ROOT / "tests/test_research_run_tools.py")
recipe = load_helper("_durable_offline_recipe", ROOT / "integrations/factor_recipe/cli.py")


class DurableFactorRecipeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()
        cls.binary = history.helper.ResearchRunsHttpTests.binary

    def setUp(self):
        self.fixture = history.ResearchHistoryHttpTests("test_literal_related_duplicate_questions_and_owner_isolation")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)

    def start(self, *, without_python=False):
        self.h.start(agent_owner=OWNER, without_python=without_python)

    @asynccontextmanager
    async def client(self, *, without_python=False):
        environment = {
            "PATH": str(self.h.root / "mcp-no-worker") if without_python else os.environ.get("PATH", os.defpath),
            "SYNTHETIC_RUN_URL": f"http://{self.h.host}:{self.h.port}",
            "SYNTHETIC_RUN_TOKEN": self.h.agent_token,
            "ALPHALAB_RESEARCH_READ_TOOLS": "1",
        }
        with TemporaryFile() as diagnostics:
            async with transport.connected(environment, diagnostics, self.binary) as session:
                tools = {tool.name for tool in (await session.list_tools()).tools}
                self.assertTrue({"submit_research", "get_run_status", "get_backtest_results"} <= tools)
                yield session

    def unwrap(self, result):
        self.assertFalse(result.isError, result.content)
        self.assertIsInstance(result.structuredContent, dict)
        texts = [json.loads(item.text) for item in result.content if item.type == "text"]
        self.assertEqual(texts, [result.structuredContent])
        for secret in (self.h.token, self.h.agent_token):
            self.assertNotIn(secret, result.model_dump_json())
        return result.structuredContent

    async def rejected(self, session, tool, arguments):
        result = await session.call_tool(tool, arguments)
        self.assertTrue(result.isError, "invalid or unauthorized request was accepted")
        self.assertIsNone(result.structuredContent)
        for secret in (self.h.token, self.h.agent_token, "PRIVATE_FOREIGN_FACTOR"):
            self.assertNotIn(secret, result.model_dump_json())
        return result

    @staticmethod
    def submission(key, budget=1):
        return {
            "idempotency_key": key,
            "question": "SYNTHETIC ONLY: archive a fixed weighted raw-signal difference.",
            "fixture": FIXTURE,
            "budget_units": budget,
        }

    def get(self, run):
        return self.h.get(run["run_id"], owner=OWNER)

    async def terminal(self, run, expected, *, attempts=1, spent=1, owner=OWNER):
        return await asyncio.to_thread(
            self.h.terminal, run["run_id"], expected, owner=owner, attempts=attempts, spent=spent,
        )

    def approve(self, run, *, retry=None, owner=OWNER):
        payload = {"definition_sha256": run["definition_sha256"]}
        if retry is not None:
            payload["expected_attempt"] = retry
        status, value = self.h.call(
            "POST", history.helper.BASE + "/" + run["run_id"] + "/approve", payload, owner=owner,
        )
        self.assertEqual(status, 200, value)
        return value

    def expected_documents(self):
        base = ROOT / "examples/research/pit-ic"
        raw = recipe.read(ROOT / "examples/research/factor-recipe/raw-signals.synthetic.json")
        roster = recipe.read(base / "roster.synthetic.json")
        prices = recipe.read(base / "prices.synthetic.json")
        query = recipe.read(base / "query.synthetic.json")
        prepared = recipe.prepare(raw, roster, prices, query, {"left_weight": 1, "right_weight": 1})
        return prepared, {
            "query": prepared["query_bytes"], "roster": roster, "scores": prepared["scores_bytes"],
            "prices": prices, "raw_signals": raw, "base_query": query,
            "formula": recipe.canonical(prepared["recipe"]), "lineage": recipe.canonical(prepared["lineage"]),
        }

    def assert_definition(self, projected, original):
        prepared, originals = self.expected_documents()
        self.assertEqual(projected["fixture"], FIXTURE)
        self.assertEqual(projected["formula"], prepared["recipe"])
        self.assertEqual(projected["formula"]["parameters"], {"left_weight": 1, "right_weight": 1})
        self.assertEqual(projected["input_bindings"], prepared["query"])
        archived = {document["slot"]: document for document in original["inputs"]["documents"]}
        projected_documents = projected["inputs"]["documents"]
        projected_slots = {document["slot"]: document for document in projected_documents}
        self.assertEqual(len(projected_documents), 8)
        self.assertEqual(set(archived), set(originals))
        self.assertEqual(set(projected_slots), set(originals))
        self.assertEqual(projected["inputs"]["sha256"], original["inputs"]["sha256"])
        self.assertEqual(recipe.sha(recipe.canonical(original["inputs"]["documents"])), original["inputs"]["sha256"])
        for slot, raw in originals.items():
            with self.subTest(document=slot):
                original_document = archived[slot]
                self.assertEqual(original_document["content"].encode(), raw)
                self.assertEqual(original_document["sha256"], recipe.sha(raw))
                self.assertEqual(original_document["bytes"], len(raw))
                self.assertEqual(original_document["encoding"], "utf-8")
                self.assertEqual(projected_slots[slot], {key: value for key, value in original_document.items() if key != "content"})
                self.assertNotIn("content", projected_slots[slot])
        self.assertIs(projected["research_validated"], False)
        self.assertIs(projected["deployment_permitted"], False)

    def assert_selected(self, selected, run, attempt):
        archived = run["attempts"][attempt - 1]
        self.assertEqual(selected["scope"], "synthetic_stored_backtest_result")
        self.assertEqual(selected["run_id"], run["run_id"])
        self.assertEqual(selected["attempt"], attempt)
        self.assertEqual(selected["fixture"], FIXTURE)
        self.assertEqual(selected["attempt_status"], archived["status"])
        self.assertEqual(selected["definition_sha256"], run["definition_sha256"])
        self.assertEqual(selected["manifest"], archived["manifest"])
        self.assertEqual(selected["manifest_sha256"], archived["manifest_sha256"])
        self.assertEqual(recipe.sha(recipe.canonical(selected["manifest"])), selected["manifest_sha256"])
        self.assertEqual(selected["result_sha256"], archived["manifest"]["result_sha256"])
        self.assertEqual(selected["error"], archived["manifest"]["error"])
        self.assertEqual(selected["attempt_costs"], {"work_units": 1, "paid_api_cost_usd": 0})
        self.assertIs(selected["recomputed"], False)
        self.assertIs(selected["synthetic_only"], True)
        self.assertIs(selected["research_validated"], False)
        self.assertIs(selected["deployment_permitted"], False)
        self.assert_definition(selected["definition"], run["definition"])
        if archived["result"] is None:
            self.assertIsNone(selected["result"])
            self.assertIsNone(selected["result_sha256"])
        else:
            original = archived["result"]
            # Compare the allowed projection with the original archived fields;
            # its digest still identifies the full result, not this projection.
            self.assertEqual(selected["result"]["bindings"], original["bindings"])
            self.assertEqual(selected["result"]["member_count"], original["member_count"])
            for name, value in selected["result"]["calculation"].items():
                self.assertEqual(value, original["calculation"][name])

    async def test_sdk_execution_matches_offline_and_survives_workerless_restart(self):
        output = self.h.root / "offline-default"
        offline = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-I", "-B", str(ROOT / "integrations/factor_recipe/cli.py"), "run", "--output", str(output)],
            capture_output=True, timeout=40, env={"PATH": os.environ.get("PATH", os.defpath)}, cwd=self.h.root,
        )
        self.assertEqual(offline.returncode, 0, offline.stderr.decode(errors="replace"))
        envelope = json.loads(offline.stdout)
        self.assertEqual(envelope["manifest"]["status"], "computed")
        offline_result = json.loads((output / "receipt.json").read_bytes())
        prepared, expected_documents = self.expected_documents()
        for slot, filename in (("query", "query.json"), ("roster", "roster.json"),
                               ("scores", "scores.json"), ("prices", "prices.json"),
                               ("raw_signals", "raw-signals.json"), ("base_query", "base-query.json"),
                               ("lineage", "lineage.json")):
            self.assertEqual((output / filename).read_bytes(), expected_documents[slot])
        self.assertEqual(envelope["manifest"]["recipe"], prepared["recipe"])

        self.start()
        body = self.submission("durable-default")
        async with self.client() as session:
            submitted = self.unwrap(await session.call_tool("submit_research", body))
            self.assertEqual(submitted["status"], "awaiting_approval")
            self.assertEqual(submitted["attempt_number"], 0)
            self.assertEqual(submitted["budget"], {"limit_units": 1, "reserved_units": 0, "spent_units": 0})
            frozen = self.get(submitted)
            self.assert_definition(submitted["definition"], frozen["definition"])
            self.assertEqual(self.unwrap(await session.call_tool("submit_research", body)), submitted)
            await self.rejected(session, "get_backtest_results", {"run_id": submitted["run_id"], "attempt": 1})

            before = self.fixture.ledger()
            for extra in (
                {"parameters": {"left_weight": 2, "right_weight": 1}}, {"left_weight": 2},
                {"formula": "raw_a + raw_b"}, {"inputs": {"raw_signals": "forged"}},
                {"owner": OTHER},
            ):
                await self.rejected(session, "submit_research", {**body, **extra})
                status, _ = self.h.call("POST", history.helper.BASE, {**body, **extra}, owner=OWNER)
                self.assertEqual(status, 400)
            self.assertEqual(self.fixture.ledger(), before)
            status, _ = self.h.call("POST", history.helper.BASE + "/" + submitted["run_id"] + "/approve",
                                   {"definition_sha256": submitted["definition_sha256"]},
                                   owner=None, token=self.h.agent_token)
            self.assertEqual(status, 403, "MCP submit/read grant must not approve")
            self.assertEqual(self.get(submitted), frozen)
            self.approve(submitted)
            completed = await self.terminal(submitted, "succeeded")
            self.assertEqual(completed["definition"], frozen["definition"])
            self.assertEqual(completed["definition_sha256"], frozen["definition_sha256"])
            self.assertEqual(completed["result"], offline_result)
            self.assertEqual(completed["result"]["calculation"]["input_sha256"], offline_result["calculation"]["input_sha256"])
            self.assertEqual(completed["result"]["calculation"]["periods"], offline_result["calculation"]["periods"])
            first_read = self.unwrap(await session.call_tool("get_backtest_results", {"run_id": submitted["run_id"], "attempt": 1}))
            self.assert_selected(first_read, completed, 1)
            no_repeat = self.fixture.ledger()
            repeated = self.unwrap(await session.call_tool("submit_research", body))
            self.assertEqual(repeated["budget"]["spent_units"], 1)
            self.assertEqual(self.approve(completed), completed)
            self.assertEqual(self.unwrap(await session.call_tool("get_backtest_results", {"run_id": submitted["run_id"], "attempt": 1})), first_read)
            self.assertEqual(self.fixture.ledger(), no_repeat)

        foreign = self.h.submit({**self.submission("foreign-fixed-recipe"), "question": "PRIVATE_FOREIGN_FACTOR"}, owner=OTHER)
        original_token = self.h.agent_token
        self.h.stop()
        self.start(without_python=True)
        self.assertEqual(self.h.agent_token, original_token)
        self.assertFalse(Path(self.h.environment()["PATH"]).exists())
        # A separate owner's newly approved attempt fails in the workerless
        # service, while the earlier owner's stored result remains readable.
        self.approve(foreign, owner=OTHER)
        foreign_failed = await self.terminal(foreign, "failed", owner=OTHER)
        self.assertIsNone(foreign_failed["result"])
        self.assertEqual(self.get(completed), completed)
        before_read = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            reread = self.unwrap(await session.call_tool("get_backtest_results", {"run_id": completed["run_id"], "attempt": 1}))
            self.assertEqual(reread, first_read)
            self.assert_selected(reread, completed, 1)
            for tool, arguments in (
                ("get_run_status", {"run_id": foreign_failed["run_id"]}),
                ("get_backtest_results", {"run_id": foreign_failed["run_id"], "attempt": 1}),
                ("get_backtest_results", {"run_id": completed["run_id"], "attempt": 2}),
                ("get_backtest_results", {"run_id": completed["run_id"]}),
                ("get_backtest_results", {"run_id": completed["run_id"], "attempt": True}),
                ("get_backtest_results", {"run_id": completed["run_id"], "attempt": 1, "owner": OTHER}),
            ):
                await self.rejected(session, tool, arguments)
        self.assertEqual(self.fixture.ledger(), before_read)
        self.assertEqual(self.get(completed), completed)

    async def test_failed_attempt_is_preserved_through_explicit_retry_and_restart(self):
        self.start(without_python=True)
        body = self.submission("durable-retry", budget=2)
        async with self.client(without_python=True) as session:
            submitted = self.unwrap(await session.call_tool("submit_research", body))
            self.assertEqual(submitted["status"], "awaiting_approval")
            frozen = self.get(submitted)
            self.assert_definition(submitted["definition"], frozen["definition"])
            self.approve(submitted)
            failed = await self.terminal(submitted, "failed")
            self.assertIsNone(failed["result"])
            self.assertEqual(failed["error"], "worker_failed")
            self.assertEqual(failed["definition"], frozen["definition"])
            failed_read = self.unwrap(await session.call_tool("get_backtest_results", {"run_id": failed["run_id"], "attempt": 1}))
            self.assert_selected(failed_read, failed, 1)
            unchanged = self.fixture.ledger()
            self.assertEqual(self.unwrap(await session.call_tool("submit_research", body))["status"], "failed")
            self.assertEqual(self.approve(failed), failed, "an approval without explicit retry must not re-execute")
            self.assertEqual(self.fixture.ledger(), unchanged)

        self.h.stop()
        self.start()
        self.assertEqual(self.get(failed), failed, "worker availability must not trigger retry")
        self.approve(failed, retry=1)
        succeeded = await self.terminal(failed, "succeeded", attempts=2, spent=2)
        self.assertEqual(succeeded["definition"], frozen["definition"])
        self.assertEqual(succeeded["definition_sha256"], failed["definition_sha256"])
        self.assertEqual(succeeded["attempts"][0], failed["attempts"][0])
        self.assertEqual(succeeded["attempts"][1]["status"], "succeeded")
        self.assertEqual(self.approve(succeeded, retry=1), succeeded)
        self.h.stop()
        self.start(without_python=True)
        self.assertEqual(self.get(succeeded), succeeded)
        before_read = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            original_failure = self.unwrap(await session.call_tool("get_backtest_results", {"run_id": succeeded["run_id"], "attempt": 1}))
            successful_retry = self.unwrap(await session.call_tool("get_backtest_results", {"run_id": succeeded["run_id"], "attempt": 2}))
            self.assertEqual(original_failure, failed_read, "selecting attempt 1 must never substitute the later success")
            self.assert_selected(original_failure, succeeded, 1)
            self.assert_selected(successful_retry, succeeded, 2)
            self.assertEqual(original_failure["attempt_status"], "failed")
            self.assertIsNone(original_failure["result"])
            self.assertEqual(successful_retry["attempt_status"], "succeeded")
            self.assertEqual(self.unwrap(await session.call_tool("submit_research", body))["budget"]["spent_units"], 2)
        self.assertEqual(self.fixture.ledger(), before_read)


if __name__ == "__main__":
    unittest.main(verbosity=2)
