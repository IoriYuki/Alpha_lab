"""Real isolated HTTP acceptance for immutable per-attempt resource measurements.

Run after building the metering release:
    python3 -I -B tests/research_resource_usage_http.py
ALPHALAB_TEST_BINARY selects an absolute release path. Only fresh workspace and
research state are used. The native executor remains disabled. Measurements are
observations, not performance rankings or permission to run market research.
"""

from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_resource_http_fixture", ROOT / "tests/research_runs_http.py")
helper = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = helper
spec.loader.exec_module(helper)


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


class ResearchResourceUsageHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        helper.ResearchRunsHttpTests.setUpClass()
        cls.observations = []
        cls.completed_cases = []

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("ALPHALAB_RESOURCE_USAGE_REPORT")
        if destination:
            path = Path(destination)
            if not path.is_absolute():
                raise ValueError("ALPHALAB_RESOURCE_USAGE_REPORT must be a fresh absolute path")
            report = {
                "schema_version": 1, "scope": "synthetic_resource_usage_http_acceptance",
                "status": "passed" if len(cls.completed_cases) == 2 else "incomplete",
                "binary_sha256": hashlib.sha256(helper.ResearchRunsHttpTests.binary.read_bytes()).hexdigest(),
                "completed_cases": cls.completed_cases, "observations": cls.observations,
                "synthetic_only": True, "model_calls": 0, "paid_api_cost_usd": 0,
                "research_validated": False, "deployment_permitted": False,
                "limitations": "Observed process and thread usage is not a performance comparison or resource-limit enforcement.",
            }
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as output:
                json.dump(report, output, ensure_ascii=False, sort_keys=True, indent=2)
                output.write("\n")

    def setUp(self):
        # Compose the accepted lifecycle fixture without inheriting its tests.
        self.h = helper.ResearchRunsHttpTests(methodName="runTest")
        self.h.setUp()
        self.addCleanup(self.h.tearDown)

    def assert_attempt(self, run, number, expected_status):
        attempt = run["attempts"][number - 1]
        self.assertEqual(attempt["attempt"], number)
        self.assertEqual(attempt["status"], expected_status)
        manifest = attempt["manifest"]
        self.assertEqual(manifest["attempt"], number)
        self.assertEqual(manifest["run_id"], run["run_id"])
        self.assertEqual(manifest["definition_sha256"], run["definition_sha256"])
        self.assertEqual(manifest["status"], expected_status)
        self.assertEqual(attempt["manifest_sha256"], canonical_digest(manifest))
        self.assertIs(manifest["research_validated"], False)
        self.assertIs(manifest["deployment_permitted"], False)
        usage = manifest["resource_usage"]
        self.assertIsInstance(usage, dict)
        return usage

    def assert_usage(self, usage, expected_exit):
        self.assertEqual(set(usage), {"schema_version", "method", "wall_ns", "thread", "subprocesses",
                                     "total_cpu_us", "total_cpu_reason"})
        self.assertIs(type(usage["schema_version"]), int)
        self.assertEqual(usage["schema_version"], 1)
        self.assertEqual(usage["method"], "linux_rusage_thread_wait4")
        self.assert_uint(usage["wall_ns"])
        self.assertGreater(usage["wall_ns"], 0)
        thread = usage["thread"]
        self.assertEqual(set(thread), {"user_cpu_us", "system_cpu_us", "reason"})
        self.assertIsNone(thread["reason"])
        for field in ("user_cpu_us", "system_cpu_us"):
            self.assert_uint(thread[field])
        self.assertEqual(len(usage["subprocesses"]), 1, "Each selected recipe invokes exactly one numerical worker")
        worker = usage["subprocesses"][0]
        self.assertEqual(set(worker), {"sequence", "worker_sha256", "state", "exit_code", "wall_ns",
                                      "user_cpu_us", "system_cpu_us", "reason"})
        self.assert_uint(worker["sequence"])
        self.assertRegex(worker["worker_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(worker["state"], "exited")
        self.assertIs(type(worker["exit_code"]), int)
        self.assertEqual(worker["exit_code"], expected_exit)
        self.assertIsNone(worker["reason"])
        for field in ("wall_ns", "user_cpu_us", "system_cpu_us"):
            self.assert_uint(worker[field])
        self.assertGreater(worker["wall_ns"], 0)
        self.assert_uint(usage["total_cpu_us"])
        self.assertIsNone(usage["total_cpu_reason"])
        self.assertEqual(usage["total_cpu_us"], sum(thread[field] + worker[field]
                                                 for field in ("user_cpu_us", "system_cpu_us")))

    def assert_uint(self, value):
        self.assertIs(type(value), int)
        self.assertGreaterEqual(value, 0)
        self.assertLessEqual(value, 2**64 - 1)

    def record(self, run):
        for attempt in run["attempts"]:
            self.observations.append({
                "fixture": run["definition"]["fixture"], "run_id": run["run_id"],
                "attempt": attempt["attempt"], "status": attempt["status"],
                "spent_units": attempt["spent_units"], "manifest_sha256": attempt["manifest_sha256"],
                "resource_usage": deepcopy(attempt["manifest"]["resource_usage"]),
            })

    def assert_pair_usage(self, records):
        expected = {"scope": "selected_archived_portfolio_attempts"}
        references = []
        originals = []
        for (body, run_id, attempts), arm in zip(records, ("baseline", "candidate"), strict=True):
            attempt = attempts[0]
            usage = attempt["manifest"]["resource_usage"]
            expected[arm] = {
                "run_id": run_id, "attempt": 1, "manifest_sha256": attempt["manifest_sha256"],
                "status": "measured", "method": usage["method"],
                "wall_ns": usage["wall_ns"], "total_cpu_us": usage["total_cpu_us"],
            }
            references.append({"run_id": run_id, "attempt": 1})
            originals.append(self.h.get(run_id))
        for left, right in (references, list(reversed(references))):
            status, comparison = self.h.call("POST", helper.BASE + "/compare", {"left": left, "right": right})
            self.assertEqual(status, 200, comparison)
            self.assertEqual(comparison["status"], "comparable")
            self.assertEqual(comparison["resource_usage"], expected)
        self.assertEqual([self.h.get(run_id) for _, run_id, _ in records], originals)

    def test_paired_portfolio_attempts_keep_observed_usage_and_idempotency_after_restart(self):
        self.h.start()
        records = []
        instance = None
        for arm in ("baseline", "candidate"):
            body = self.h.definition("portfolio_study_" + arm + "_v1", "metered-pair." + arm)
            pending = self.h.submit(body)
            self.h.assert_run(pending, spent=0, attempts=0)
            self.assertEqual(self.h.submit(body), pending)
            actual_instance = pending["definition"]["execution_admission"]["study_instance_sha256"]
            if instance is None:
                instance = actual_instance
            self.assertEqual(actual_instance, instance)
            self.h.approve(pending)
            completed = self.h.terminal(pending["run_id"], "succeeded")
            usage = self.assert_attempt(completed, 1, "succeeded")
            self.assert_usage(usage, 0)
            self.assertEqual(usage["subprocesses"][0]["worker_sha256"], completed["result"]["result"]["worker_sha256"])
            self.assertEqual(completed["result"]["status"], "computed")
            self.assertEqual(completed["attempts"][0]["result"], completed["result"])
            records.append((body, completed["run_id"], deepcopy(completed["attempts"])))
        self.assertNotEqual(records[0][1], records[1][1])
        for body, run_id, original_attempts in records:
            current = self.h.get(run_id)
            self.assertEqual(current["attempts"], original_attempts)
            self.assertEqual(current["owner_budget"]["spent_units"], 2)
            self.h.assert_no_repeat_charge(body, current)
        self.assert_pair_usage(records)
        self.h.without_python = True
        self.h.restart()
        for body, run_id, original_attempts in records:
            current = self.h.get(run_id)
            self.assertEqual(current["attempts"], original_attempts)
            self.h.assert_run(current, spent=1, attempts=1)
            self.h.assert_no_repeat_charge(body, current)
            self.record(current)
        self.assert_pair_usage(records)
        self.completed_cases.append("paired_portfolio_idempotency_and_restart")

    def test_failed_numerical_child_usage_survives_restart_and_explicit_retry(self):
        scripts = self.h.root / "trusted-failing-python"
        scripts.mkdir()
        marker = self.h.root / "numerical-worker-starts"
        wrapper = scripts / "python3"
        wrapper.write_text("#!/bin/sh\nprintf '%s\\n' 'started' >> " + shlex.quote(str(marker)) + "\nexit 7\n")
        wrapper.chmod(0o700)
        self.h.path_override = str(scripts)
        self.h.start()
        body = dict(self.h.definition("pit_ic_v1", "metered-failure-retry"), budget_units=2)
        pending = self.h.submit(body)
        self.h.approve(pending)
        failed = self.h.terminal(pending["run_id"], "failed")
        self.assertEqual(marker.read_text().splitlines(), ["started"])
        self.assertEqual(failed["error"], "worker_failed")
        self.assertIsNone(failed["result"])
        self.assert_usage(self.assert_attempt(failed, 1, "failed"), 7)
        saved_failure = deepcopy(failed["attempts"][0])
        self.h.assert_no_repeat_charge(body, failed)
        self.assertEqual(marker.read_text().splitlines(), ["started"])
        self.h.stop()
        self.h.path_override = None
        self.h.start()
        self.assertEqual(self.h.get(pending["run_id"]), failed)
        self.h.assert_no_repeat_charge(body, failed)
        retry = {"definition_sha256": pending["definition_sha256"], "expected_attempt": 1}
        route = helper.BASE + "/" + pending["run_id"] + "/approve"
        self.assertEqual(self.h.call("POST", route, retry)[0], 200)
        completed = self.h.terminal(pending["run_id"], "succeeded", spent=2, attempts=2)
        self.assertEqual(completed["attempts"][0], saved_failure)
        self.assertEqual(completed["definition"], pending["definition"])
        self.assert_usage(self.assert_attempt(completed, 2, "succeeded"), 0)
        self.assertEqual(completed["attempts"][1]["manifest"]["resource_usage"]["subprocesses"][0]["worker_sha256"],
                         completed["result"]["calculation"]["worker_sha256"])
        self.assertEqual(completed["owner_budget"]["spent_units"], 2)
        status, duplicate = self.h.call("POST", route, retry)
        self.assertEqual(status, 200)
        self.assertEqual(duplicate, completed)
        self.h.assert_no_repeat_charge(body, completed)
        self.h.restart()
        self.assertEqual(self.h.get(pending["run_id"]), completed)
        self.assertEqual(self.h.get(pending["run_id"])["attempts"][0], saved_failure)
        self.record(completed)
        self.completed_cases.append("numerical_exit_seven_retention_restart_and_retry")


if __name__ == "__main__":
    unittest.main(verbosity=2)
