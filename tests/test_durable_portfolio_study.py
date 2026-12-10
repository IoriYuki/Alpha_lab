"""Real MCP SDK/gateway acceptance for the two fixed portfolio-study arms.

Run: python3 -I -B tests/test_durable_portfolio_study.py
All services, approvals and budgets belong to fresh disposable synthetic state.
The existing HTTP service fixture and official SDK transport are reused.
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
OWNER = "durable-portfolio-study-owner"
OTHER = "durable-portfolio-study-other"
QUESTION = "SYNTHETIC ONLY: compare a frozen portfolio baseline and its fixed overlay after common costs."
ARMS = {
    "baseline": "portfolio_study_baseline_v1",
    "candidate": "portfolio_study_candidate_v1",
}


def load_helper(name, path):
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


history = load_helper("_portfolio_study_history_fixture", ROOT / "tests/research_history_http.py")
transport = load_helper("_portfolio_study_sdk_fixture", ROOT / "tests/test_research_run_tools.py")
offline = load_helper("_portfolio_study_offline", ROOT / "integrations/portfolio_study/compare.py")


class DurablePortfolioStudyTests(unittest.IsolatedAsyncioTestCase):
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
            "ALPHALAB_RESEARCH_HISTORY_TOOLS": "1",
        }
        with TemporaryFile() as diagnostics:
            async with transport.connected(environment, diagnostics, self.binary) as session:
                tools = {tool.name for tool in (await session.list_tools()).tools}
                self.assertTrue({"submit_research", "get_run_status", "get_backtest_results", "compare_factors"} <= tools)
                yield session

    @staticmethod
    def body(study_key, arm):
        return {"idempotency_key": f"{study_key}.{arm}", "question": QUESTION,
                "fixture": ARMS[arm], "budget_units": 1}

    @staticmethod
    def reference(run, attempt=1):
        return {"run_id": run["run_id"], "attempt": attempt}

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        value = response.structuredContent
        self.assertIsInstance(value, dict)
        self.assertEqual([json.loads(item.text) for item in response.content if item.type == "text"], [value])
        for token in (self.h.token, self.h.agent_token):
            self.assertNotIn(token, response.model_dump_json())
        return value

    async def rejected(self, session, name, arguments):
        response = await session.call_tool(name, arguments)
        self.assertTrue(response.isError)
        self.assertIsNone(response.structuredContent)
        for private in (self.h.token, self.h.agent_token, "PRIVATE_FOREIGN_PORTFOLIO_STUDY"):
            self.assertNotIn(private, response.model_dump_json())
        return response

    def get(self, run, *, owner=OWNER):
        return self.h.get(run["run_id"], owner=owner)

    def approve(self, run, *, owner=OWNER, retry=None):
        body = {"definition_sha256": run["definition_sha256"]}
        if retry is not None:
            body["expected_attempt"] = retry
        return self.h.call("POST", history.helper.BASE + "/" + run["run_id"] + "/approve", body, owner=owner)

    async def finish(self, run, expected="succeeded", *, owner=OWNER):
        status, _ = self.approve(run, owner=owner)
        self.assertEqual(status, 200)
        return await asyncio.to_thread(self.h.terminal, run["run_id"], expected, owner=owner, spent=1, attempts=1)

    async def compare(self, session, baseline, candidate):
        return self.unwrap(await session.call_tool("compare_factors", {
            "left": self.reference(baseline), "right": self.reference(candidate),
        }))

    def assert_definition(self, projected, full, arm):
        plan, query, rosters, scores, quotes = offline.prepare(offline.FIXTURES, offline.PLAN_SHA256)
        score_field = dict(offline.ARMS)[arm]
        expected_query = {**query, "score_field": score_field}
        expected = {
            "query": offline.encode(expected_query), "scores": scores, "quotes": quotes,
            "plan": (offline.FIXTURES / "plan.synthetic.json").read_bytes(),
            "observations": (offline.FIXTURES / "observations.synthetic.json").read_bytes(),
            **{f"roster{index}": raw for index, raw in enumerate(rosters, start=1)},
        }
        self.assertEqual(projected["fixture"], ARMS[arm])
        self.assertEqual(projected["budget_units"], 1)
        self.assertEqual(projected["plan"], plan)
        self.assertEqual(projected["input_bindings"], expected_query)
        instance = full["execution_admission"]["study_instance_sha256"]
        self.assertRegex(instance, r"^[a-f0-9]{64}$")
        self.assertEqual(projected["execution_admission"]["study_instance_sha256"], instance)
        original = {item["slot"]: item for item in full["inputs"]["documents"]}
        visible = {item["slot"]: item for item in projected["inputs"]["documents"]}
        self.assertEqual(len(full["inputs"]["documents"]), 8)
        self.assertEqual(len(projected["inputs"]["documents"]), 8)
        self.assertEqual(set(original), set(expected))
        self.assertEqual(set(visible), set(expected))
        self.assertEqual(projected["inputs"]["sha256"], full["inputs"]["sha256"])
        for slot, raw in expected.items():
            with self.subTest(arm=arm, slot=slot):
                self.assertEqual(original[slot]["content"].encode(), raw)
                self.assertEqual(original[slot]["sha256"], offline.sha256(raw))
                self.assertEqual(original[slot]["bytes"], len(raw))
                self.assertEqual(visible[slot], {key: value for key, value in original[slot].items() if key != "content"})

    def assert_pair(self, pair, baseline, candidate, reference):
        self.assertEqual(pair["scope"], "synthetic_paired_portfolio_comparison")
        self.assertEqual(pair["status"], "comparable")
        self.assertEqual(pair["study_instance_sha256"], baseline["definition"]["execution_admission"]["study_instance_sha256"])
        self.assertEqual(pair["plan_sha256"], reference["plan_sha256"])
        self.assertEqual(pair["observations_sha256"], reference["study"]["input_digests"]["observations_sha256"])
        self.assertEqual(pair["split_evidence"], reference["split_evidence"])
        self.assertTrue(pair["checks"])
        self.assertTrue(all(check["status"] == "matched" for check in pair["checks"]))
        comparison = pair["comparison"]
        self.assertEqual(comparison["contribution"], reference["comparison"]["contribution"])
        for field in ("drawdown_observations", "engine_evidence", "runtime_dependency_hashes_verified", "uncertainty"):
            self.assertEqual(comparison[field], reference["comparison"][field])
        for arm, run in (("baseline", baseline), ("candidate", candidate)):
            selected = comparison["arms"][arm]
            self.assertEqual(selected["metrics"], reference["comparison"]["arms"][arm]["metrics"])
            self.assertEqual(selected["attempt"], {
                **self.reference(run), "fixture": ARMS[arm], "attempt_status": "succeeded",
                "definition_sha256": run["definition_sha256"], "manifest_sha256": run["manifest_sha256"],
                "result_sha256": run["manifest"]["result_sha256"],
            })
            self.assertEqual(pair["usage"][arm], {
                "run_id": run["run_id"], "selected_attempt": 1, "attempt_count": 1,
                "spent_units": 1, "reserved_units": 0, "active_attempt": None,
            })
        self.assertEqual(pair["usage"]["scope"], "selected_study_instance_all_attempts")
        self.assertEqual(pair["usage"]["replay_invocations"], 2)
        self.assertEqual(pair["usage"]["max_replay_invocations"], 2)
        self.assertEqual(pair["usage"]["retries"], 0)
        self.assertEqual(pair["usage"]["max_retries"], 0)
        self.assertEqual(pair["net_improved"], reference["net_improved"])
        self.assertEqual(pair["after_cost_reversal"], reference["after_cost_reversal"])
        self.assertIs(pair["synthetic_only"], True)
        self.assertIs(pair["research_validated"], False)
        self.assertIs(pair["deployment_permitted"], False)

    def assert_no_contribution(self, pair):
        self.assertEqual(pair["scope"], "synthetic_paired_portfolio_comparison")
        self.assertEqual(pair["status"], "not_comparable")
        for field in ("comparison", "net_improved", "after_cost_reversal"):
            self.assertIsNone(pair[field])
        self.assertTrue(any(item["status"] != "matched" for item in pair["checks"]))
        self.assertIs(pair["research_validated"], False)
        self.assertIs(pair["deployment_permitted"], False)

    async def test_real_pair_matches_offline_and_workerless_restart_does_not_charge(self):
        process = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-I", "-B", str(ROOT / "integrations/portfolio_study/compare.py"), "--binary", str(self.binary)],
            cwd=self.h.root, capture_output=True, timeout=65,
            env={"PATH": os.environ.get("PATH", os.defpath)},
        )
        self.assertEqual(process.returncode, 0, process.stderr.decode(errors="replace"))
        expected = json.loads(process.stdout)
        self.assertEqual(expected["status"], "computed")
        self.assertEqual(expected["usage"]["replay_attempts"], 2)
        self.start()
        bodies = {arm: self.body("same-study", arm) for arm in ARMS}
        async with self.client() as session:
            baseline = self.unwrap(await session.call_tool("submit_research", bodies["baseline"]))
            wrong_question = {**bodies["candidate"], "question": QUESTION + " Different question."}
            await self.rejected(session, "submit_research", wrong_question)
            code, error = self.h.call("POST", history.helper.BASE, wrong_question, owner=OWNER)
            self.assertEqual((code, error.get("error")), (409, "idempotency_conflict"))
            candidate = self.unwrap(await session.call_tool("submit_research", bodies["candidate"]))
            for arm, submitted in (("baseline", baseline), ("candidate", candidate)):
                self.assertEqual(submitted["status"], "awaiting_approval")
                self.assertEqual(submitted["attempt_number"], 0)
                self.assertEqual(submitted["budget"], {"limit_units": 1, "reserved_units": 0, "spent_units": 0})
                full = self.get(submitted)
                self.assert_definition(submitted["definition"], full["definition"], arm)
                self.assertEqual(self.unwrap(await session.call_tool("submit_research", bodies[arm]))["run_id"], submitted["run_id"])
                code, error = self.h.call(
                    "POST", history.helper.BASE + "/" + submitted["run_id"] + "/approve",
                    {"definition_sha256": submitted["definition_sha256"]}, owner=None, token=self.h.agent_token,
                )
                self.assertEqual((code, error.get("error")), (403, "approval_not_granted"))
            self.assertEqual(baseline["definition"]["execution_admission"]["study_instance_sha256"],
                             candidate["definition"]["execution_admission"]["study_instance_sha256"])
            await self.rejected(session, "compare_factors", {"left": self.reference(baseline), "right": self.reference(candidate)})
            baseline = await self.finish(baseline)
            candidate = await self.finish(candidate)
            baseline = self.get(baseline)
            for arm, run in (("baseline", baseline), ("candidate", candidate)):
                self.assertEqual(run["budget"]["spent_units"], 1)
                self.assertEqual(run["owner_budget"]["spent_units"], 2)
                self.assertEqual(run["result"], expected["comparison"]["arms"][arm]["replay"])
            pair = await self.compare(session, baseline, candidate)
            self.assert_pair(pair, baseline, candidate, expected)
            reversed_pair = await self.compare(session, candidate, baseline)
            self.assert_pair(reversed_pair, baseline, candidate, expected)
            self.assertEqual(reversed_pair["comparison"], pair["comparison"])
            self.assert_no_contribution(await self.compare(session, baseline, baseline))

            other_body = self.body("different-study", "candidate")
            different = self.unwrap(await session.call_tool("submit_research", other_body))
            different = await self.finish(different)
            self.assertNotEqual(different["definition"]["execution_admission"]["study_instance_sha256"], pair["study_instance_sha256"])
            self.assert_no_contribution(await self.compare(session, baseline, different))
            stable = self.fixture.ledger()
            for arm, run in (("baseline", baseline), ("candidate", candidate)):
                repeated = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                self.assertEqual(repeated["budget"]["spent_units"], 1)
                self.assertEqual(repeated["attempt_number"], 1)
                code, approved_again = self.approve(run)
                self.assertEqual(code, 200)
                self.assertEqual(approved_again["budget"]["spent_units"], 1)
            self.assertEqual(await self.compare(session, baseline, candidate), pair)
            self.assertEqual(self.fixture.ledger(), stable)
            full_runs = [self.get(run) for run in (baseline, candidate, different)]

        self.h.stop()
        self.start(without_python=True)
        self.assertFalse(Path(self.h.environment()["PATH"]).exists())
        self.assertEqual([self.get(run) for run in full_runs], full_runs)
        stable = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            reread = await self.compare(session, baseline, candidate)
            self.assertEqual(reread, pair)
            self.assert_pair(reread, baseline, candidate, expected)
            for arm, run in (("baseline", baseline), ("candidate", candidate)):
                selected = self.unwrap(await session.call_tool("get_backtest_results", self.reference(run)))
                self.assertEqual(selected["attempt_status"], "succeeded")
                self.assertEqual(selected["result_sha256"], run["manifest"]["result_sha256"])
                self.assertEqual(selected["attempt_costs"], {"work_units": 1, "paid_api_cost_usd": 0})
                self.assertIs(selected["recomputed"], False)
                self.assert_definition(selected["definition"], run["definition"], arm)
                repeated = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                self.assertEqual(repeated["budget"]["spent_units"], 1)
                self.assertEqual(repeated["attempt_number"], 1)
                self.assertEqual(self.approve(run)[0], 200)
            self.assert_no_contribution(await self.compare(session, baseline, different))
        self.assertEqual(self.fixture.ledger(), stable)
        self.assertEqual([self.get(run) for run in full_runs], full_runs)

    async def test_failure_no_retry_owner_isolation_and_second_arm_without_budget(self):
        self.start(without_python=True)
        bodies = {arm: self.body("failed-study", arm) for arm in ARMS}
        async with self.client(without_python=True) as session:
            before = self.fixture.ledger()
            for invalid in ({**bodies["baseline"], "budget_units": 2},
                            {**bodies["baseline"], "idempotency_key": "missing-arm-suffix"},
                            {**bodies["baseline"], "parameters": {"overlay_weight": 9}}):
                await self.rejected(session, "submit_research", invalid)
                code, error = self.h.call("POST", history.helper.BASE, invalid, owner=OWNER)
                self.assertEqual((code, error.get("error")), (400, "invalid_input"))
            self.assertEqual(self.fixture.ledger(), before)
            runs = {}
            for arm in ARMS:
                submitted = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                runs[arm] = await self.finish(submitted, "failed")
            baseline, candidate = (self.get(runs[arm]) for arm in ARMS)
            failed_pair = await self.compare(session, baseline, candidate)
            self.assert_no_contribution(failed_pair)
            self.assertEqual(failed_pair["usage"]["replay_invocations"], 2)
            self.assertEqual(failed_pair["usage"]["retries"], 0)
            immutable = self.fixture.ledger()
            for arm, run in (("baseline", baseline), ("candidate", candidate)):
                selected = self.unwrap(await session.call_tool("get_backtest_results", self.reference(run)))
                self.assertEqual(selected["attempt_status"], "failed")
                self.assertEqual(selected["error"], "worker_failed")
                self.assertIsNone(selected["result"])
                self.assertIsNone(selected["result_sha256"])
                self.assertEqual(selected["attempt_costs"]["work_units"], 1)
                self.assert_definition(selected["definition"], run["definition"], arm)
                code, error = self.approve(run, retry=1)
                self.assertEqual((code, error.get("error")), (409, "state_conflict"))
                self.assertEqual(self.approve(run)[0], 200)
                repeated = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                self.assertEqual(repeated["status"], "failed")
                self.assertEqual(repeated["attempt_number"], 1)
            self.assertEqual(self.fixture.ledger(), immutable)

            foreign = self.h.submit({**self.body("foreign-study", "candidate"),
                                     "question": "PRIVATE_FOREIGN_PORTFOLIO_STUDY"}, owner=OTHER)
            foreign = await self.finish(foreign, "failed", owner=OTHER)
            for tool, arguments in (
                ("get_run_status", {"run_id": foreign["run_id"]}),
                ("get_backtest_results", self.reference(foreign)),
                ("compare_factors", {"left": self.reference(baseline), "right": self.reference(foreign)}),
                ("compare_factors", {"left": self.reference(baseline), "right": {**self.reference(candidate), "owner": OTHER}}),
            ):
                await self.rejected(session, tool, arguments)
            code, error = self.h.call("POST", history.helper.BASE + "/compare",
                                      {"left": self.reference(baseline), "right": self.reference(foreign)}, owner=OWNER)
            self.assertEqual((code, error.get("error")), (404, "not_found"))

        self.h.stop()
        self.start(without_python=True)
        self.assertEqual(self.get(baseline), baseline)
        self.assertEqual(self.get(candidate), candidate)
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.compare(session, baseline, candidate), failed_pair)
            # Seven fixed late-score diagnostics consume the remaining owner
            # allowance up to nine; no ledger rows or budgets are edited.
            for index in range(7):
                filler = self.h.submit({"idempotency_key": f"quota-filler-{index}",
                                        "question": "SYNTHETIC ONLY: bounded owner-budget check.",
                                        "fixture": "pit_ic_late_v1", "budget_units": 1}, owner=OWNER)
                await self.finish(filler, "blocked")
            self.assertEqual(self.get(baseline)["owner_budget"]["spent_units"], 9)
            quota = {arm: self.unwrap(await session.call_tool("submit_research", self.body("quota-study", arm))) for arm in ARMS}
            self.assertTrue(all(run["status"] == "awaiting_approval" and run["attempt_number"] == 0 for run in quota.values()))
            self.assertTrue(all(run["owner_budget"]["reserved_units"] == 0 for run in quota.values()))
            quota_baseline = await self.finish(quota["baseline"], "failed")
            self.assertEqual(quota_baseline["owner_budget"]["spent_units"], 10)
            before_denial = self.fixture.ledger()
            code, error = self.approve(quota["candidate"])
            self.assertEqual((code, error.get("error")), (429, "owner_budget_exhausted"))
            pending = self.get(quota["candidate"])
            self.assertEqual(pending["status"], "awaiting_approval")
            self.assertEqual(pending["attempt_number"], 0)
            self.assertEqual(pending["attempts"], [])
            self.assertEqual(pending["budget"], {"limit_units": 1, "reserved_units": 0, "spent_units": 0})
            missing = {"left": self.reference(quota_baseline), "right": self.reference(pending)}
            await self.rejected(session, "compare_factors", missing)
            code, error = self.h.call("POST", history.helper.BASE + "/compare", missing, owner=OWNER)
            self.assertEqual((code, error.get("error")), (404, "not_found"))
            self.assertEqual(await self.compare(session, baseline, candidate), failed_pair)
            self.assertEqual(self.fixture.ledger(), before_denial)
            self.assertEqual(self.get(baseline)["attempts"], baseline["attempts"])
            self.assertEqual(self.get(candidate)["attempts"], candidate["attempts"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
