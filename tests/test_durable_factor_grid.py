"""Official SDK/Rust acceptance for the fixed three-row synthetic factor grid.

Run: python3 -I -B tests/test_durable_factor_grid.py
Reuse the existing disposable service fixture. The offline reference binds the
repository release binary, so ALPHALAB_TEST_BINARY must have the same bytes.
"""

import asyncio
from contextlib import asynccontextmanager
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
import unittest


ROOT = Path(__file__).resolve().parents[1]
OWNER = "durable-factor-grid-owner"
OTHER = "durable-factor-grid-other"
QUESTION = "SYNTHETIC ONLY: describe the fixed weighted-difference grid on one common cross-section."
GRID = (
    ("w11", "factor_grid_11_v1", {"left_weight": 1, "right_weight": 1}),
    ("w22", "factor_grid_22_v1", {"left_weight": 2, "right_weight": 2}),
    ("w12", "factor_grid_12_v1", {"left_weight": 1, "right_weight": 2}),
)


def load_helper(name, path):
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


history = load_helper("_factor_grid_history_fixture", ROOT / "tests/research_history_http.py")
transport = load_helper("_factor_grid_sdk_fixture", ROOT / "tests/test_research_run_tools.py")
sensitivity = load_helper("_factor_grid_offline", ROOT / "integrations/factor_recipe/sensitivity.py")


class DurableFactorGridTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()
        cls.binary = history.helper.ResearchRunsHttpTests.binary
        expected = ROOT / "target/release/alpha-lab"
        if hashlib.sha256(cls.binary.read_bytes()).digest() != hashlib.sha256(expected.read_bytes()).digest():
            raise RuntimeError("Select a binary with the same bytes as the release used by sensitivity.py.")

    def setUp(self):
        self.fixture = history.ResearchHistoryHttpTests("test_literal_related_duplicate_questions_and_owner_isolation")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)

    def start(self, *, without_python=False):
        self.h.start(agent_owner=OWNER, without_python=without_python)

    @asynccontextmanager
    async def client(self, *, flag="1", configured=True, without_python=False):
        settings = {"PATH": str(self.h.root / "mcp-no-worker") if without_python else os.environ.get("PATH", os.defpath)}
        if flag is not None:
            settings["ALPHALAB_RESEARCH_GRID_TOOLS"] = flag
        if configured:
            settings.update(SYNTHETIC_RUN_URL=f"http://{self.h.host}:{self.h.port}", SYNTHETIC_RUN_TOKEN=self.h.agent_token)
        with TemporaryFile() as diagnostics:
            async with transport.connected(settings, diagnostics, self.binary) as session:
                yield session

    @staticmethod
    def body(key, slot, *, question=QUESTION):
        fixture = next(fixture for candidate, fixture, _ in GRID if candidate == slot)
        return {"idempotency_key": f"{key}.{slot}", "question": question, "fixture": fixture, "budget_units": 1}

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        value = response.structuredContent
        self.assertIsInstance(value, dict)
        self.assertEqual([json.loads(item.text) for item in response.content if item.type == "text"], [value])
        for secret in (self.h.token, self.h.agent_token):
            self.assertNotIn(secret, response.model_dump_json())
        return value

    async def query(self, session, key):
        return self.unwrap(await session.call_tool("get_factor_grid", {"study_key": key}))

    def get(self, run):
        return self.h.get(run["run_id"], owner=OWNER)

    def approve(self, run, *, owner=OWNER):
        return self.h.call("POST", history.helper.BASE + "/" + run["run_id"] + "/approve",
                           {"definition_sha256": run["definition_sha256"]}, owner=owner)

    async def finish(self, run, expected="succeeded"):
        self.assertEqual(self.approve(run)[0], 200)
        return await asyncio.to_thread(self.h.terminal, run["run_id"], expected, owner=OWNER, spent=1, attempts=1)

    def assert_reference_values(self, actual, expected):
        """Preserve all missingness/labels; tolerate only numerical roundoff."""
        if type(expected) is float:
            self.assertIn(type(actual), (int, float))
            self.assertTrue(math.isfinite(actual))
            self.assertAlmostEqual(actual, expected, delta=1e-12)
        elif isinstance(expected, dict):
            self.assertIsInstance(actual, dict)
            self.assertEqual(set(actual), set(expected))
            for key, value in expected.items():
                with self.subTest(field=key):
                    self.assert_reference_values(actual[key], value)
        elif isinstance(expected, list):
            self.assertIsInstance(actual, list)
            self.assertEqual(len(actual), len(expected))
            for value, reference in zip(actual, expected, strict=True):
                self.assert_reference_values(value, reference)
        else:
            self.assertIs(type(actual), type(expected))
            self.assertEqual(actual, expected)

    def assert_shape(self, view, key):
        self.assertEqual(view["scope"], "synthetic_factor_parameter_sensitivity")
        self.assertEqual(view["policy_version"], sensitivity.METHOD)
        self.assertEqual(view["study_key"], key)
        self.assertRegex(view["study_instance_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(len(view["attempts"]), 3)
        self.assertEqual(len(view["exposure_correlations"]), 3)
        self.assertEqual(view["distinct_cross_sections"], 1)
        self.assertIsNone(view["candidate_selection"])
        self.assertIsNone(view["multiplicity_adjustment"])
        self.assertIs(view["read_only"], True)
        self.assertIs(view["review_signature_created"], False)
        self.assertIs(view["synthetic_only"], True)
        self.assertIs(view["research_validated"], False)
        self.assertIs(view["deployment_permitted"], False)
        self.assertEqual(view["usage"]["retries"], 0)
        self.assertEqual(view["usage"]["model_calls"], 0)
        self.assertEqual(view["usage"]["paid_api_cost_usd"], 0)
        self.assertEqual(view["usage"]["reserved_units"], 0)
        for index, (row, (slot, fixture, parameters)) in enumerate(zip(view["attempts"], GRID, strict=True), 1):
            self.assertEqual(row["id"], f"attempt-{index}")
            self.assertEqual(row["slot"], slot)
            self.assertEqual(row["fixture"], fixture)
            self.assertEqual(row["parameters"], parameters)
            self.assertEqual(row["factor_sha256"], sensitivity.recipe.recipe(parameters)["factor_sha256"])
        self.assertEqual(sensitivity.recipe.sha(sensitivity.recipe.canonical(view["plan"])), view["plan_sha256"])

    def assert_incomplete(self, view, key, statuses):
        self.assert_shape(view, key)
        self.assertEqual(view["status"], "incomplete")
        self.assertEqual([row["status"] for row in view["attempts"]], statuses)
        unavailable = [row["id"] for row in view["attempts"] if row["status"] != "succeeded"]
        self.assertTrue(unavailable)
        for row in view["attempts"]:
            if row["status"] != "succeeded":
                self.assertTrue(row["reason"])
                for metric in row["metrics"].values():
                    self.assertIsNone(metric["value"])
                    self.assertTrue(metric["reason"])
            if row["status"] == "not_submitted":
                self.assertEqual(row["reason"], "not_submitted")
                for field in ("run_id", "definition_sha256", "attempt", "manifest_sha256", "result_sha256", "runtime", "usage"):
                    self.assertIsNone(row[field])
        for metric in view["metric_ranges"].values():
            self.assertEqual(metric["reason"], "incomplete_grid_metric")
            self.assertEqual(metric["missing_attempts"], unavailable)
            self.assertTrue(all(metric[name] is None for name in ("min", "max", "span")))
        for pair in view["exposure_correlations"]:
            if pair["left"] in unavailable or pair["right"] in unavailable:
                self.assertIsNone(pair["pearson"])
                self.assertIsNone(pair["rank"])
                self.assertEqual(pair["reason"], "attempt_unavailable")

    async def test_grid_registration_requires_exact_opt_in_and_owner_grant(self):
        self.start(without_python=True)
        for flag, configured, wanted in ((None, True, False), ("0", True, False), ("1", False, False), ("1", True, True)):
            with self.subTest(flag=flag, configured=configured):
                async with self.client(flag=flag, configured=configured, without_python=True) as session:
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual("get_factor_grid" in tools, wanted)
                    self.assertEqual("get_factor_grid_outcomes" in tools, wanted)
                    self.assertNotIn("search_research", tools, "grid access must not require the history opt-in")
                    self.assertNotIn("get_backtest_results", tools, "grid access must not require the read-tools opt-in")
                    if wanted:
                        tool = tools["get_factor_grid"]
                        self.assertTrue(tool.annotations.readOnlyHint)
                        self.assertTrue(tool.annotations.idempotentHint)
                        self.assertFalse(tool.annotations.destructiveHint)
                        self.assertFalse(tool.annotations.openWorldHint)
                        self.assertEqual(set(tool.inputSchema["required"]), {"study_key"})
                        self.assertFalse(tool.inputSchema["additionalProperties"])

    async def test_complete_grid_matches_offline_partial_progress_and_workerless_restart(self):
        output = self.h.root / "offline-grid"
        process = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-I", "-B", str(ROOT / "integrations/factor_recipe/sensitivity.py"), "--output", str(output)],
            capture_output=True, timeout=50, cwd=self.h.root,
            env={"PATH": os.environ.get("PATH", os.defpath)},
        )
        self.assertEqual(process.returncode, 0, process.stderr.decode(errors="replace"))
        expected = json.loads(process.stdout)
        expected_plan = json.loads((output / "plan.json").read_bytes())
        self.assertEqual(expected["status"], "computed")
        self.start()
        key = "complete-grid"
        runs = {}
        async with self.client() as session:
            runs["w11"] = self.unwrap(await session.call_tool("submit_research", self.body(key, "w11")))
            partial = await self.query(session, key)
            self.assert_incomplete(partial, key, ["awaiting_approval", "not_submitted", "not_submitted"])
            self.assertEqual(partial["usage"]["registered_runs"], 1)
            self.assertEqual(partial["usage"]["recipe_attempts"], 0)
            self.assertEqual(partial["usage"]["spent_units"], 0)
            for slot in ("w22", "w12"):
                runs[slot] = self.unwrap(await session.call_tool("submit_research", self.body(key, slot)))
            awaiting = await self.query(session, key)
            self.assert_incomplete(awaiting, key, ["awaiting_approval"] * 3)
            self.assertEqual(awaiting["usage"]["registered_runs"], 3)
            self.assertEqual(awaiting["usage"]["recipe_attempts"], 0)
            for index, (slot, _, parameters) in enumerate(GRID):
                run = runs[slot]
                self.assertEqual(run["budget"], {"limit_units": 1, "reserved_units": 0, "spent_units": 0})
                self.assertEqual(run["definition"]["formula"]["parameters"], parameters)
                admission = run["definition"]["execution_admission"]
                self.assertEqual(admission["study_instance_sha256"], awaiting["study_instance_sha256"])
                self.assertEqual(admission["grid_plan"], expected_plan)
                self.assertEqual(admission["grid_plan_sha256"], expected["plan_sha256"])
                runs[slot] = await self.finish(run)
                raw_reference = json.loads((output / f"attempt-{index + 1}" / "receipt.json").read_bytes())
                self.assertEqual(runs[slot]["result"], raw_reference)
                if index < 2:
                    progress = await self.query(session, key)
                    self.assert_incomplete(progress, key, ["succeeded"] * (index + 1) + ["awaiting_approval"] * (2 - index))
                    self.assertEqual(progress["usage"]["recipe_attempts"], index + 1)
                    self.assertEqual(progress["usage"]["spent_units"], index + 1)
                    if index == 1:
                        self.assert_reference_values(progress["exposure_correlations"][0], expected["exposure_correlations"][0])
            complete = await self.query(session, key)
            self.assert_shape(complete, key)
            self.assertEqual(complete["status"], "computed")
            self.assertEqual(complete["plan"], expected_plan)
            self.assertEqual(complete["plan_sha256"], expected["plan_sha256"])
            self.assertEqual(complete["shared_worker_runtime"], expected["shared_worker_runtime"])
            self.assert_reference_values(complete["metric_ranges"], expected["metric_ranges"])
            self.assert_reference_values(complete["exposure_correlations"], expected["exposure_correlations"])
            self.assertEqual(complete["usage"], {
                "registered_runs": 3, "recipe_attempts": 3, "spent_units": 3, "reserved_units": 0,
                "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0,
            })
            for index, (row, (slot, _, _)) in enumerate(zip(complete["attempts"], GRID, strict=True)):
                run = runs[slot]
                self.assertEqual(row["status"], "succeeded")
                self.assertIsNone(row["reason"])
                self.assertEqual(row["run_id"], run["run_id"])
                self.assertEqual(row["attempt"], 1)
                self.assertEqual(row["definition_sha256"], run["definition_sha256"])
                self.assertEqual(row["manifest_sha256"], run["manifest_sha256"])
                self.assertEqual(row["result_sha256"], run["manifest"]["result_sha256"])
                self.assertEqual(row["usage"], {"approved_attempts": 1, "spent_units": 1, "reserved_units": 0})
                self.assert_reference_values(row["metrics"], expected["attempts"][index]["metrics"])
            # A same-key row in another owner's namespace cannot replace a slot.
            self.h.submit(self.body(key, "w12", question="PRIVATE_FOREIGN_FACTOR_GRID"), owner=OTHER)
            self.assertEqual(await self.query(session, key), complete)
            before = self.fixture.ledger()
            for slot, _, _ in GRID:
                repeated = self.unwrap(await session.call_tool("submit_research", self.body(key, slot)))
                self.assertEqual(repeated["run_id"], runs[slot]["run_id"])
                self.assertEqual(repeated["budget"]["spent_units"], 1)
                self.assertEqual(repeated["attempt_number"], 1)
                self.assertEqual(self.approve(runs[slot])[0], 200)
            self.assertEqual(self.fixture.ledger(), before)
            frozen = [self.get(runs[slot]) for slot, _, _ in GRID]
        self.h.stop()
        self.start(without_python=True)
        self.assertFalse(Path(self.h.environment()["PATH"]).exists())
        before = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.query(session, key), complete)
            for slot, _, _ in GRID:
                repeated = self.unwrap(await session.call_tool("submit_research", self.body(key, slot)))
                self.assertEqual(repeated["budget"]["spent_units"], 1)
                self.assertEqual(repeated["attempt_number"], 1)
                self.assertEqual(self.approve(runs[slot])[0], 200)
            self.assertEqual(await self.query(session, key), complete)
        self.assertEqual(self.fixture.ledger(), before)
        self.assertEqual([self.get(run) for run in frozen], frozen)

    async def test_failed_missing_unapproved_and_budget_limited_rows_stay_incomplete(self):
        self.start(without_python=True)
        key = "partial-grid"
        async with self.client(without_python=True) as session:
            first = self.unwrap(await session.call_tool("submit_research", self.body(key, "w11")))
            second = self.unwrap(await session.call_tool("submit_research", self.body(key, "w22")))
            failed = await self.finish(first, "failed")
            self.assertEqual(failed["error"], "worker_failed")
            self.assertIsNone(failed["result"])
            foreign = self.h.submit(self.body(key, "w12", question="PRIVATE_FOREIGN_FACTOR_GRID"), owner=OTHER)
            self.h.submit(self.body("foreign-only-grid", "w11", question="PRIVATE_FOREIGN_FACTOR_GRID"), owner=OTHER)
            partial = await self.query(session, key)
            self.assert_incomplete(partial, key, ["failed", "awaiting_approval", "not_submitted"])
            self.assertEqual(partial["usage"], {
                "registered_runs": 2, "recipe_attempts": 1, "spent_units": 1, "reserved_units": 0,
                "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0,
            })
            self.assertEqual(partial["attempts"][0]["manifest_sha256"], failed["manifest_sha256"])
            self.assertIsNone(partial["attempts"][0]["result_sha256"])
            self.assertNotIn(foreign["run_id"], json.dumps(partial))
            self.assertNotIn("PRIVATE_FOREIGN_FACTOR_GRID", json.dumps(partial))
            rejected = await session.call_tool("get_factor_grid", {"study_key": "foreign-only-grid"})
            self.assertTrue(rejected.isError)
            self.assertIsNone(rejected.structuredContent)
            self.assertNotIn("PRIVATE_FOREIGN_FACTOR_GRID", rejected.model_dump_json())
            code, error = self.h.call("POST", history.helper.BASE + "/factor-grid", {"study_key": "foreign-only-grid"}, owner=OWNER)
            self.assertEqual((code, error.get("error")), (404, "not_found"))
            # Consume real synthetic owner units using the existing late-data
            # diagnostic. No database rows or budget counters are edited.
            for index in range(9):
                filler = self.h.submit({"idempotency_key": f"grid-quota-{index}",
                                        "question": "SYNTHETIC ONLY: owner quota boundary.",
                                        "fixture": "pit_ic_late_v1", "budget_units": 1}, owner=OWNER)
                await self.finish(filler, "blocked")
            self.assertEqual(self.get(failed)["owner_budget"]["spent_units"], 10)
            before = self.fixture.ledger()
            code, error = self.approve(second)
            self.assertEqual((code, error.get("error")), (429, "owner_budget_exhausted"))
            pending = self.get(second)
            self.assertEqual(pending["status"], "awaiting_approval")
            self.assertEqual(pending["attempt_number"], 0)
            self.assertEqual(pending["attempts"], [])
            self.assertEqual(pending["budget"], {"limit_units": 1, "reserved_units": 0, "spent_units": 0})
            self.assertEqual(await self.query(session, key), partial)
            self.assertEqual(self.fixture.ledger(), before)
            failed_original = self.get(failed)
        self.h.stop()
        self.start(without_python=True)
        before = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.query(session, key), partial)
            repeated = self.unwrap(await session.call_tool("submit_research", self.body(key, "w11")))
            self.assertEqual(repeated["status"], "failed")
            self.assertEqual(repeated["attempt_number"], 1)
            self.assertEqual(repeated["budget"]["spent_units"], 1)
            self.assertEqual(self.approve(failed)[0], 200)
            self.assertEqual(await self.query(session, key), partial)
        self.assertEqual(self.fixture.ledger(), before)
        self.assertEqual(self.get(failed), failed_original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
