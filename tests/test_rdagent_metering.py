"""Public CLI checks for opt-in RD-Agent component resource measurements.

Only the retained synthetic fixture and trusted local test executables are used.
Measurements prove that usage was observed, not that either arm is faster or a
full controlled discovery study ran. No model, data download, or state DB is used.

Run: python3 -I -B tests/test_rdagent_metering.py
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "integrations/rdagent_baseline/compare.py"
FIXTURE = ROOT / "examples/research/qlib/ic.synthetic.json"
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
ARM_FIELDS = {"state", "exit_code", "wall_ns", "user_cpu_us", "system_cpu_us"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class RdAgentMeteringTests(unittest.TestCase):
    def invoke(self, raw, binary=BINARY, *, measured=True):
        with tempfile.TemporaryDirectory(prefix="alphalab-metering-cwd-") as directory:
            work = Path(directory)
            sentinel = work / "preserved-state"
            sentinel.write_bytes(b"The comparison must not open or create a runtime database.")
            original = sentinel.read_bytes()
            command = [sys.executable, "-I", "-B", str(CLI), "--binary", str(binary)]
            if measured:
                command.append("--measure-resources")
            result = subprocess.run(command, cwd=work, input=raw, capture_output=True,
                                    timeout=65, check=False)
            self.assertEqual(sentinel.read_bytes(), original)
            self.assertEqual({path.name for path in work.iterdir()}, {sentinel.name})
            return result

    def assert_exited(self, usage, code):
        self.assertEqual(set(usage), ARM_FIELDS)
        self.assertEqual(usage["state"], "exited")
        self.assertIs(type(usage["exit_code"]), int)
        self.assertEqual(usage["exit_code"], code)
        for field in ("wall_ns", "user_cpu_us", "system_cpu_us"):
            self.assertIs(type(usage[field]), int, field)
            self.assertGreaterEqual(usage[field], 0, field)
        self.assertGreater(usage["wall_ns"], 0)

    def assert_not_started(self, usage):
        self.assertEqual(usage, {
            "state": "not_started", "exit_code": None, "wall_ns": None,
            "user_cpu_us": None, "system_cpu_us": None,
        })

    def measured_arms(self, receipt, raw):
        self.assertEqual(receipt["input_sha256"], digest(raw))
        arms = receipt["resource_usage"]["arms"]
        self.assertEqual(set(arms), {"baseline", "current"})
        return arms

    def trusted_failure_binary(self, work):
        """Record only test stdin/argv, then exit 7; never forge a research receipt."""
        observed = work / "current-started.json"
        binary = work / "trusted-current-exit-seven"
        binary.write_text(
            "#!" + sys.executable + "\n"
            "import hashlib, json, pathlib, sys\n"
            "raw = sys.stdin.buffer.read()\n"
            "pathlib.Path(" + repr(str(observed)) + ").write_text(json.dumps({"
            "'argv':sys.argv[1:],'input_sha256':hashlib.sha256(raw).hexdigest()}))\n"
            "raise SystemExit(7)\n",
            encoding="utf-8",
        )
        binary.chmod(0o700)
        return binary, observed

    def test_metered_success_pairs_usage_without_changing_default_receipt(self):
        raw = FIXTURE.read_bytes()
        measured = self.invoke(raw)
        self.assertEqual(measured.returncode, 0, measured.stderr)
        self.assertEqual(measured.stderr, b"")
        receipt = json.loads(measured.stdout)
        self.assertEqual(receipt["status"], "matched")
        arms = self.measured_arms(receipt, raw)
        self.assert_exited(arms["baseline"], 0)
        self.assert_exited(arms["current"], 0)
        for period in receipt["periods"]:
            for metric in ("pearson_ic", "rank_ic"):
                self.assertAlmostEqual(period[metric]["baseline"], period[metric]["current"], delta=1e-12)
        self.assertEqual(receipt["controlled_baseline_study"], "NOT_RUN")
        self.assertIs(receipt["full_rdagent_workflow_executed"], False)
        self.assertEqual(receipt["costs"], {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0})
        ordinary = self.invoke(raw, measured=False)
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        self.assertEqual(ordinary.stderr, b"")
        old_shape = json.loads(ordinary.stdout)
        self.assertNotIn("resource_usage", old_shape)
        self.assertEqual({key: value for key, value in receipt.items() if key != "resource_usage"}, old_shape)
        self.assertEqual(FIXTURE.read_bytes(), raw)

    def test_missing_row_retains_failed_baseline_usage_and_never_starts_current(self):
        panel = json.loads(FIXTURE.read_bytes())
        panel["observations"] = panel["observations"][:-1]
        raw = json.dumps(panel, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="alphalab-metering-not-started-") as directory:
            binary, marker = self.trusted_failure_binary(Path(directory))
            result = self.invoke(raw, binary)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stdout, b"")
            failure = json.loads(result.stderr)
            self.assertEqual(failure["error"], "incompatible_factor_coverage")
            arms = self.measured_arms(failure, raw)
            self.assert_exited(arms["baseline"], 2)
            self.assert_not_started(arms["current"])
            self.assertFalse(marker.exists(), "The current arm executed despite the baseline failure")

    def test_current_exit_seven_preserves_its_usage_and_completed_baseline(self):
        raw = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory(prefix="alphalab-metering-current-failure-") as directory:
            binary, marker = self.trusted_failure_binary(Path(directory))
            result = self.invoke(raw, binary)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stdout, b"")
            failure = json.loads(result.stderr)
            self.assertEqual(failure["error"], "current_execution_failed")
            arms = self.measured_arms(failure, raw)
            self.assert_exited(arms["baseline"], 0)
            self.assert_exited(arms["current"], 7)
            self.assertEqual(json.loads(marker.read_text()), {
                "argv": ["research-ic"], "input_sha256": digest(raw),
            })


if __name__ == "__main__":
    unittest.main(verbosity=2)
