"""Read cancelled and interrupted portfolio attempts created by an older build."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("archive_transition_http", ROOT / "tests/research_runs_http.py")
http = importlib.util.module_from_spec(spec)
spec.loader.exec_module(http)


@unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_RUN_BINARY"), "select a real prior executable")
class ArchivedOrderTransitionTests(unittest.TestCase):
    def test_old_queued_cancellation_and_service_interruption_keep_unknown_orders(self):
        class CancellationFixture(http.ResearchRunsHttpTests):
            def arguments(self, workspace=None, research=None):
                return super().arguments(workspace, research) + ["--research-cancel-owner", http.OWNER]

        current = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab"))
        previous = Path(os.environ["ALPHALAB_PRIOR_RUN_BINARY"])
        self.assertNotEqual(previous.read_bytes(), current.read_bytes())
        host = CancellationFixture()
        host.setUp()
        self.addCleanup(host.tearDown)
        host.binary = previous
        started, release = host.install_delayed_worker()
        host.start(agent_owner=http.OWNER)
        run = host.submit(host.definition("portfolio_v1", "old-interrupted-portfolio"))
        host.approve(run)
        deadline = time.monotonic() + 10
        while not started.is_file() or not started.stat().st_size:
            self.assertLess(time.monotonic(), deadline, "old portfolio worker did not start")
            time.sleep(0.02)
        worker_group = os.getpgid(int(started.read_text()))
        self.assertNotIn(worker_group, (os.getpgrp(), host.process.pid))
        try:
            queued = host.submit(host.definition("portfolio_v1", "old-cancelled-portfolio"))
            self.assertEqual(host.approve(queued)["status"], "queued")
            token = json.loads((host.research / "research-cancel-grant.json").read_bytes())["token"]
            response, cancelled = host.call(
                "POST", f"{http.BASE}/{queued['run_id']}/cancel",
                {"expected_attempt": 1, "definition_sha256": queued["definition_sha256"]},
                owner=None, token=token,
            )
            self.assertEqual(response, 200)
            self.assertEqual(cancelled["execution_state"], "never_started")
            host.process.kill()
            self.assertEqual(host.process.wait(timeout=5), -signal.SIGKILL)
        finally:
            try:
                os.killpg(worker_group, signal.SIGKILL)
            except ProcessLookupError:
                pass
            release.touch()
            host.stop()

        host.path_override = None
        host.start(without_python=True)
        interrupted = host.terminal(run["run_id"], "interrupted")
        cancelled = host.get(queued["run_id"])
        selected = [(interrupted, "service_restarted", 1), (cancelled, "owner_cancelled", 0)]
        for original, reason, work in selected:
            attempt = original["attempts"][0]
            self.assertEqual(attempt["spent_units"], work)
            self.assertEqual(attempt["manifest"]["error"], reason)
            self.assertIsNone(attempt["result"])
        host.stop()

        host.binary = current
        host.start(without_python=True)
        before = http.file_snapshot(host.research)
        for original, reason, _ in selected:
            request = {"run_id": original["run_id"], "attempt": 1}
            code, report = host.call("POST", http.BASE + "/attempt-orders", request,
                                     owner=None, token=host.agent_token)
            self.assertEqual(code, 200, report)
            prior = original["attempts"][0]
            self.assertEqual(report["manifest_sha256"], prior["manifest_sha256"])
            self.assertEqual(report["approval_sha256"], prior["manifest"]["approval_sha256"])
            self.assertEqual(report["attempt_status"], prior["status"])
            self.assertEqual(report["error"], reason)
            self.assertEqual(report["coverage"], "no_archived_result")
            self.assertEqual(report["orders"], [])
            for key in ("result_sha256", "archived_fill_count", "predeclared_intent_count", "unreached_count",
                        "fully_known_fill_rate", "ledger", "block"):
                self.assertIsNone(report[key])
        self.assertEqual(http.file_snapshot(host.research), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
