"""Linux-only resource accounting and cleanup for fixed synthetic subprocesses."""

import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
API = runpy.run_path(
    str(ROOT / "integrations/rdagent_baseline/compare.py"),
    run_name="component_process_usage_api",
)
CAPTURE = API["capture"]
ERROR = API["ComparisonError"]

WAITED_DESCENDANT = r"""
import json, os, time
descendant = os.fork()
if descendant == 0:
    start = time.process_time()
    while time.process_time() - start < 0.12:
        os.stat('/dev/null')
    os._exit(0)
_, status, used = os.wait4(descendant, 0)
assert os.waitstatus_to_exitcode(status) == 0
print(json.dumps({
    'descendant_user_cpu_us': round(used.ru_utime * 1_000_000),
    'descendant_system_cpu_us': round(used.ru_stime * 1_000_000),
}))
"""


@unittest.skipUnless(sys.platform == "linux" and hasattr(os, "wait4"), "Linux wait4 required")
class ComponentProcessUsageTests(unittest.TestCase):
    def capture(self, program, usage, **limits):
        """Track the real child without replacing wait4, clocks or resource values."""
        launch = subprocess.Popen
        children = []

        def tracked(*args, **kwargs):
            process = launch(*args, **kwargs)
            children.append(process)
            self.addCleanup(self.cleanup, process)
            return process

        before = time.monotonic_ns()
        try:
            with patch.dict(CAPTURE.__globals__, limits), patch.object(subprocess, "Popen", tracked):
                return CAPTURE([sys.executable, "-I", "-B", "-c", program], b"", "synthetic", usage)
        finally:
            self.assertEqual(len(children), 1)
            self.assert_usage(usage, time.monotonic_ns() - before)
            self.assertEqual(usage["exit_code"], children[0].returncode)
            # A terminated but unreaped child is not sufficient cleanup.
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)

    @staticmethod
    def cleanup(process):
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    def assert_usage(self, usage, elapsed_ns):
        self.assertEqual(
            set(usage), {"state", "exit_code", "wall_ns", "user_cpu_us", "system_cpu_us"},
        )
        for field in ("exit_code", "wall_ns", "user_cpu_us", "system_cpu_us"):
            self.assertIs(type(usage[field]), int, field)
        self.assertGreater(usage["wall_ns"], 0)
        self.assertLessEqual(usage["wall_ns"], elapsed_ns)
        self.assertGreaterEqual(usage["user_cpu_us"], 0)
        self.assertGreaterEqual(usage["system_cpu_us"], 0)

    def test_waited_descendant_cpu_is_included_in_the_parent_usage(self):
        usage = {}
        receipt = self.capture(WAITED_DESCENDANT, usage, TIMEOUT_SECONDS=5)
        self.assertEqual((usage["state"], usage["exit_code"]), ("exited", 0))
        descendant_cpu = receipt["descendant_user_cpu_us"] + receipt["descendant_system_cpu_us"]
        self.assertGreaterEqual(descendant_cpu, 100_000)
        # Separate channels ensure neither descendant user nor system CPU vanishes.
        for kind in ("user", "system"):
            self.assertGreaterEqual(usage[f"{kind}_cpu_us"], receipt[f"descendant_{kind}_cpu_us"])

    def test_timeout_kills_and_reaps_the_child_but_preserves_measurements(self):
        for pipes in ("", "os.close(1); os.close(2); "):
            with self.subTest(pipes=pipes):
                usage = {}
                with self.assertRaisesRegex(ERROR, "^synthetic_timed_out$"):
                    self.capture("import os, time; " + pipes + "time.sleep(30)", usage, TIMEOUT_SECONDS=0.2)
                self.assertEqual(usage["state"], "timed_out")
                self.assertLess(usage["exit_code"], 0)
                self.assertGreaterEqual(usage["wall_ns"], 200_000_000)

    def test_launch_failure_leaves_usage_unmeasured(self):
        usage = {}
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(FileNotFoundError):
            CAPTURE([str(Path(directory) / "absent")], b"", "synthetic", usage)
        self.assertEqual(usage, {"state": "launch_failed", "exit_code": None, "wall_ns": None,
                                 "user_cpu_us": None, "system_cpu_us": None})

    def test_output_limit_preserves_killed_or_already_exited_status(self):
        endings = (
            ("time.sleep(30)", {-signal.SIGKILL}),
            ("os._exit(7)", {-signal.SIGKILL, 7}),
        )
        for ending, possible_codes in endings:
            with self.subTest(ending=ending):
                usage = {}
                program = f"import os, time; os.write(1, b'x' * 4096); {ending}"
                with self.assertRaisesRegex(ERROR, "^synthetic_output_too_large$"):
                    self.capture(program, usage, MAX_OUTPUT=128, TIMEOUT_SECONDS=5)
                self.assertEqual(usage["state"], "output_limit")
                self.assertIn(usage["exit_code"], possible_codes)


if __name__ == "__main__":
    unittest.main()
