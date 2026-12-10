"""Real isolated service and official MCP SDK acceptance for the fixed IC arms.

Run with ALPHALAB_TEST_BINARY pointing to the release under test. Optional
ALPHALAB_COMPONENT_STUDY_REPORT writes a fresh, private acceptance JSON. No model,
market dataset, existing state, deployment, or research adoption is involved.
"""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryFile
import unittest


ROOT = Path(__file__).resolve().parents[1]
OWNER = "component-study-owner"
OTHER = "component-study-foreign-owner"
QUESTION = "SYNTHETIC ONLY: compare the two pinned IC component routes on the identical panel."
ARMS = {"baseline": ("component_baseline_v1", "ic_baseline"),
        "current": ("component_current_v1", "ic_current")}
PANEL = ROOT / "examples/research/qlib/ic.synthetic.json"
WORKER_LIMITS = {"scope": "per_arm_numeric_worker", "cpu_seconds": 5, "wall_seconds": 15, "max_workers": 1}


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


history = load("_component_history_fixture", "tests/research_history_http.py")
transport = load("_component_sdk_fixture", "tests/test_research_run_tools.py")
BASE = history.helper.BASE
REPORT = BASE + "/component-study"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class DurableComponentStudyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()
        cls.binary = history.helper.ResearchRunsHttpTests.binary
        cls.completed_cases = []
        cls.observations = []
        cls.reference = None

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("ALPHALAB_COMPONENT_STUDY_REPORT")
        if destination:
            path = Path(destination)
            if not path.is_absolute():
                raise ValueError("The acceptance report requires a fresh absolute path")
            value = {"schema_version": 1, "scope": "synthetic_durable_component_acceptance",
                     "status": "passed" if len(cls.completed_cases) == 2 else "incomplete",
                     "binary_sha256": sha(cls.binary.read_bytes()), "completed_cases": cls.completed_cases,
                     "offline_reference": cls.reference, "studies": cls.observations,
                     "synthetic_only": True, "model_calls": 0, "paid_api_cost_usd": 0,
                     "research_validated": False, "deployment_permitted": False}
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as output:
                json.dump(value, output, ensure_ascii=False, sort_keys=True, indent=2)
                output.write("\n")

    def setUp(self):
        self.fixture = history.ResearchHistoryHttpTests("runTest")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)

    def start(self, *, without_python=False):
        self.h.start(agent_owner=OWNER, without_python=without_python)

    @asynccontextmanager
    async def client(self, *, without_python=False):
        environment = {
            "PATH": str(self.h.root / "no-mcp-python") if without_python else os.environ.get("PATH", os.defpath),
            "SYNTHETIC_RUN_URL": f"http://{self.h.host}:{self.h.port}", "SYNTHETIC_RUN_TOKEN": self.h.agent_token,
            "ALPHALAB_COMPONENT_STUDY_TOOLS": "1",
        }
        with TemporaryFile() as diagnostics:
            async with transport.connected(environment, diagnostics, self.binary) as session:
                self.assertEqual({tool.name for tool in (await session.list_tools()).tools},
                                 {"research_pit_ic", "research_portfolio_replay", "submit_research",
                                  "get_run_status", "get_component_comparison", "get_component_campaign"})
                yield session

    @staticmethod
    def body(key, arm):
        fixture, suffix = ARMS[arm]
        return {"idempotency_key": key + "." + suffix, "question": QUESTION,
                "fixture": fixture, "budget_units": 1}

    def unwrap(self, reply):
        self.assertFalse(reply.isError, reply.content)
        value = reply.structuredContent
        self.assertEqual([json.loads(item.text) for item in reply.content if item.type == "text"], [value])
        for token in (self.h.token, self.h.agent_token):
            self.assertNotIn(token, reply.model_dump_json())
        return value

    async def rejected(self, session, name, arguments):
        reply = await session.call_tool(name, arguments)
        self.assertTrue(reply.isError)
        self.assertIsNone(reply.structuredContent)
        for private in (self.h.token, self.h.agent_token, "PRIVATE_FOREIGN_COMPONENT"):
            self.assertNotIn(private, reply.model_dump_json())

    def get(self, run, *, owner=OWNER):
        return self.h.get(run["run_id"], owner=owner)

    def approve(self, run, *, retry=None):
        body = {"definition_sha256": run["definition_sha256"]}
        if retry is not None:
            body["expected_attempt"] = retry
        return self.h.call("POST", BASE + "/" + run["run_id"] + "/approve", body, owner=OWNER)

    async def finish(self, run, expected="succeeded"):
        self.assertEqual(self.approve(run)[0], 200)
        return await asyncio.to_thread(self.h.terminal, run["run_id"], expected, owner=OWNER)

    async def comparison(self, session, key):
        actual = self.unwrap(await session.call_tool("get_component_comparison", {"study_key": key}))
        status, direct = self.h.call("POST", REPORT, {"study_key": key}, owner=OWNER)
        self.assertEqual(status, 200, direct)
        self.assertEqual(actual, direct)
        self.assertEqual(actual["scope"], "synthetic_ic_component_comparison")
        self.assertIn(actual["policy_version"], ("fixed-ic-component-comparison-v1", "fixed-ic-component-comparison-v2"))
        if actual["policy_version"] == "fixed-ic-component-comparison-v2":
            self.assertEqual(actual["worker_limits"], WORKER_LIMITS)
        else:
            self.assertNotIn("worker_limits", actual)
        self.assertEqual(actual["study_key"], key)
        self.assertIs(actual["read_only"], True)
        self.assertIs(actual["synthetic_only"], True)
        for field in ("full_rdagent_workflow_executed", "research_validated", "deployment_permitted"):
            self.assertIs(actual[field], False)
        self.assertEqual(actual["costs"], {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0})
        return actual

    def assert_incomplete(self, value):
        self.assertEqual(value["status"], "incomplete")
        self.assertEqual(value["reason"], "arms_incomplete")
        self.assertIsNone(value["periods"])

    def assert_arm_binding(self, report, run, arm):
        row = report["arms"][arm]
        self.assertEqual(row["fixture"], ARMS[arm][0])
        self.assertEqual(row["run_id"], run["run_id"])
        self.assertEqual(row["definition_sha256"], run["definition_sha256"])
        self.assertEqual(row["status"], run["status"])
        self.assertEqual(row["budget"], run["budget"])
        self.assertEqual(row["attempt"], 1)
        self.assertEqual(row["manifest_sha256"], run["manifest_sha256"])
        self.assertEqual(row["result_sha256"], run["manifest"]["result_sha256"])
        usage = run["manifest"]["resource_usage"]
        self.assertEqual(row["resource_usage"], {key: usage[key] for key in ("method", "wall_ns", "total_cpu_us")})
        self.assertEqual(usage["method"], "linux_rusage_thread_wait4")
        self.assertEqual(len(usage["subprocesses"]), 1)
        self.assertEqual(usage["subprocesses"][0]["state"], "exited")
        self.assertEqual(usage["subprocesses"][0]["exit_code"], 0 if run["status"] == "succeeded" else 7)
        for key in ("wall_ns", "total_cpu_us"):
            self.assertIs(type(usage[key]), int)
            self.assertGreaterEqual(usage[key], 0)

    def assert_success(self, report, runs, reference):
        self.assertEqual(report["status"], "matched")
        self.assertIsNone(report["reason"])
        self.assertEqual(report["absolute_tolerance"], 1e-12)
        self.assertEqual(report["input_sha256"], sha(PANEL.read_bytes()))
        self.assertEqual(report["budget"], {"limit_units": 2, "spent_units": 2, "reserved_units": 0, "retries": 0})
        self.assertRegex(report["plan_sha256"], r"^[a-f0-9]{64}$")
        for arm, run in runs.items():
            self.assert_arm_binding(report, run, arm)
            result = run["result"]
            self.assertEqual(result["scope"], "synthetic_ic_component_arm")
            self.assertEqual((result["status"], result["arm"], result["engine"]), ("computed", arm, "qlib.calc_ic"))
            self.assertEqual(result["input_sha256"], reference["input_sha256"])
            self.assertEqual(result["runtime"], reference["runtime"])
            expected_commit = reference["source"]["rdagent_qlib_pin" if arm == "baseline" else "current_qlib_commit"]
            self.assertEqual(result["engine_commit"], expected_commit)
            self.assertEqual(report["arms"][arm]["engine_commit"], expected_commit)
            self.assertEqual(report["arms"][arm]["worker_sha256"], result["worker_sha256"])
            self.assertEqual(run["manifest"]["resource_usage"]["subprocesses"][0]["worker_sha256"], result["worker_sha256"])
            if arm == "baseline":
                self.assertEqual(result["coverage"], reference["coverage"])
            else:
                self.assertIsNone(result["coverage"])
                self.assertEqual(result["worker_sha256"], reference["source"]["current_worker_sha256"])
            docs = run["definition"]["inputs"]["documents"]
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0]["slot"], "panel")
            self.assertEqual(docs[0]["source"], "examples/research/qlib/ic.synthetic.json")
            self.assertEqual(docs[0]["content"].encode(), PANEL.read_bytes())
            self.assertEqual(docs[0]["sha256"], reference["input_sha256"])
            admission = run["definition"]["execution_admission"]
            self.assertEqual(report["study_instance_sha256"], admission["study_instance_sha256"])
            plan = admission["component_plan"]
            if report["policy_version"] == "fixed-ic-component-comparison-v2":
                self.assertEqual(plan["policy_version"], "fixed-ic-component-v2")
                self.assertEqual(plan["worker_limits"], WORKER_LIMITS)
            else:
                self.assertNotIn("worker_limits", plan)
            self.assertEqual(report["plan_sha256"], admission["component_plan_sha256"])
            self.assertEqual(report["plan_sha256"], sha(json.dumps(plan, ensure_ascii=False, sort_keys=True,
                                                                  separators=(",", ":"), allow_nan=False).encode()))
            self.assertEqual(plan["input"]["sha256"], reference["input_sha256"])
            self.assertEqual(plan["input"]["bytes"], len(PANEL.read_bytes()))
            self.assertEqual(plan["arms"][arm]["worker_sha256"], result["worker_sha256"])
            self.assertEqual(plan["arms"][arm]["engine_commit"], expected_commit)
            self.assertEqual(report["arms"][arm]["periods"], result["periods"])
            self.assertEqual(len(result["periods"]), 2)
            for actual, expected in zip(result["periods"], reference["periods"], strict=True):
                for field in ("decision_utc_s", "label_end_utc_s", "sample_size"):
                    self.assertEqual(actual[field], expected[field])
                for metric in ("pearson_ic", "rank_ic"):
                    self.assertAlmostEqual(actual[metric], expected[metric][arm], delta=1e-12)
        self.assertEqual(len(report["periods"]), 2)
        for actual, expected in zip(report["periods"], reference["periods"], strict=True):
            for field in ("decision_utc_s", "label_end_utc_s", "sample_size"):
                self.assertEqual(actual[field], expected[field])
            for metric in ("pearson_ic", "rank_ic"):
                for field in ("baseline", "current", "absolute_difference"):
                    self.assertAlmostEqual(actual[metric][field], expected[metric][field], delta=1e-12)
                self.assertIs(actual[metric]["direction_match"], True)

    def record(self, report, runs):
        self.observations.append({"comparison": deepcopy(report), "arms": {
            arm: {"run_id": run["run_id"], "definition_sha256": run["definition_sha256"],
                  "manifest_sha256": run["manifest_sha256"], "result_sha256": run["manifest"]["result_sha256"],
                  "status": run["status"], "attempt": 1, "resource_usage": run["manifest"]["resource_usage"],
                  "result": run["result"]} for arm, run in runs.items()}})

    async def test_success_matches_offline_and_survives_workerless_restart(self):
        process = await asyncio.to_thread(subprocess.run,
            [sys.executable, "-I", "-B", str(ROOT / "integrations/rdagent_baseline/compare.py"), "--binary", str(self.binary)],
            input=PANEL.read_bytes(), cwd=self.h.root, capture_output=True, timeout=65,
            env={"PATH": os.environ.get("PATH", os.defpath)})
        self.assertEqual(process.returncode, 0, process.stderr)
        reference = json.loads(process.stdout)
        self.assertEqual(reference["status"], "matched")
        type(self).reference = reference
        self.start()
        key = "component-success"
        bodies = {arm: self.body(key, arm) for arm in ARMS}
        async with self.client() as session:
            await self.rejected(session, "get_component_comparison", {"study_key": "unregistered"})
            self.assertEqual(self.h.call("POST", REPORT, {"study_key": "unregistered"}, owner=OWNER)[0], 404)
            baseline = self.unwrap(await session.call_tool("submit_research", bodies["baseline"]))
            first = await self.comparison(session, key)
            self.assert_incomplete(first)
            self.assertEqual(first["arms"]["baseline"]["status"], "awaiting_approval")
            self.assertEqual(first["arms"]["current"]["status"], "not_submitted")
            self.assertEqual(first["budget"], {"limit_units": 2, "spent_units": 0, "reserved_units": 0, "retries": 0})
            baseline = await self.finish(baseline)
            candidate = self.unwrap(await session.call_tool("submit_research", bodies["current"]))
            pending = await self.comparison(session, key)
            self.assert_incomplete(pending)
            self.assertEqual(pending["arms"]["current"]["status"], "awaiting_approval")
            self.assertEqual(pending["budget"], {"limit_units": 2, "spent_units": 1, "reserved_units": 0, "retries": 0})
            denied = self.h.call("POST", BASE + "/" + candidate["run_id"] + "/approve",
                                 {"definition_sha256": candidate["definition_sha256"]}, owner=None, token=self.h.agent_token)
            self.assertEqual(denied[0], 403)
            candidate = await self.finish(candidate)
            runs = {"baseline": self.get(baseline), "current": self.get(candidate)}
            report = await self.comparison(session, key)
            self.assert_success(report, runs, reference)
            immutable = self.fixture.ledger()
            for arm, run in runs.items():
                visible = self.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
                self.assertEqual(visible["manifest_sha256"], run["manifest_sha256"])
                self.assertEqual(visible["manifest"]["resource_usage"], run["manifest"]["resource_usage"])
                repeated = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                self.assertEqual(repeated["attempt_number"], 1)
                self.assertEqual(repeated["budget"]["spent_units"], 1)
                self.assertEqual(self.approve(run)[0], 200)
                self.assertEqual(self.approve(run, retry=1)[0], 409)
            self.assertEqual(await self.comparison(session, key), report)
            self.assertEqual(self.fixture.ledger(), immutable)
        self.h.stop()
        self.start(without_python=True)
        self.assertFalse(Path(self.h.environment()["PATH"]).exists())
        self.assertEqual({arm: self.get(run) for arm, run in runs.items()}, runs)
        immutable = self.fixture.ledger()
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.comparison(session, key), report)
            for arm, run in runs.items():
                self.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
                self.unwrap(await session.call_tool("submit_research", bodies[arm]))
        self.assertEqual(self.fixture.ledger(), immutable)
        self.record(report, runs)
        self.completed_cases.append("success_offline_identity_and_workerless_restart")

    async def test_failure_no_retry_foreign_owner_and_immutable_budget(self):
        scripts = self.h.root / "trusted-failure-path"
        scripts.mkdir()
        marker = self.h.root / "numerical-starts"
        wrapper = scripts / "python3"
        wrapper.write_text("#!/bin/sh\nprintf '%s\\n' started >> " + shlex.quote(str(marker)) + "\nexit 7\n")
        wrapper.chmod(0o700)
        self.h.path_override = str(scripts)
        self.start()
        key = "component-failure"
        bodies = {arm: self.body(key, arm) for arm in ARMS}
        async with self.client() as session:
            runs = {}
            for arm in ARMS:
                submitted = self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                runs[arm] = await self.finish(submitted, "failed")
            runs = {arm: self.get(run) for arm, run in runs.items()}
            self.assertEqual(marker.read_text().splitlines(), ["started", "started"])
            report = await self.comparison(session, key)
            self.assert_incomplete(report)
            self.assertEqual(report["budget"], {"limit_units": 2, "spent_units": 2, "reserved_units": 0, "retries": 0})
            immutable = self.fixture.ledger()
            for arm, run in runs.items():
                self.assert_arm_binding(report, run, arm)
                self.assertIsNone(report["arms"][arm]["periods"])
                self.assertIsNone(run["result"])
                self.assertEqual(run["error"], "worker_failed")
                self.assertEqual(self.approve(run, retry=1)[0], 409)
                self.assertEqual(self.approve(run)[0], 200)
                self.unwrap(await session.call_tool("submit_research", bodies[arm]))
                visible = self.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
                self.assertEqual(visible["attempts"][0]["manifest_sha256"], run["manifest_sha256"])
            self.assertEqual(self.fixture.ledger(), immutable)
            foreign = self.h.submit({**self.body("foreign-component", "baseline"),
                                     "question": "PRIVATE_FOREIGN_COMPONENT"}, owner=OTHER)
            await self.rejected(session, "get_component_comparison", {"study_key": "foreign-component"})
            await self.rejected(session, "get_run_status", {"run_id": foreign["run_id"]})
            self.assertEqual(self.h.call("POST", REPORT, {"study_key": "foreign-component"}, owner=OWNER)[0], 404)
            self.assertEqual(self.h.call("POST", REPORT, {"study_key": key}, owner=OTHER)[0], 404)
            await self.rejected(session, "get_component_comparison", {"study_key": key, "owner": OTHER})
        self.h.stop()
        self.h.path_override = None
        self.start(without_python=True)
        immutable = self.fixture.ledger()
        self.assertEqual({arm: self.get(run) for arm, run in runs.items()}, runs)
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.comparison(session, key), report)
            for run in runs.values():
                self.assertEqual(self.approve(run, retry=1)[0], 409)
        self.assertEqual(self.fixture.ledger(), immutable)
        self.assertEqual(marker.read_text().splitlines(), ["started", "started"])
        self.record(report, runs)
        self.completed_cases.append("exit_seven_retention_no_retry_and_owner_isolation")


if __name__ == "__main__":
    unittest.main(verbosity=2)
