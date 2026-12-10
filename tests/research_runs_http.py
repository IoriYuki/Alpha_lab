"""Isolated HTTP acceptance for durable synthetic research runs.

Run: python3 -I -B tests/research_runs_http.py
Select another built binary with ALPHALAB_TEST_BINARY=/absolute/alpha-lab.
The native text executor is never enabled. Every workspace, research database,
capability and CLI input used here belongs to a fresh temporary directory.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor


ROOT = Path(__file__).resolve().parents[1]
BASE = "/v1/workspace/research/runs"
OWNER = "research-http-owner"
OTHER = "research-http-other-owner"
TERMINAL = {"succeeded", "blocked", "failed", "interrupted"}


def file_snapshot(directory):
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.rglob("*") if path.is_file()
    }


class ResearchRunsHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
        if not cls.binary.is_absolute() or not cls.binary.is_file():
            raise RuntimeError("Build the release binary or set an existing absolute ALPHALAB_TEST_BINARY")
        help_result = subprocess.run([str(cls.binary), "workspace", "--help"], capture_output=True, timeout=10, check=False)
        if help_result.returncode or b"--research-state" not in help_result.stdout:
            raise RuntimeError("The selected binary does not implement workspace --research-state")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="alphalab-research-runs-http-")
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        self.research = self.root / "research"
        self.process = None
        self.errors = None
        self.token = None
        self.agent_token = None
        self.without_python = False
        self.path_override = None
        self.agent_owner = None

    def tearDown(self):
        self.stop()
        self.temporary.cleanup()

    def arguments(self, workspace=None, research=None):
        arguments = [str(self.binary), "workspace", "--directory", str(workspace or self.workspace),
                     "--cwd", str(ROOT), "--port", "0", "--research-state", str(research or self.research)]
        if self.agent_owner:
            arguments.extend(["--research-agent-owner", self.agent_owner])
        self.assertNotIn("--enable-execution", arguments)
        return arguments

    def environment(self):
        host_path = str(self.root / "no-python-or-other-executable") if self.without_python else os.environ.get("PATH", os.defpath)
        return {"PATH": self.path_override if self.path_override is not None else host_path}

    def start(self, *, without_python=None, agent_owner=None):
        self.assertIsNone(self.process)
        if without_python is not None:
            self.without_python = without_python
        if agent_owner is not None:
            self.agent_owner = agent_owner
        self.errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        self.process = subprocess.Popen(self.arguments(), cwd=self.root, env=self.environment(),
                                        stdout=subprocess.PIPE, stderr=self.errors, text=True,
                                        start_new_session=True)
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=10), "workspace readiness timed out")
        line = self.process.stdout.readline()
        if not line:
            self.errors.seek(0)
            self.fail("workspace did not start: " + self.errors.read()[-3000:])
        ready = json.loads(line)
        self.host, port = ready["listening"].rsplit(":", 1)
        self.port = int(port)
        self.assertEqual(self.host, "127.0.0.1")
        self.assertIs(ready["execution_enabled"], False)
        self.assertIs(ready["synthetic_research_enabled"], True)
        new_token = (self.workspace / "workspace.key").read_text(encoding="utf-8")
        if self.token is not None:
            self.assertTrue(new_token == self.token, "restart rotated the workspace capability")
        self.token = new_token
        if self.agent_owner:
            grant = json.loads((self.research / "research-agent-grant.json").read_text(encoding="utf-8"))
            self.assertEqual(grant["owner"], self.agent_owner)
            self.agent_token = grant["token"]
            self.assertTrue(self.agent_token != self.token, "agent and workspace capabilities must differ")

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGTERM)
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=5)
            self.process.stdout.close()
            self.process = None
        if self.errors is not None:
            self.errors.close()
            self.errors = None

    def restart(self):
        self.stop()
        self.start()

    def call(self, method="GET", path=BASE, payload=None, *, owner=OWNER, token="workspace", origin=None):
        headers = {}
        actual_token = self.token if token == "workspace" else token
        if actual_token is not None:
            headers["Authorization"] = "Bearer " + actual_token
        if owner is not None:
            headers["X-Alpha-User-Id"] = owner
        if origin is not None:
            headers["Origin"] = origin
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            for secret in [self.token, self.agent_token]:
                if secret:
                    self.assertFalse(secret in raw, "a fixture capability leaked into an HTTP response")
            return response.status, json.loads(raw)
        finally:
            connection.close()

    @staticmethod
    def definition(fixture, key):
        return {"idempotency_key":key, "question":"SYNTHETIC ONLY: evaluate the approved bundled fixture.",
                "fixture":fixture, "budget_units":1}

    def assert_run(self, run, *, spent=None, attempts=None):
        self.assertIsInstance(run["run_id"], str)
        self.assertIsInstance(run["definition"], dict)
        self.assertRegex(run["definition_sha256"], r"^[a-f0-9]{64}$")
        self.assertIs(run["research_validated"], False)
        self.assertIs(run["deployment_permitted"], False)
        self.assertIsInstance(run["attempts"], list)
        budget = run["budget"]
        for field in ("limit_units", "spent_units", "reserved_units"):
            self.assertIs(type(budget[field]), int)
            self.assertGreaterEqual(budget[field], 0)
        self.assertLessEqual(budget["spent_units"] + budget["reserved_units"], budget["limit_units"])
        if spent is not None:
            self.assertEqual(budget["spent_units"], spent)
        if attempts is not None:
            self.assertEqual(len(run["attempts"]), attempts)

    def submit(self, body, *, owner=OWNER, token="workspace"):
        status, run = self.call("POST", BASE, body, owner=owner, token=token)
        self.assertEqual(status, 201, run)
        self.assert_run(run)
        return run

    def get(self, run_id, *, owner=OWNER, token="workspace"):
        status, run = self.call(path=BASE + "/" + run_id, owner=owner, token=token)
        self.assertEqual(status, 200, run)
        self.assert_run(run)
        return run

    def approve(self, run, *, owner=OWNER, token="workspace"):
        status, updated = self.call("POST", BASE + "/" + run["run_id"] + "/approve",
                                    {"definition_sha256":run["definition_sha256"]}, owner=owner, token=token)
        self.assertEqual(status, 200, updated)
        self.assert_run(updated)
        return updated

    def terminal(self, run_id, expected, *, owner=OWNER, spent=1, attempts=1):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            run = self.get(run_id, owner=owner)
            if run["status"] in TERMINAL:
                self.assertEqual(run["status"], expected, run)
                self.assert_run(run, spent=spent, attempts=attempts)
                self.assertEqual(run["budget"]["reserved_units"], 0)
                self.assertEqual(run["attempt_number"], attempts)
                return run
            self.assertIn(run["status"], {"queued", "running"})
            time.sleep(0.05)
        self.fail("synthetic run did not reach a terminal state before the deadline")

    def reference_cli(self, fixture):
        directory = ROOT / "examples/research" / ("pit-ic" if fixture == "pit_ic_v1" else "portfolio")
        with tempfile.TemporaryDirectory(prefix="cli-reference-", dir=self.root) as temporary:
            working = Path(temporary)
            state = working / "state-must-not-open"
            state.write_bytes(b"SYNTHETIC research CLI state sentinel")
            command = [str(self.binary), "--state", str(state),
                       "research-pit-ic" if fixture == "pit_ic_v1" else "research-portfolio-replay"]
            rosters = ["roster"] if fixture == "pit_ic_v1" else ["roster1", "roster2", "roster3"]
            for name in rosters + ["scores", "prices" if fixture == "pit_ic_v1" else "quotes"]:
                target = working / (name + ".json")
                target.write_bytes((directory / (name + ".synthetic.json")).read_bytes())
                target.chmod(0o600)
                command.extend(["--roster" if name in rosters else "--" + name, str(target)])
            before = file_snapshot(working)
            process = subprocess.run(command, input=(directory / "query.synthetic.json").read_bytes(),
                                     capture_output=True, timeout=45, check=False, cwd=working,
                                     env={"PATH":os.environ.get("PATH", os.defpath)})
            self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(file_snapshot(working), before)
            result = json.loads(process.stdout)
            self.assertEqual(result["status"], "computed")
            return result

    def assert_no_repeat_charge(self, body, terminal):
        self.assertEqual(self.submit(body), terminal)
        self.assertEqual(self.approve(terminal), terminal)
        self.assertEqual(self.get(terminal["run_id"]), terminal)

    def test_pit_result_approval_owner_and_idempotency(self):
        self.start()
        body = self.definition("pit_ic_v1", "pit-single-charge")
        self.assertEqual(self.call("POST", BASE, body, token=None)[0], 401)
        self.assertEqual(self.call("POST", BASE, body, token="0" * 64)[0], 401)
        self.assertEqual(self.call("POST", BASE, body, owner=None)[0], 401)
        self.assertEqual(self.call("POST", BASE, body, origin="https://untrusted.invalid")[0], 403)
        run = self.submit(body)
        self.assertEqual(run["status"], "awaiting_approval")
        self.assert_run(run, spent=0, attempts=0)
        self.assertEqual(run["budget"]["reserved_units"], 0)
        self.assertEqual(self.submit(body), run)
        changed = dict(body, question="A different synthetic question with the same key.")
        self.assertEqual(self.call("POST", BASE, changed)[0], 409)
        self.assertEqual(self.call(path=BASE + "/" + run["run_id"], owner=OTHER)[0], 404)
        approval_path = BASE + "/" + run["run_id"] + "/approve"
        self.assertEqual(self.call("POST", approval_path, {"definition_sha256":run["definition_sha256"]}, owner=OTHER)[0], 404)
        self.assertEqual(self.call("POST", approval_path, {"definition_sha256":"0"*64})[0], 409)
        # Restart an unapproved task to prove it remains pending, not inferred complete.
        self.restart()
        self.assertEqual(self.get(run["run_id"]), run)
        approved = self.approve(run)
        self.assertIn(approved["status"], {"queued", "running", "succeeded"})
        completed = self.terminal(run["run_id"], "succeeded")
        self.assertEqual(completed["result"], self.reference_cli("pit_ic_v1"))
        period = completed["result"]["calculation"]["periods"][0]
        self.assertEqual(period["sample_size"], 3)
        self.assertAlmostEqual(period["pearson_ic"], (12.0 / 13.0) ** 0.5, places=12)
        self.assertAlmostEqual(period["rank_ic"], 1.0, places=12)
        self.assert_no_repeat_charge(body, completed)

    def test_portfolio_result_terminal_receipt_and_key_survive_actual_restart(self):
        self.start()
        body = self.definition("portfolio_v1", "portfolio-persistent")
        run = self.submit(body)
        self.approve(run)
        completed = self.terminal(run["run_id"], "succeeded")
        self.assertEqual(completed["result"], self.reference_cli("portfolio_v1"))
        self.assertEqual(completed["result"]["result"]["ending_cash_minor"], 2070)
        self.assertAlmostEqual(completed["result"]["result"]["net_return"], 0.035, places=12)
        self.assertAlmostEqual(completed["result"]["result"]["max_drawdown"], 0.105, places=12)
        self.assertEqual(completed["attempts"][0]["result"], completed["result"])
        self.assertEqual(completed["attempts"][0]["manifest_sha256"], completed["manifest_sha256"])
        self.restart()
        self.assertEqual(self.get(run["run_id"]), completed)
        self.assert_no_repeat_charge(body, completed)

    def test_late_fixture_is_retained_as_blocked_without_starting_python(self):
        self.start(without_python=True)
        body = self.definition("pit_ic_late_v1", "blocked-persistent")
        run = self.submit(body)
        self.approve(run)
        blocked = self.terminal(run["run_id"], "blocked")
        self.assertEqual(blocked["result"]["status"], "blocked")
        self.assertIsNone(blocked["result"]["calculation"])
        self.assertEqual(blocked["result"]["block"]["stage"], "score")
        self.assertEqual(blocked["attempts"][0]["result"], blocked["result"])
        self.assert_no_repeat_charge(body, blocked)
        self.restart()
        self.assert_no_repeat_charge(body, blocked)

    def test_worker_failure_is_retained_without_automatic_retry_or_refund(self):
        self.start(without_python=True)
        body = self.definition("pit_ic_v1", "failed-python-unavailable")
        run = self.submit(body)
        self.approve(run)
        failed = self.terminal(run["run_id"], "failed")
        self.assertEqual(failed["error"], "worker_failed")
        self.assertIsNone(failed["result"])
        self.assertEqual(failed["attempts"][0]["status"], "failed")
        self.assert_no_repeat_charge(body, failed)
        self.restart()
        self.assert_no_repeat_charge(body, failed)

    def test_owner_usage_matches_all_attempts_after_failure_retry_and_resubmission(self):
        self.start(without_python=True)
        body = dict(self.definition("pit_ic_v1", "usage-retry"), budget_units=2)
        retryable = self.submit(body)
        self.approve(retryable)
        failed = self.terminal(retryable["run_id"], "failed")

        late = self.submit(self.definition("pit_ic_late_v1", "usage-late"))
        self.approve(late)
        self.terminal(late["run_id"], "blocked")
        pending = self.submit(self.definition("pit_ic_v1", "usage-pending"))
        self.assert_run(pending, spent=0, attempts=0)

        self.stop()
        self.start(without_python=False)
        retry_path = BASE + "/" + retryable["run_id"] + "/approve"
        approval = {"definition_sha256": retryable["definition_sha256"], "expected_attempt": 1}
        status, _ = self.call("POST", retry_path, approval)
        self.assertEqual(status, 200)
        succeeded = self.terminal(retryable["run_id"], "succeeded", spent=2, attempts=2)
        self.assertEqual(succeeded["attempts"][0], failed["attempts"][0])
        self.assertEqual(self.submit(body), succeeded)

        self.restart()
        runs = [self.get(run["run_id"]) for run in (retryable, late, pending)]
        self.assertEqual([run["status"] for run in runs], ["succeeded", "blocked", "awaiting_approval"])
        self.assertEqual([a["status"] for run in runs for a in run["attempts"]],
                         ["failed", "succeeded", "blocked"])
        for run in runs:
            units = sum(a["manifest"]["work_units"] for a in run["attempts"])
            self.assertEqual(run["budget"]["spent_units"], units)
            self.assertEqual(run["budget"]["reserved_units"], 0)
        total = sum(run["budget"]["spent_units"] for run in runs)
        self.assertEqual(total, 3)
        self.assertTrue(all(run["owner_budget"]["spent_units"] == total for run in runs))
        self.assertTrue(all(run["owner_budget"]["reserved_units"] == 0 for run in runs))

    def test_concurrent_research_lock_and_foreign_state_are_refused(self):
        self.start()
        body = self.definition("pit_ic_v1", "lock-protected-pending")
        pending = self.submit(body)
        duplicate = subprocess.run(self.arguments(workspace=self.root / "second-workspace"),
                                   env=self.environment(), cwd=self.root, capture_output=True,
                                   timeout=10, check=False)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertNotIn(b'"listening"', duplicate.stdout)
        self.assertIsInstance(json.loads(duplicate.stderr)["error"], str)
        self.assertEqual(self.get(pending["run_id"]), pending)
        self.stop()
        old = self.root / "foreign-research"
        old.mkdir()
        with sqlite3.connect(old / "runs.sqlite3") as database:
            database.execute("CREATE TABLE synthetic_legacy(value TEXT NOT NULL)")
            database.execute("INSERT INTO synthetic_legacy VALUES('preserve this synthetic old row')")
        (old / "research-run-format.json").write_text('{"schema":"foreign-synthetic-fixture"}\n', encoding="utf-8")
        before = file_snapshot(old)
        rejected = subprocess.run(self.arguments(workspace=self.root / "third-workspace", research=old),
                                  env=self.environment(), cwd=self.root, capture_output=True,
                                  timeout=10, check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertNotIn(b'"listening"', rejected.stdout)
        self.assertIsInstance(json.loads(rejected.stderr)["error"], str)
        self.assertEqual(file_snapshot(old), before, "foreign state files were changed")

    def test_agent_grant_can_submit_and_read_its_owner_but_never_approve(self):
        agent_owner = "research-http-agent-owner"
        self.start(agent_owner=agent_owner)
        body = self.definition("pit_ic_v1", "agent-proposal-only")
        run = self.submit(body, owner=None, token=self.agent_token)
        self.assertEqual(run["status"], "awaiting_approval")
        self.assertEqual(self.get(run["run_id"], owner=None, token=self.agent_token), run)
        path = BASE + "/" + run["run_id"] + "/approve"
        self.assertEqual(self.call("POST", path, {"definition_sha256":run["definition_sha256"]},
                                   owner=None, token=self.agent_token)[0], 403)
        self.assertEqual(self.call(path=BASE + "/" + run["run_id"], owner=agent_owner,
                                   token=self.agent_token)[0], 403)
        other = self.submit(self.definition("pit_ic_v1", "other-owner-proposal"), owner=OTHER)
        self.assertEqual(self.call(path=BASE + "/" + other["run_id"], owner=None,
                                   token=self.agent_token)[0], 404)
        self.assertEqual(self.get(run["run_id"], owner=agent_owner), run)
        self.assert_run(self.get(run["run_id"], owner=agent_owner), spent=0, attempts=0)

    def install_delayed_worker(self):
        wrapper_directory = self.root / "delayed-python-path"
        wrapper_directory.mkdir()
        started = self.root / "delayed-python-started"
        release = self.root / "delayed-python-release"
        wrapper = wrapper_directory / "python3"
        # The wrapper never fabricates a calculation. It signals that the real
        # worker launch reached PATH lookup, then waits at most 15 seconds before
        # either being cleaned up or exec'ing the real installed interpreter.
        script = (
            "#!/bin/sh\n"
            "printf '%s\\n' \"$$\" > " + shlex.quote(str(started)) + "\n"
            "alpha_fixture_waits=0\n"
            "while [ ! -e " + shlex.quote(str(release)) + " ]; do\n"
            "  alpha_fixture_waits=$((alpha_fixture_waits + 1))\n"
            "  if [ \"$alpha_fixture_waits\" -ge 150 ]; then exit 124; fi\n"
            "  /bin/sleep 0.1\n"
            "done\n"
            "exec " + shlex.quote(sys.executable) + " \"$@\"\n"
        )
        wrapper.write_text(script, encoding="utf-8")
        wrapper.chmod(0o700)
        self.path_override = str(wrapper_directory)
        return started, release

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_RUN_BINARY"), "requires an actual older release")
    def test_upgrade_releases_old_queued_reservation_without_starting_its_worker(self):
        current = self.binary
        self.binary = Path(os.environ["ALPHALAB_PRIOR_RUN_BINARY"])
        self.assertNotEqual(hashlib.sha256(self.binary.read_bytes()).digest(), hashlib.sha256(current.read_bytes()).digest())
        started, release = self.install_delayed_worker()
        worker_group = None
        try:
            self.start()
            first = self.submit(self.definition("pit_ic_v1", "old-running"))
            self.approve(first)
            deadline = time.monotonic() + 10
            while not (started.exists() and started.stat().st_size):
                self.assertLess(time.monotonic(), deadline, "old worker did not start")
                time.sleep(0.02)
            worker_group = os.getpgid(int(started.read_text()))
            self.assertNotEqual(worker_group, os.getpgrp())
            queued = self.submit(self.definition("pit_ic_v1", "old-queued"))
            pending = self.approve(queued)
            self.assertEqual((pending["status"], pending["budget"]["reserved_units"]), ("queued", 1))
            draft = self.submit(self.definition("portfolio_v1", "old-draft"))
            self.stop()
        finally:
            if worker_group is not None:
                try:
                    os.killpg(worker_group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            release.touch()
            self.path_override = None
            self.binary = current
        self.start(without_python=True)
        self.terminal(first["run_id"], "interrupted", spent=1)
        failed = self.terminal(queued["run_id"], "failed", spent=0)
        self.assertEqual(failed["error"], "worker_build_mismatch")
        self.assertIsNone(failed["attempts"][0]["started_at"])
        self.assertEqual(failed["budget"]["reserved_units"], 0)
        self.assertEqual(failed["definition"], queued["definition"])
        for run, expected in ((draft, {}), (failed, {"expected_attempt": 1})):
            status, response = self.call("POST", BASE + "/" + run["run_id"] + "/approve",
                                         {"definition_sha256": run["definition_sha256"], **expected})
            self.assertEqual((status, response["error"]), (409, "version_conflict"))
        self.assert_run(self.get(draft["run_id"]), spent=0, attempts=0)

    def test_hard_shutdown_while_running_preserves_interruption_and_retry_cas(self):
        started, release = self.install_delayed_worker()
        worker_group = None

        def stop_owned_worker_group():
            nonlocal worker_group
            if worker_group is not None:
                self.assertNotEqual(worker_group, os.getpgrp())
                try:
                    os.killpg(worker_group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                worker_group = None

        try:
            self.start()
            body = dict(self.definition("pit_ic_v1", "hard-interruption-retry-cas"), budget_units=3)
            run = self.submit(body)
            original_definition = run["definition"]
            self.approve(run)
            deadline = time.monotonic() + 10
            running = None
            while time.monotonic() < deadline:
                current = self.get(run["run_id"])
                if current["status"] == "running" and started.exists() and started.stat().st_size:
                    worker_pid = int(started.read_text(encoding="utf-8").strip())
                    worker_group = os.getpgid(worker_pid)
                    running = current
                    break
                self.assertNotIn(current["status"], TERMINAL)
                time.sleep(0.02)
            self.assertIsNotNone(running, "did not observe a real delayed worker while running")
            self.assert_run(running, spent=1, attempts=0)
            self.assertEqual(running["active_attempt"]["attempt"], 1)
            self.assertEqual(running["budget"]["reserved_units"], 0)
            # Abrupt host-only SIGKILL, not a graceful HTTP cancellation or a
            # direct database edit. Clean up only the worker group observed above.
            self.process.kill()
            self.assertEqual(self.process.wait(timeout=5), -signal.SIGKILL)
            stop_owned_worker_group()
            self.stop()
            self.path_override = None
            self.without_python = False
            self.start()
            interrupted = self.terminal(run["run_id"], "interrupted")
            self.assertEqual(interrupted["error"], "service_restarted")
            self.assertIsNone(interrupted["active_attempt"])
            prior = interrupted["attempts"][0]
            self.assertEqual(prior["spent_units"], 1)
            self.assertEqual(prior["manifest"]["status"], "interrupted")
            self.assertEqual(prior["manifest"]["error"], "service_restarted")
            self.assertEqual(prior["manifest"]["attempt"], 1)
            self.assertEqual(self.approve(interrupted), interrupted)
            self.assertEqual(self.submit(body), interrupted)
            barrier = threading.Barrier(2)
            retry = {"definition_sha256":run["definition_sha256"], "expected_attempt":1}

            def retry_once():
                barrier.wait(timeout=5)
                return self.call("POST", BASE + "/" + run["run_id"] + "/approve", retry)

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(retry_once) for _ in range(2)]
                replies = [future.result(timeout=15) for future in futures]
            self.assertEqual([status for status, _ in replies], [200, 200])
            for _, reply in replies:
                self.assertEqual(reply["run_id"], run["run_id"])
            completed = self.terminal(run["run_id"], "succeeded", spent=2, attempts=2)
            self.assertEqual(completed["definition"], original_definition)
            self.assertEqual(completed["definition_sha256"], run["definition_sha256"])
            self.assertEqual(completed["attempts"][0], prior)
            self.assertEqual(completed["result"], self.reference_cli("pit_ic_v1"))
            status, repeated = self.call("POST", BASE + "/" + run["run_id"] + "/approve", retry)
            self.assertEqual(status, 200)
            self.assertEqual(repeated, completed)
            self.assert_no_repeat_charge(body, completed)
        finally:
            stop_owned_worker_group()
            release.write_text("release\n", encoding="utf-8")
            self.path_override = None


if __name__ == "__main__":
    unittest.main(verbosity=2)
