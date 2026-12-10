"""Actual cumulative component campaign acceptance in isolated synthetic state.

ALPHALAB_TEST_BINARY selects the frozen release. An optional fresh absolute
ALPHALAB_CAMPAIGN_REPORT path receives a private JSON receipt. Controlled Python
stand-ins exercise consumption and stopping; other rounds run the real fixed
components. No existing ledger, model, production service or market data is used.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import http.client
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryFile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_campaign_fixture", ROOT / "tests/test_durable_component_study.py")
fixture = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fixture
spec.loader.exec_module(fixture)
CAMPAIGN = fixture.BASE + "/component-campaign"
LIMITS = {"cpu_us": 5_000_000, "wall_ns": 15_000_000_000, "max_rounds_per_arm": 3}


def digest(value):
    return fixture.sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":"), allow_nan=False).encode())


def process_identity(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None


class ComponentCampaignTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        fixture.DurableComponentStudyTests.setUpClass()
        cls.binary = fixture.DurableComponentStudyTests.binary
        cls.completed_cases = []
        cls.receipts = []

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("ALPHALAB_CAMPAIGN_REPORT")
        if destination:
            path = Path(destination)
            if not path.is_absolute():
                raise ValueError("The report requires a fresh absolute path")
            report = {"schema_version": 1, "scope": "synthetic_cumulative_component_acceptance",
                      "status": "passed" if len(cls.completed_cases) == 4 else "incomplete",
                      "binary_sha256": fixture.sha(cls.binary.read_bytes()),
                      "completed_cases": cls.completed_cases, "receipts": cls.receipts,
                      "synthetic_only": True, "model_calls": 0, "paid_api_cost_usd": 0,
                      "research_validated": False, "deployment_permitted": False}
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as output:
                json.dump(report, output, ensure_ascii=False, sort_keys=True, indent=2)
                output.write("\n")

    def setUp(self):
        self.f = fixture.DurableComponentStudyTests("runTest")
        self.f.setUp()
        self.h = self.f.h
        self.addCleanup(self.f.fixture.tearDown)

    @asynccontextmanager
    async def client(self, *, without_python=False):
        environment = {
            "PATH": str(self.h.root / "no-mcp-worker") if without_python else os.environ.get("PATH", os.defpath),
            "SYNTHETIC_RUN_URL": f"http://{self.h.host}:{self.h.port}", "SYNTHETIC_RUN_TOKEN": self.h.agent_token,
            "ALPHALAB_COMPONENT_STUDY_TOOLS": "1",
        }
        with TemporaryFile() as diagnostics:
            async with fixture.transport.connected(environment, diagnostics, self.binary) as session:
                self.assertEqual({item.name for item in (await session.list_tools()).tools},
                                 {"research_pit_ic", "research_portfolio_replay", "submit_research", "get_run_status",
                                  "get_component_comparison", "get_component_campaign"})
                yield session

    def body(self, key, round_number, arm):
        return {**self.f.body(f"{key}.r{round_number}", arm), "component_campaign": key}

    async def campaign(self, session, key):
        result = self.f.unwrap(await session.call_tool("get_component_campaign", {"campaign_key": key}))
        status, direct = self.h.call("POST", CAMPAIGN, {"campaign_key": key}, owner=fixture.OWNER)
        self.assertEqual(status, 200, direct)
        self.assertEqual(result, direct)
        self.assertEqual(result["scope"], "synthetic_ic_component_campaign")
        self.assertEqual(result["policy_version"], "fixed-ic-component-campaign-v1")
        self.assertEqual(result["campaign_key"], key)
        self.assertEqual(result["campaign_sha256"], digest({"version": "ic-component-campaign-v1",
                                                          "owner": fixture.OWNER, "campaign_key": key}))
        self.assertEqual(result["limits"], LIMITS)
        self.assertIs(result["read_only"], True)
        self.assertIs(result["synthetic_only"], True)
        self.assertIs(result["research_validated"], False)
        self.assertIs(result["deployment_permitted"], False)
        for arm in result["arms"].values():
            self.assertEqual([row["round"] for row in arm["rounds"]], [1, 2, 3])
        return result

    def assert_allocation(self, run, key, round_number, arm, prior=None):
        admission = run["definition"]["execution_admission"]
        allocation = admission["component_campaign"]
        previous = [] if prior is None else prior["arms"][arm]["rounds"][:round_number - 1]
        cpu = 0 if prior is None else prior["arms"][arm]["spent_cpu_us"]
        wall = 0 if prior is None else prior["arms"][arm]["spent_wall_ns"]
        self.assertEqual(allocation, {
            "schema_version": 1, "scope": "synthetic_ic_campaign_allocation",
            "campaign_key": key, "campaign_sha256": digest({"version": "ic-component-campaign-v1",
                                                              "owner": fixture.OWNER, "campaign_key": key}),
            "study_instance_sha256": admission["study_instance_sha256"], "arm": arm, "round": round_number,
            "cpu_limit_us": LIMITS["cpu_us"], "wall_limit_ns": LIMITS["wall_ns"], "max_rounds": 3,
            "prior_spent_cpu_us": cpu, "prior_spent_wall_ns": wall,
            "allocated_cpu_us": max(0, LIMITS["cpu_us"] - cpu),
            "allocated_wall_ns": max(0, LIMITS["wall_ns"] - wall),
            "prior_evidence_sha256": digest(previous),
        })
        return allocation

    def assert_spending(self, report, arm, runs):
        total_cpu = total_wall = 0
        for index, run in enumerate(runs):
            attempt = run["attempts"][0]
            self.assertEqual(attempt["attempt"], 1)
            self.assertEqual(attempt["spent_units"], 1)
            self.assertEqual(len(run["attempts"]), 1)
            measurement = attempt["manifest"]["resource_usage"]["subprocesses"]
            self.assertEqual(len(measurement), 1)
            worker = measurement[0]
            self.assertEqual(worker["state"], "exited")
            for field in ("user_cpu_us", "system_cpu_us", "wall_ns"):
                self.assertIs(type(worker[field]), int)
                self.assertGreaterEqual(worker[field], 0)
            cpu = worker["user_cpu_us"] + worker["system_cpu_us"]
            total_cpu += cpu
            total_wall += worker["wall_ns"]
            allocation = run["definition"]["execution_admission"]["component_campaign"]
            row = report["arms"][arm]["rounds"][index]
            self.assertEqual(row, {
                "round": index + 1, "status": run["status"], "run_id": run["run_id"],
                "definition_sha256": run["definition_sha256"], "manifest_sha256": run["manifest_sha256"],
                "result_sha256": run["manifest"]["result_sha256"], "cancellation_sha256": None,
                "attempt": 1, "work_units": 1,
                "allocated_cpu_us": allocation["allocated_cpu_us"], "allocated_wall_ns": allocation["allocated_wall_ns"],
                "spent_cpu_us": cpu, "spent_wall_ns": worker["wall_ns"],
            })
        selected = report["arms"][arm]
        self.assertEqual(selected["spent_cpu_us"], total_cpu)
        self.assertEqual(selected["spent_wall_ns"], total_wall)
        self.assertEqual(selected["remaining_cpu_us"], max(0, LIMITS["cpu_us"] - total_cpu))
        self.assertEqual(selected["remaining_wall_ns"], max(0, LIMITS["wall_ns"] - total_wall))

    async def submit_error(self, session, body, code, error=None):
        before = self.f.fixture.ledger()
        await self.f.rejected(session, "submit_research", body)
        status, response = self.h.call("POST", fixture.BASE, body, owner=fixture.OWNER)
        self.assertEqual(status, code, response)
        if error is not None:
            self.assertEqual(response["error"], error)
        self.assertEqual(self.f.fixture.ledger(), before)

    def raw(self, method, path, body=None):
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
            self.assertNotIn(self.h.token.encode(), raw)
            self.assertNotIn(self.h.agent_token.encode(), raw)
            return raw
        finally:
            connection.close()

    async def restart_unchanged(self, key, runs, report):
        requests = {"campaign": ("POST", CAMPAIGN, {"campaign_key": key}),
                    **{run["run_id"]: ("GET", fixture.BASE + "/" + run["run_id"], None) for run in runs}}
        originals = {name: self.raw(*request) for name, request in requests.items()}
        ledger = self.f.fixture.ledger()
        self.h.stop()
        self.h.path_override = None
        self.f.start(without_python=True)
        self.assertEqual({name: self.raw(*request) for name, request in requests.items()}, originals)
        async with self.client(without_python=True) as session:
            self.assertEqual(await self.campaign(session, key), report)
            for run in runs:
                self.f.unwrap(await session.call_tool("get_run_status", {"run_id": run["run_id"]}))
        self.assertEqual(self.f.fixture.ledger(), ledger)
        return {name: fixture.sha(raw) for name, raw in originals.items()}

    def install_stand_in(self):
        directory = self.h.root / "campaign-test-python"
        directory.mkdir()
        mode = self.h.root / "campaign-test-mode"
        sample = self.h.root / "campaign-test-sample.json"
        executable = directory / "python3"
        executable.write_text(
            "#!" + sys.executable + "\n"
            "import hashlib,json,os,pathlib,resource,sys,threading,time\n"
            "mode=pathlib.Path(" + repr(str(mode)) + ").read_text()\n"
            "target=pathlib.Path(" + repr(str(sample)) + ")\n"
            "pending=target.with_suffix('.pending')\n"
            "pid=os.getpid();identity=pathlib.Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]\n"
            "started=time.monotonic_ns()\n"
            "def record():\n"
            " used=resource.getrusage(resource.RUSAGE_SELF)\n"
            " value={'mode':mode,'pid':pid,'identity':identity,'wall_ns':time.monotonic_ns()-started,"
            "'cpu_us':round((used.ru_utime+used.ru_stime)*1000000)}\n"
            " pending.write_text(json.dumps(value));os.replace(pending,target)\n"
            "record()\n"
            "if mode=='short':\n"
            " while time.process_time_ns()<250000000:\n"
            "  hashlib.pbkdf2_hmac('sha256',b'campaign-test',b'synthetic-salt',10000)\n"
            " record();raise SystemExit(7)\n"
            "if mode=='cpu':\n"
            " def burn():\n"
            "  while True: hashlib.pbkdf2_hmac('sha256',b'campaign-test',b'synthetic-salt',100000)\n"
            " for _ in range(2): threading.Thread(target=burn,daemon=True).start()\n"
            "while True:\n"
            " time.sleep(0.1);record()\n", encoding="utf-8")
        executable.chmod(0o700)
        self.h.path_override = str(directory)

        def stop_owned_child():
            if sample.exists():
                child = json.loads(sample.read_text())
                if process_identity(child["pid"]) == child["identity"]:
                    try:
                        os.kill(child["pid"], signal.SIGKILL)
                    except ProcessLookupError:
                        pass

        self.addCleanup(stop_owned_child)
        return mode, sample, stop_owned_child

    async def test_failure_consumes_budget_next_grant_shrinks_and_other_arm_is_independent(self):
        mode, sample, _ = self.install_stand_in()
        mode.write_text("short")
        self.f.start()
        key = "campaign-cumulative-stop"
        async with self.client() as session:
            first_body = self.body(key, 1, "baseline")
            pending = self.f.unwrap(await session.call_tool("submit_research", first_body))
            self.assert_allocation(self.f.get(pending), key, 1, "baseline")
            await self.submit_error(session, self.body(key, 2, "baseline"), 409, "campaign_predecessor_incomplete")
            first = await self.f.finish(pending, "failed")
            self.assertEqual(first["error"], "worker_failed")
            first_worker = first["manifest"]["resource_usage"]["subprocesses"][0]
            self.assertEqual(first_worker["exit_code"], 7)
            self.assertGreaterEqual(first_worker["user_cpu_us"] + first_worker["system_cpu_us"], 250_000)
            after_first = await self.campaign(session, key)
            self.assert_spending(after_first, "baseline", [first])
            self.assertEqual(after_first["arms"]["baseline"]["status"], "ready")
            self.assertEqual(after_first["arms"]["baseline"]["next_round"], 2)
            immutable_first = first["attempts"]
            mode.write_text("cpu")
            second_body = self.body(key, 2, "baseline")
            pending = self.f.unwrap(await session.call_tool("submit_research", second_body))
            allocation = self.assert_allocation(self.f.get(pending), key, 2, "baseline", after_first)
            self.assertLess(allocation["allocated_cpu_us"], LIMITS["cpu_us"])
            second = await self.f.finish(pending, "failed")
            self.assertEqual(second["error"], "component_cpu_limit")
            child = json.loads(sample.read_text())
            self.assertNotEqual(process_identity(child["pid"]), child["identity"])
            worker = second["manifest"]["resource_usage"]["subprocesses"][0]
            self.assertLess(worker["exit_code"], 0)
            cpu = worker["user_cpu_us"] + worker["system_cpu_us"]
            self.assertGreaterEqual(cpu, allocation["allocated_cpu_us"])
            self.assertLess(cpu, LIMITS["cpu_us"], "The second worker received the old full grant")
            exhausted = await self.campaign(session, key)
            self.assert_spending(exhausted, "baseline", [first, second])
            self.assertEqual(exhausted["arms"]["baseline"]["status"], "exhausted")
            self.assertFalse(exhausted["arms"]["baseline"]["can_submit_next"])
            self.assertEqual(exhausted["arms"]["baseline"]["remaining_cpu_us"], 0)
            self.assertEqual(exhausted["arms"]["current"]["status"], "ready")
            self.assertEqual(exhausted["arms"]["current"]["remaining_cpu_us"], LIMITS["cpu_us"])
            self.assertEqual(exhausted["arms"]["current"]["remaining_wall_ns"], LIMITS["wall_ns"])
            await self.submit_error(session, self.body(key, 3, "baseline"), 409, "campaign_budget_exhausted")
            for run, body in ((first, first_body), (second, second_body)):
                self.assertEqual(self.f.approve(run, retry=1)[0], 409)
                self.assertEqual(self.f.approve(run)[0], 200)
                repeated = self.f.unwrap(await session.call_tool("submit_research", body))
                self.assertEqual(repeated["attempt_number"], 1)
            self.assertEqual(self.f.get(first)["attempts"], immutable_first)
        self.h.stop()
        self.h.path_override = None
        self.f.start()
        async with self.client() as session:
            self.assertEqual(await self.campaign(session, key), exhausted)
            pending = self.f.unwrap(await session.call_tool("submit_research", self.body(key, 1, "current")))
            self.assert_allocation(self.f.get(pending), key, 1, "current", exhausted)
            current = await self.f.finish(pending)
            final = await self.campaign(session, key)
            self.assert_spending(final, "current", [current])
            self.assertEqual(final["arms"]["baseline"], exhausted["arms"]["baseline"])
            runs = [self.f.get(run) for run in (first, second, current)]
            self.assertTrue(all(run["owner_budget"]["spent_units"] == 3 for run in runs))
        byte_hashes = await self.restart_unchanged(key, runs, final)
        self.receipts.append({"case": "failure_consumption_reduced_grant_and_arm_isolation",
                              "after_short_failure": after_first, "after_reduced_cpu_stop": exhausted,
                              "final": final, "runs": runs, "http_body_sha256_before_after": byte_hashes,
                              "stand_in_observation": {k: child[k] for k in ("mode", "cpu_us", "wall_ns")},
                              "process_stopped": True})
        self.completed_cases.append("failure_consumption_reduced_grant_and_arm_isolation")

    async def test_real_three_rounds_concurrent_idempotency_cap_and_standalone_compatibility(self):
        self.f.start()
        key = "campaign-three-rounds"
        async with self.client() as session:
            await self.f.rejected(session, "get_component_campaign", {"campaign_key": key})
            self.assertEqual(self.h.call("POST", CAMPAIGN, {"campaign_key": key}, owner=fixture.OWNER)[0], 404)
            await self.submit_error(session, self.body(key, 2, "baseline"), 409, "campaign_predecessor_incomplete")
            legacy = self.f.unwrap(await session.call_tool("submit_research", self.f.body("legacy-component", "baseline")))
            legacy_full = self.f.get(legacy)
            self.assertNotIn("component_campaign", legacy_full["definition"]["execution_admission"])
            standalone = self.f.unwrap(await session.call_tool("get_component_comparison", {"study_key": "legacy-component"}))
            self.assertEqual(standalone["policy_version"], "fixed-ic-component-comparison-v2")
            self.assertNotIn("campaign", standalone)
            self.assertTrue(all("allocated_grant" not in arm for arm in standalone["arms"].values()))
            body = self.body(key, 1, "baseline")
            barrier = threading.Barrier(2)

            def register():
                barrier.wait(timeout=5)
                return self.h.call("POST", fixture.BASE, body, owner=fixture.OWNER)

            def concurrent():
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(register) for _ in range(2)]
                    return [f.result(timeout=10) for f in futures]

            replies = await asyncio.to_thread(concurrent)
            self.assertEqual([status for status, _ in replies], [201, 201])
            self.assertEqual(replies[0][1], replies[1][1])
            self.assert_allocation(replies[0][1], key, 1, "baseline")
            before = await self.campaign(session, key)
            self.assertEqual(before["arms"]["baseline"]["status"], "pending")
            self.assertFalse(before["arms"]["baseline"]["can_submit_next"])
            await self.submit_error(session, self.f.body(key + ".r1", "current"), 409)
            await self.submit_error(session, {**body, "question": "Different question under the same immutable key."}, 409)
            runs = {"baseline": [], "current": []}
            snapshots = []
            for round_number in (1, 2, 3):
                preceding = await self.campaign(session, key)
                pending = {}
                for arm in fixture.ARMS:
                    submitted = self.f.unwrap(await session.call_tool("submit_research", self.body(key, round_number, arm)))
                    self.assert_allocation(self.f.get(submitted), key, round_number, arm,
                                           preceding if round_number > 1 else None)
                    pending[arm] = submitted
                for arm in fixture.ARMS:
                    run = await self.f.finish(pending[arm])
                    runs[arm].append(run)
                    self.assertEqual([period["sample_size"] for period in run["result"]["periods"]], [3, 3])
                    for period, pearson, rank in zip(run["result"]["periods"], (0.9607689228305228, -1.0), (1.0, -1.0), strict=True):
                        self.assertAlmostEqual(period["pearson_ic"], pearson, delta=1e-12)
                        self.assertAlmostEqual(period["rank_ic"], rank, delta=1e-12)
                summary = await self.campaign(session, key)
                for arm in fixture.ARMS:
                    self.assert_spending(summary, arm, runs[arm])
                pair = self.f.unwrap(await session.call_tool("get_component_comparison", {"study_key": key + f".r{round_number}"}))
                self.assertEqual(pair["policy_version"], "fixed-ic-component-comparison-v3")
                self.assertEqual(pair["status"], "matched")
                self.assertEqual(pair["campaign"], {"schema_version": 1, "scope": "synthetic_ic_component_campaign_pair",
                                                   "campaign_key": key, "campaign_sha256": summary["campaign_sha256"], "round": round_number})
                for arm in fixture.ARMS:
                    allocation = runs[arm][-1]["definition"]["execution_admission"]["component_campaign"]
                    self.assertEqual(pair["arms"][arm]["allocated_grant"],
                                     {"cpu_us": allocation["allocated_cpu_us"], "wall_ns": allocation["allocated_wall_ns"]})
                snapshots.append({"campaign": summary, "pair": pair})
            final = snapshots[-1]["campaign"]
            for arm in fixture.ARMS:
                self.assertEqual(final["arms"][arm]["status"], "complete")
                self.assertIsNone(final["arms"][arm]["next_round"])
                self.assertFalse(final["arms"][arm]["can_submit_next"])
                self.assertGreater(final["arms"][arm]["remaining_cpu_us"], 0)
                await self.submit_error(session, self.body(key, 4, arm), 400, "invalid_input")
            immutable = self.f.fixture.ledger()
            for arm in fixture.ARMS:
                for round_number, run in enumerate(runs[arm], 1):
                    repeated = self.f.unwrap(await session.call_tool("submit_research", self.body(key, round_number, arm)))
                    self.assertEqual(repeated["run_id"], run["run_id"])
                    self.assertEqual(self.f.approve(run)[0], 200)
                    self.assertEqual(self.f.approve(run, retry=1)[0], 409)
            self.assertEqual(self.h.call("POST", CAMPAIGN, {"campaign_key": key}, owner=fixture.OTHER)[0], 404)
            self.assertEqual(self.f.fixture.ledger(), immutable)
            self.assertEqual(self.f.get(legacy)["attempts"], [])
            records = [self.f.get(run) for rows in runs.values() for run in rows]
            self.assertTrue(all(run["owner_budget"]["spent_units"] == 6 for run in records))
        byte_hashes = await self.restart_unchanged(key, records + [self.f.get(legacy)], final)
        async with self.client(without_python=True) as session:
            self.assertEqual(self.f.unwrap(await session.call_tool("get_component_comparison", {"study_key": "legacy-component"})), standalone)
        self.receipts.append({"case": "three_real_rounds_concurrency_and_cap", "rounds": snapshots,
                              "runs": records, "http_body_sha256_before_after": byte_hashes,
                              "standalone_record_unenrolled": True})
        self.completed_cases.append("three_real_rounds_concurrency_and_cap")

    async def test_interrupted_unknown_usage_blocks_following_round_without_backfill(self):
        mode, sample, stop_owned_child = self.install_stand_in()
        mode.write_text("wait")
        self.f.start()
        key = "campaign-unknown-usage"
        async with self.client() as session:
            submitted = self.f.unwrap(await session.call_tool("submit_research", self.body(key, 1, "baseline")))
            self.assertEqual(self.f.approve(submitted)[0], 200)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                running = self.f.get(submitted)
                if running["status"] == "running" and sample.exists():
                    break
                await asyncio.sleep(0.02)
            else:
                self.fail("Did not observe the actual running controlled child")
            live = await self.campaign(session, key)
            self.assertEqual(live["arms"]["baseline"]["status"], "pending")
            self.assertIsNone(live["arms"]["baseline"]["spent_cpu_us"])
            self.assertFalse(live["arms"]["baseline"]["can_submit_next"])
        self.h.process.kill()
        self.assertEqual(self.h.process.wait(timeout=5), -signal.SIGKILL)
        stop_owned_child()
        self.h.stop()
        self.h.path_override = None
        self.f.start(without_python=True)
        interrupted = self.f.get(submitted)
        self.assertEqual(interrupted["status"], "interrupted")
        self.assertEqual(interrupted["budget"]["spent_units"], 1)
        async with self.client(without_python=True) as session:
            unknown = await self.campaign(session, key)
            arm = unknown["arms"]["baseline"]
            self.assertEqual(arm["status"], "uncertain")
            self.assertFalse(arm["can_submit_next"])
            self.assertEqual(arm["next_round"], 2)  # Ordinal hint is not permission to register it.
            self.assertIsNone(arm["spent_cpu_us"])
            self.assertIsNone(arm["spent_wall_ns"])
            self.assertIsNone(arm["remaining_cpu_us"])
            self.assertIsNone(arm["remaining_wall_ns"])
            await self.submit_error(session, self.body(key, 2, "baseline"), 409, "campaign_usage_unavailable")
            self.assertEqual(self.f.approve(interrupted, retry=1)[0], 409)
        byte_hashes = await self.restart_unchanged(key, [interrupted], unknown)
        self.receipts.append({"case": "unknown_usage_blocks_next_round", "campaign": unknown,
                              "interrupted_attempt": interrupted["attempts"][0],
                              "http_body_sha256_before_after": byte_hashes})
        self.completed_cases.append("unknown_usage_blocks_next_round")

    async def test_wall_failure_reduces_next_wall_grant_and_exhausts_only_wall(self):
        mode, sample, _ = self.install_stand_in()
        mode.write_text("short")
        self.f.start()
        key = "campaign-wall-stop"
        async with self.client() as session:
            first_body = self.body(key, 1, "baseline")
            pending = self.f.unwrap(await session.call_tool("submit_research", first_body))
            self.assert_allocation(self.f.get(pending), key, 1, "baseline")
            first = await self.f.finish(pending, "failed")
            self.assertEqual(first["error"], "worker_failed")
            first_worker = first["manifest"]["resource_usage"]["subprocesses"][0]
            self.assertEqual(first_worker["exit_code"], 7)
            self.assertGreater(first_worker["wall_ns"], 0)
            after_first = await self.campaign(session, key)
            self.assert_spending(after_first, "baseline", [first])
            self.assertEqual(after_first["arms"]["baseline"]["status"], "ready")
            immutable_first = first["attempts"]
            mode.write_text("wait")
            second_body = self.body(key, 2, "baseline")
            pending = self.f.unwrap(await session.call_tool("submit_research", second_body))
            grant = self.assert_allocation(self.f.get(pending), key, 2, "baseline", after_first)
            self.assertEqual(grant["allocated_wall_ns"], LIMITS["wall_ns"] - first_worker["wall_ns"])
            self.assertLess(grant["allocated_wall_ns"], LIMITS["wall_ns"])
            second = await self.f.finish(pending, "failed")
            self.assertEqual(second["error"], "component_wall_limit")
            worker = second["manifest"]["resource_usage"]["subprocesses"][0]
            self.assertLess(worker["exit_code"], 0)
            self.assertGreaterEqual(worker["wall_ns"], grant["allocated_wall_ns"])
            self.assertLess(worker["wall_ns"], LIMITS["wall_ns"], "The second worker received a fresh full wall grant")
            child = json.loads(sample.read_text())
            self.assertNotEqual(process_identity(child["pid"]), child["identity"])
            exhausted = await self.campaign(session, key)
            self.assert_spending(exhausted, "baseline", [first, second])
            arm = exhausted["arms"]["baseline"]
            self.assertEqual(arm["status"], "exhausted")
            self.assertEqual(arm["remaining_wall_ns"], 0)
            self.assertGreater(arm["remaining_cpu_us"], 0)
            self.assertFalse(arm["can_submit_next"])
            self.assertEqual(exhausted["arms"]["current"]["remaining_wall_ns"], LIMITS["wall_ns"])
            await self.submit_error(session, self.body(key, 3, "baseline"), 409, "campaign_budget_exhausted")
            for run, body in ((first, first_body), (second, second_body)):
                self.assertEqual(self.f.approve(run, retry=1)[0], 409)
                self.assertEqual(self.f.approve(run)[0], 200)
                self.f.unwrap(await session.call_tool("submit_research", body))
            self.assertEqual(self.f.get(first)["attempts"], immutable_first)
            runs = [self.f.get(first), self.f.get(second)]
            self.assertTrue(all(run["owner_budget"]["spent_units"] == 2 for run in runs))
        byte_hashes = await self.restart_unchanged(key, runs, exhausted)
        self.receipts.append({"case": "cumulative_wall_stop_with_cpu_remaining",
                              "after_short_failure": after_first, "after_reduced_wall_stop": exhausted,
                              "runs": runs, "http_body_sha256_before_after": byte_hashes,
                              "stand_in_observation": {k: child[k] for k in ("mode", "cpu_us", "wall_ns")},
                              "process_stopped": True})
        self.completed_cases.append("cumulative_wall_stop_with_cpu_remaining")


if __name__ == "__main__":
    unittest.main(verbosity=2)
