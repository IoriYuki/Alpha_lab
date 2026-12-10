"""Real component CPU/wall stops and actual v1 archive compatibility.

Only fresh isolated synthetic ledgers and trusted Python stand-ins are used.
Set ALPHALAB_TEST_BINARY to the new release; ALPHALAB_PRIOR_COMPONENT_BINARY
enables actual v1 creation/upgrade. ALPHALAB_COMPONENT_LIMITS_REPORT optionally
writes a fresh 0600 JSON receipt. No model or production state is accessed.
"""

import http.client
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_component_budget_fixture", ROOT / "tests/test_durable_component_study.py")
fixture = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fixture
spec.loader.exec_module(fixture)


def process_identity(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None


class ComponentBudgetEnforcementTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        fixture.DurableComponentStudyTests.setUpClass()
        cls.binary = fixture.DurableComponentStudyTests.binary
        cls.receipts = []
        cls.completed_cases = []

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("ALPHALAB_COMPONENT_LIMITS_REPORT")
        if destination:
            path = Path(destination)
            if not path.is_absolute():
                raise ValueError("Report path must be absolute and new")
            value = {
                "schema_version": 1, "scope": "synthetic_component_limit_acceptance",
                "status": "passed" if len(cls.completed_cases) == 2 else "incomplete",
                "binary_sha256": fixture.sha(cls.binary.read_bytes()),
                "completed_cases": cls.completed_cases, "receipts": cls.receipts,
                "synthetic_only": True, "model_calls": 0, "paid_api_cost_usd": 0,
                "research_validated": False, "deployment_permitted": False,
                "limitations": "Limit failures use trusted CPU/sleep stand-ins, not untrusted-code isolation or a performance ranking.",
            }
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as output:
                json.dump(value, output, ensure_ascii=False, sort_keys=True, indent=2)
                output.write("\n")

    def setUp(self):
        self.f = fixture.DurableComponentStudyTests("runTest")
        self.f.setUp()
        self.h = self.f.h
        # The composed IsolatedAsyncioTestCase never owns an asyncio runner;
        # register its actual synchronous fixture teardown directly.
        self.addCleanup(self.f.fixture.tearDown)

    def raw_response(self, method, path, body=None):
        headers = {"Authorization": "Bearer " + self.h.token, "X-Alpha-User-Id": fixture.OWNER}
        encoded = None
        if body is not None:
            encoded = json.dumps(body, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(self.h.host, self.h.port, timeout=10)
        try:
            connection.request(method, path, body=encoded, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200, raw)
            for token in (self.h.token, self.h.agent_token):
                self.assertNotIn(token.encode(), raw)
            return raw
        finally:
            connection.close()

    def install_stand_in(self):
        directory = self.h.root / "trusted-limit-python"
        directory.mkdir()
        mode = self.h.root / "trusted-limit-mode"
        observed = self.h.root / "trusted-limit-observed.json"
        wrapper = directory / "python3"
        # The executable and telemetry paths are controlled by this test. No
        # submitted task supplies code, a path, a timeout or a resource limit.
        script = (
            "#!" + sys.executable + "\n"
            "import hashlib, json, os, pathlib, resource, threading, time\n"
            "mode = pathlib.Path(" + repr(str(mode)) + ").read_text()\n"
            "target = pathlib.Path(" + repr(str(observed)) + ")\n"
            "temporary = target.with_suffix('.pending')\n"
            "pid = os.getpid()\n"
            "identity = pathlib.Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]\n"
            "started = time.monotonic_ns()\n"
            "def record():\n"
            "    used = resource.getrusage(resource.RUSAGE_SELF)\n"
            "    main = resource.getrusage(resource.RUSAGE_THREAD)\n"
            "    value = {'mode':mode,'pid':pid,'process_start':identity,'wall_ns':time.monotonic_ns()-started,"
            "'cpu_us':round((used.ru_utime+used.ru_stime)*1000000),"
            "'main_thread_cpu_us':round((main.ru_utime+main.ru_stime)*1000000)}\n"
            "    temporary.write_text(json.dumps(value))\n"
            "    os.replace(temporary, target)\n"
            "record()\n"
            "if mode == 'cpu':\n"
            "    def burn():\n"
            "        while True:\n"
            "            hashlib.pbkdf2_hmac('sha256', b'synthetic-cpu-input', b'synthetic-salt', 100000)\n"
            "    for _ in range(2):\n"
            "        threading.Thread(target=burn, daemon=True).start()\n"
            "    while True:\n"
            "        time.sleep(0.1)\n"
            "        record()\n"
            "elif mode == 'wall':\n"
            "    while True:\n"
            "        time.sleep(0.1)\n"
            "        record()\n"
            "else:\n"
            "    raise SystemExit(91)\n"
        )
        wrapper.write_text(script, encoding="utf-8")
        wrapper.chmod(0o700)
        self.h.path_override = str(directory)

        def clean_owned_child():
            if observed.exists():
                child = json.loads(observed.read_text())
                if process_identity(child["pid"]) == child["process_start"]:
                    try:
                        os.kill(child["pid"], signal.SIGKILL)
                    except ProcessLookupError:
                        pass

        self.addCleanup(clean_owned_child)
        return mode, observed

    async def test_real_cpu_and_wall_stops_are_metered_retained_and_not_retryable(self):
        mode, observed = self.install_stand_in()
        self.f.start()
        key = "bounded-components"
        bodies = {arm: self.f.body(key, arm) for arm in fixture.ARMS}
        runs = {}
        telemetry = {}
        async with self.f.client() as session:
            for arm, scenario in (("baseline", "cpu"), ("current", "wall")):
                mode.write_text(scenario)
                if observed.exists():
                    observed.unlink()
                submitted = self.f.unwrap(await session.call_tool("submit_research", bodies[arm]))
                full = self.f.get(submitted)
                plan = full["definition"]["execution_admission"]["component_plan"]
                self.assertEqual(plan["policy_version"], "fixed-ic-component-v2")
                self.assertEqual(plan["worker_limits"], fixture.WORKER_LIMITS)
                stopped = await self.f.finish(submitted, "failed")
                child = json.loads(observed.read_text())
                self.assertEqual(child["mode"], scenario)
                self.assertNotEqual(process_identity(child["pid"]), child["process_start"],
                                    "The specific numerical process remained alive after its terminal receipt")
                failure = "component_" + scenario + "_limit"
                self.assertEqual(stopped["error"], failure)
                attempt = stopped["attempts"][0]
                self.assertEqual(attempt["manifest"]["error"], failure)
                self.assertIsNone(attempt["result"])
                self.assertIsNone(attempt["manifest"]["result_sha256"])
                usage = attempt["manifest"]["resource_usage"]
                self.assertEqual(usage["method"], "linux_rusage_thread_wait4")
                self.assertEqual(len(usage["subprocesses"]), 1)
                worker = usage["subprocesses"][0]
                self.assertEqual(worker["state"], "exited")
                self.assertIs(type(worker["exit_code"]), int)
                self.assertLess(worker["exit_code"], 0)  # Do not assume a particular stopping signal.
                self.assertIsNone(worker["reason"])
                for field in ("wall_ns", "user_cpu_us", "system_cpu_us"):
                    self.assertIs(type(worker[field]), int)
                    self.assertGreaterEqual(worker[field], 0)
                self.assertEqual(worker["worker_sha256"], plan["arms"][arm]["worker_sha256"])
                self.assertGreaterEqual(worker["wall_ns"], child["wall_ns"])
                cpu = worker["user_cpu_us"] + worker["system_cpu_us"]
                self.assertGreaterEqual(cpu + 2, child["cpu_us"])
                # Bounds refer to the declared safety cap, not relative speed.
                if scenario == "cpu":
                    self.assertGreaterEqual(cpu, fixture.WORKER_LIMITS["cpu_seconds"] * 1_000_000)
                    self.assertGreaterEqual(child["cpu_us"], (fixture.WORKER_LIMITS["cpu_seconds"] - 1) * 1_000_000)
                    self.assertLess(child["main_thread_cpu_us"], fixture.WORKER_LIMITS["cpu_seconds"] * 100_000,
                                    "The sleeping main thread must not account for the process-wide CPU stop")
                else:
                    self.assertGreaterEqual(worker["wall_ns"], fixture.WORKER_LIMITS["wall_seconds"] * 1_000_000_000)
                    self.assertGreaterEqual(child["wall_ns"], (fixture.WORKER_LIMITS["wall_seconds"] - 1) * 1_000_000_000)
                self.assertLessEqual(worker["wall_ns"], (fixture.WORKER_LIMITS["wall_seconds"] + 5) * 1_000_000_000)
                telemetry[arm] = {key: child[key] for key in ("mode", "wall_ns", "cpu_us", "main_thread_cpu_us")}
                telemetry[arm]["process_stopped"] = True
                runs[arm] = stopped
            runs = {arm: self.f.get(run) for arm, run in runs.items()}
            comparison = await self.f.comparison(session, key)
            self.f.assert_incomplete(comparison)
            self.assertEqual(comparison["worker_limits"], fixture.WORKER_LIMITS)
            self.assertEqual(comparison["budget"], {"limit_units": 2, "spent_units": 2, "reserved_units": 0, "retries": 0})
            immutable = self.f.fixture.ledger()
            for arm, run in runs.items():
                self.assertEqual(comparison["arms"][arm]["reason"], run["error"])
                self.assertEqual(comparison["arms"][arm]["manifest_sha256"], run["manifest_sha256"])
                self.assertEqual(comparison["arms"][arm]["resource_usage"],
                                 {field: run["manifest"]["resource_usage"][field] for field in ("method", "wall_ns", "total_cpu_us")})
                self.assertEqual(self.f.approve(run, retry=1)[0], 409)
                self.assertEqual(self.f.approve(run)[0], 200)
                self.f.unwrap(await session.call_tool("submit_research", bodies[arm]))
                status = self.f.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
                self.assertEqual(status["manifest_sha256"], run["manifest_sha256"])
            self.assertEqual(self.f.fixture.ledger(), immutable)
        self.h.stop()
        self.h.path_override = None
        self.f.start(without_python=True)
        self.assertEqual({arm: self.f.get(run) for arm, run in runs.items()}, runs)
        immutable = self.f.fixture.ledger()
        async with self.f.client(without_python=True) as session:
            self.assertEqual(await self.f.comparison(session, key), comparison)
        self.assertEqual(self.f.fixture.ledger(), immutable)
        self.receipts.append({"kind": "actual_cpu_and_wall_stops", "comparison": comparison,
                              "stand_in_observations": telemetry,
                              "attempts": {arm: run["attempts"][0] for arm, run in runs.items()}})
        self.completed_cases.append("cpu_wall_stop_retention_and_workerless_reread")

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_COMPONENT_BINARY"), "requires an actual retained v1 release")
    async def test_actual_v1_archive_reads_unchanged_and_cannot_mix_new_arm(self):
        prior = Path(os.environ["ALPHALAB_PRIOR_COMPONENT_BINARY"]).resolve()
        prior_sha = fixture.sha(prior.read_bytes())
        self.assertNotEqual(prior_sha, fixture.sha(self.binary.read_bytes()))
        self.h.binary = prior
        self.f.start()
        key, missing_key = "v1-complete", "v1-one-arm"
        async with self.f.client() as session:
            runs = {}
            for arm in fixture.ARMS:
                submitted = self.f.unwrap(await session.call_tool("submit_research", self.f.body(key, arm)))
                runs[arm] = await self.f.finish(submitted)
            runs = {arm: self.f.get(run) for arm, run in runs.items()}
            old_report = await self.f.comparison(session, key)
            self.assertEqual(old_report["policy_version"], "fixed-ic-component-comparison-v1")
            self.assertEqual(old_report["status"], "matched")
            self.assertNotIn("worker_limits", old_report)
            missing = self.f.unwrap(await session.call_tool("submit_research", self.f.body(missing_key, "baseline")))
            old_missing = await self.f.comparison(session, missing_key)
            self.f.assert_incomplete(old_missing)
            original_projection = {arm: self.f.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
                                   for arm, run in runs.items()}
            missing_full = self.f.get(missing)
            requests = {
                "complete_report": ("POST", fixture.REPORT, {"study_key": key}),
                "missing_arm_report": ("POST", fixture.REPORT, {"study_key": missing_key}),
                **{arm: ("GET", fixture.BASE + "/" + run["run_id"], None) for arm, run in runs.items()},
                "missing_run": ("GET", fixture.BASE + "/" + missing["run_id"], None),
            }
            original_bytes = {name: self.raw_response(*request) for name, request in requests.items()}
        self.h.stop()
        database = self.h.research / "runs.sqlite3"
        database_sha = fixture.sha(database.read_bytes())
        immutable = self.f.fixture.ledger()
        self.h.binary = self.binary
        self.f.start(without_python=True)
        self.assertEqual(fixture.sha(database.read_bytes()), database_sha)
        self.assertEqual({arm: self.f.get(run) for arm, run in runs.items()}, runs)
        self.assertEqual(self.f.get(missing), missing_full)
        self.assertEqual({name: self.raw_response(*request) for name, request in requests.items()}, original_bytes)
        async with self.f.client(without_python=True) as session:
            self.assertEqual(await self.f.comparison(session, key), old_report)
            self.assertEqual(await self.f.comparison(session, missing_key), old_missing)
            for arm, run in runs.items():
                self.assertEqual(self.f.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]})), original_projection[arm])
            self.assertEqual(self.f.fixture.ledger(), immutable)
            self.assertEqual(fixture.sha(database.read_bytes()), database_sha)
            await self.f.rejected(session, "submit_research", self.f.body(missing_key, "current"))
            code, _ = self.h.call("POST", fixture.BASE, self.f.body(missing_key, "current"), owner=fixture.OWNER)
            self.assertEqual(code, 409)
            self.assertEqual(await self.f.comparison(session, missing_key), old_missing)
        self.assertEqual(self.f.fixture.ledger(), immutable)
        self.assertEqual(self.f.get(missing), missing_full)
        self.h.stop()
        self.assertEqual(fixture.sha(database.read_bytes()), database_sha)
        self.receipts.append({"kind": "actual_v1_workerless_upgrade", "prior_binary_sha256": prior_sha,
                              "database_sha256_before_after": database_sha,
                              "http_body_sha256_before_after": {name: fixture.sha(raw) for name, raw in original_bytes.items()},
                              "complete_report": old_report, "missing_arm_report": old_missing,
                              "v1_snapshots_unchanged": True, "mixed_version_submission_rejected": True})
        self.completed_cases.append("actual_v1_read_compatibility_and_mixed_plan_rejection")


if __name__ == "__main__":
    unittest.main(verbosity=2)
