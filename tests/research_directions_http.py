"""Isolated direction selection with a deterministic Codex substitute and real Rust workers."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import research_runs_http as http


BASE = "/v1/workspace/research/directions"
TASKS = "/v1/workspace/tasks"
REQUEST = {"idempotency_key": "focus-1", "focus": "排序和费用", "budget_units": 2}
FIXTURES = {"rank-signal": "pit_ic_v1", "fixed-lot": "portfolio_v1",
            "weighted-difference": "weighted_difference_v1"}
# Only this executable and python3 are on the child PATH. Never fall back to a host model.
EXEC = r'''
import json, os, pathlib, sys, time

if os.environ.get("TEST_DEVICE_LOGIN"):
    assert all(key not in os.environ for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN"))
    home = pathlib.Path(os.environ["CODEX_HOME"])
    assert home.parent == pathlib.Path(os.environ["HOME"]) and home.name.startswith(".alphalab-codex.")
    assert home.stat().st_mode & 0o777 == 0o700
    if sys.argv[1:] == ["login", "--device-auth"]:
        assert home == pathlib.Path.cwd()
        if os.environ["TEST_DEVICE_LOGIN"] == "denied":
            sys.exit(7)
        (home / "fixture-only").touch()
        sys.exit(0)
    assert sys.argv[1] == "app-server" and (home / "fixture-only").exists()
    (home / "read-requested").touch()

if sys.argv[1] == "app-server":
    marker = pathlib.Path("usage-mode")
    mode = marker.read_text() if marker.exists() else "19"
    sequence = ["initialize", "initialized", "account/rateLimits/read"]
    if mode in ("unauthorized", "refreshed", "refreshed-at-limit"):
        sequence.extend(["account/read", "account/rateLimits/read"])
    for method in sequence:
        request = json.loads(sys.stdin.readline())
        assert request["method"] == method
        if method == "initialize":
            print(json.dumps({"id": request["id"], "result": {}}), flush=True)
        elif method == "account/read":
            assert request["params"] == {"refreshToken": True}
            account = {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}
            print(json.dumps({"id": request["id"], "result": account}), flush=True)
        elif method == "account/rateLimits/read":
            assert request["params"] == {"excludeResetCreditDetails": True}
            if mode == "timeout":
                time.sleep(60)
            week = {"usedPercent": int(mode) if mode.isdigit() else 5,
                    "windowDurationMins": 10080,
                    "resetsAt": int(time.time()) + (-60 if mode == "expired" else 3600)}
            result = {"rateLimits": {"limitId": "codex", "primary": week}, "ordinaryUsageAllowed": True}
            payload = {"result": result}
            if mode == "unauthorized" or (mode.startswith("refreshed") and request["id"] == 2):
                payload = {"error": {"code": -32603, "message": "401 Unauthorized private fixture"}}
            elif mode == "refreshed-at-limit":
                week["usedPercent"] = 20
            elif mode == "forbidden":
                payload = {"error": {"code": -32603, "message": "403 Forbidden private fixture"}}
            elif mode == "throttled":
                payload = {"error": {"code": -32603, "message": "429 Too Many Requests private fixture"}}
            print(json.dumps({"id": request["id"], **payload}), flush=True)
    sys.exit(1 if mode == "abnormal-exit" else 0)

assert sys.argv[1] == "exec" and "--ephemeral" in sys.argv
pathlib.Path("text-exec").touch()
assert sys.argv[sys.argv.index("--sandbox") + 1] == "read-only"
assert 'approval_policy="never"' in sys.argv
prompt = sys.stdin.read().split("BEGIN_UNTRUSTED_TASK_JSON\n", 1)[1]
task = json.loads(prompt.split("\nEND_UNTRUSTED_TASK_JSON", 1)[0])
data = json.loads(task["context"])
assert data["research_validated"] is data["deployment_permitted"] is False
if task["role"] == "researcher":
    rows = [dict(candidate_id=item["candidate_id"], reason="合成验证",
                 mechanism=item["mechanism"], falsifying_observation=item["falsifying_observation"])
            for item in data["snapshot"]["catalog"] if item["action"] == "propose_submission"]
    if data["focus"] == "unknown":
        rows[0]["candidate_id"] = "not-in-catalog"
    elif data["focus"] == "extra":
        rows[0]["approve"] = True
    elif data["focus"] == "duplicate":
        rows[1] = rows[0]
    elif data["focus"] == "empty":
        rows = []
    output = json.dumps(rows, ensure_ascii=False)
else:
    assert task["role"] == "quant" and data["scope"] == "synthetic_direction_evidence_v1"
    output = data["run_id"] + " " + data["manifest_sha256"]
result = {"role": task["role"], "summary": "synthetic", "output": output,
          "limitations": ["deterministic CLI fixture only"]}
pathlib.Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(result))
for event in [{"type": "thread.started", "thread_id": "fixture-" + task["id"]},
              {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "fixture"}},
              {"type": "turn.completed"}]:
    print(json.dumps(event))
'''


class DirectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        http.ResearchRunsHttpTests.setUpClass()

    def setUp(self):
        self.h = h = http.ResearchRunsHttpTests()
        h.setUp()
        self.addCleanup(h.tearDown)
        tools = h.root / "bin"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        (tools / "codex").write_text(f"#!{sys.executable} -I\n" + EXEC)
        (tools / "codex").chmod(0o700)
        h.path_override = str(tools)
        h.agent_owner = http.OWNER

    def start(self):
        h = self.h
        args = h.arguments() + ["--enable-execution"]
        args[args.index("--cwd") + 1] = str(h.root)
        h.errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        h.process = subprocess.Popen(args, cwd=h.root, env=h.environment(),
                                     stdout=subprocess.PIPE, stderr=h.errors, text=True,
                                     start_new_session=True)
        self.assertTrue(select.select([h.process.stdout], [], [], 10)[0])
        ready = json.loads(h.process.stdout.readline())
        self.assertTrue(ready["execution_enabled"] and ready["synthetic_research_enabled"])
        h.host, port = ready["listening"].rsplit(":", 1)
        self.assertEqual(h.host, "127.0.0.1")
        h.port = int(port)
        h.token = (h.workspace / "workspace.key").read_text()
        h.agent_token = json.loads((h.research / "research-agent-grant.json").read_text())["token"]

    def request(self, path, data=None, status=200, **kwargs):
        code, result = self.h.call("GET" if data is None else "POST", path, data, **kwargs)
        self.assertEqual(code, status, result.get("error"))
        return result

    def create(self, body=REQUEST):
        task = self.request(BASE, body, 201)["task"]
        self.assertEqual(task["status"], "awaiting_approval")
        self.assertEqual(task["role"], "researcher")
        self.assertIsNone(self.request(BASE + "/" + task["id"])["directions"])
        return task

    def execute(self, task, expected="succeeded"):
        path = TASKS + "/" + task["id"]
        self.request(path + "/approve", {"definition_sha256": task["definition_sha256"]})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = self.request(path)["task"]
            if current["status"] not in ("queued", "running"):
                self.assertEqual(current["status"], expected, current["error"])
                return current
            time.sleep(0.05)
        self.fail("deterministic agent timed out")

    @staticmethod
    def selection(task, *ids):
        return {"artifact_sha256": task["artifact_sha256"], "candidate_ids": list(ids)}

    def check_mcp(self, receipt):
        # The real App Server is a separate transport check with a local, unused model provider.
        check = Path(__file__).with_name("codex_mcp_smoke.py")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(check), "--plan", "--reads-fixture",
             receipt["run_id"], str(receipt["attempt_number"])],
            env={"PATH": os.environ["PATH"], "TMPDIR": str(self.h.root),
                 "SYNTHETIC_RUN_URL": f"http://127.0.0.1:{self.h.port}",
                 "SYNTHETIC_RUN_TOKEN": self.h.agent_token},
            stdout=subprocess.PIPE, timeout=90, check=True)
        observed = json.loads(result.stdout)
        self.assertEqual(observed["planning_action"], "known_late_evidence_block")
        self.assertEqual(observed["reads"]["manifest_sha256"], receipt["manifest_sha256"])
        self.assertEqual(observed["reads"]["net_return"], receipt["result"]["result"]["net_return"])

    def test_disabled_owner_grants_and_origin(self):
        self.h.start()
        self.request(BASE, REQUEST, 401, token=None)
        self.request(BASE, REQUEST, 403, origin="https://untrusted.invalid")
        self.request(BASE, REQUEST, 403, token=self.h.agent_token, owner=None)
        for extra in ({"budget_units": 4}, {"focus": ""}, {"approve": True}):
            self.request(BASE, {**REQUEST, **extra}, 400)
        task = self.create()
        path = BASE + "/" + task["id"]
        endpoint = TASKS + "/" + task["id"]
        self.request(endpoint, status=404, owner=http.OTHER)
        self.request(path, status=404, owner=http.OTHER)
        self.request(path, status=403, token=self.h.agent_token, owner=None)
        self.request(endpoint + "/approve", {"definition_sha256": task["definition_sha256"]}, 503)
        self.request(path + "/select", self.selection(task, "rank-signal"), 409)
        self.request(BASE, {**REQUEST, "focus": "changed"}, 409)
        clone = {k: task[k] for k in ("title", "role", "instructions", "context")}
        other = self.request(TASKS, {**clone, "idempotency_key": "clone"}, 201)["task"]
        self.request(BASE + "/" + other["id"], status=404)

    def test_quota_official_device_helper_uses_distinct_profile_and_requires_terminal(self):
        root = self.h.root
        tools = root / "bin"
        for program in ("mktemp", "dirname"):
            (tools / program).symlink_to("/usr/bin/" + program)
        (root / "target/release").mkdir(parents=True)
        (root / "target/release/alpha-lab").symlink_to(self.h.binary)
        (root / "integrations").mkdir()
        helper = root / "integrations/reauthorize_codex.sh"
        helper.write_bytes((http.ROOT / "integrations/reauthorize_codex.sh").read_bytes())
        command = ["/bin/bash", str(helper)]
        original = root / "existing-profile"
        original.mkdir()
        env = dict(PATH=str(tools), HOME=str(root), CODEX_HOME=str(original), TEST_DEVICE_LOGIN="denied",
                   CODEX_API_KEY="fixture", OPENAI_API_KEY="fixture", CODEX_ACCESS_TOKEN="fixture")
        noninteractive = subprocess.run(command, env=env, capture_output=True, timeout=5)
        self.assertEqual(noninteractive.returncode, 2)
        self.assertFalse(list(root.glob(".alphalab-codex.*")))
        for mode, code in (("denied", 7), ("approved", 0)):
            master, slave = pty.openpty()
            try:
                result = subprocess.run(command, env=dict(env, TEST_DEVICE_LOGIN=mode), timeout=8,
                                        stdin=slave, stdout=slave, stderr=slave)
                self.assertEqual(result.returncode, code)
                if mode == "approved":
                    output = os.read(master, 4096).decode()
                    self.assertIn("below_weekly_limit", output)
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(len(list(root.glob(".alphalab-codex.*/read-requested"))), int(code == 0))
        self.assertEqual(list(original.iterdir()), [])
        self.assertFalse((root / "text-exec").exists())

    def test_quota_fail_closed_and_requires_fresh_approval(self):
        self.start()
        task = self.create()
        mode = self.h.root / "usage-mode"
        for sample, reason in (("20", "weekly_usage_limit"), ("96", "weekly_usage_limit"),
                               ("expired", "weekly_usage_unavailable"),
                               ("abnormal-exit", "weekly_usage_unavailable"),
                               ("timeout", "weekly_usage_timeout"),
                               ("forbidden", "weekly_usage_forbidden"),
                               ("throttled", "weekly_usage_throttled"),
                               ("refreshed-at-limit", "weekly_usage_limit"),
                               ("unauthorized", "weekly_usage_sign_in_required")):
            mode.write_text(sample)
            held = self.execute(task, "awaiting_approval")
            self.assertEqual(held["error"], reason)
            self.assertIsNone(held["artifact_sha256"])
            self.assertFalse((self.h.root / "text-exec").exists())
        mode.write_text("refreshed")
        self.h.stop()
        self.start()
        self.assertEqual(self.request(TASKS + "/" + task["id"])["task"], held)
        self.assertIsNone(self.execute(task)["error"])

    def test_optimization_selection_keeps_blocked_simulation_separate_from_allocation(self):
        self.start()
        preview = self.request(BASE + "/portfolio-optimization")["snapshot"]["catalog"]
        self.assertEqual([item["details"]["method"] for item in preview], ["gmv", "mvo", "gmv"])
        self.assertTrue(all(item["details"]["requires_owner_approval"] for item in preview))
        self.assertEqual(preview[-1]["details"]["turnover_limit_bps"], 7500)
        self.assertFalse((self.h.root / "text-exec").exists())
        body = {**REQUEST, "topic": "portfolio_optimization", "focus": "选出组合并检查调仓约束"}
        task = self.execute(self.create(body))
        path = BASE + "/" + task["id"]
        rows = self.request(path)["directions"]
        self.assertEqual([r["details"] for r in rows], [item["details"] for item in preview])
        choices = {"minimum-variance": "optimizer_gmv_v1", "mean-variance": "optimizer_mvo_v1",
                   "turnover-stress": "optimizer_tight_turnover_v1"}
        self.assertEqual({r["proposal"]["candidate_id"]: r["fixture"] for r in rows}, choices)
        self.request(BASE, {**body, "topic": "general"}, 409)
        self.request(path + "/select", self.selection(task, "zero-capacity"), 400)
        picks = self.selection(task, "mean-variance", "turnover-stress")
        selected = self.request(path + "/select", picks)
        self.assertEqual(selected["remaining_selection_units"], 0)
        self.assertEqual(selected, self.request(path + "/select", picks))
        self.request(path + "/select", self.selection(task, "minimum-variance"), 429)
        for row in selected["directions"]:
            if row["fixture"] == "optimizer_gmv_v1":
                self.assertIsNone(row["run_id"])
                continue
            run = self.h.get(row["run_id"])
            self.assertEqual(run["status"], "awaiting_approval")
            self.h.assert_run(run, spent=0, attempts=0)
            self.h.approve(run)
            blocked = row["fixture"] == "optimizer_tight_turnover_v1"
            saved = self.h.terminal(run["run_id"], "blocked" if blocked else "succeeded")
            summary = next(item["execution"] for item in self.request(path)["directions"]
                           if item["run_id"] == run["run_id"])
            self.assertEqual(summary["post_fee"], saved["result"]["post_fee"])
            self.assertEqual(summary["allocation_available"], not blocked)
            self.assertEqual(summary["manifest_sha256"], saved["manifest_sha256"])
            binding = {"run_id": run["run_id"], "manifest_sha256": saved["manifest_sha256"]}
            self.request(path + "/analysis", {**binding, "manifest_sha256": "0" * 64}, 409)
            quant = self.request(path + "/analysis", binding)["task"]
            self.assertEqual((quant["role"], quant["status"]), ("quant", "awaiting_approval"))
            evidence = json.loads(quant["context"])
            self.assertEqual(evidence["optimizer_evidence"], saved["result"])
            self.assertIs(evidence["order_submission_permitted"], False)
            if blocked:
                self.assertEqual(evidence["block"]["reason"], "executed_turnover")
                self.assertIsNone(evidence["portfolio"])
                self.assertGreater(evidence["optimizer_evidence"]["post_fee"]["gross_turnover"], .75)
            else:
                self.assertIsNone(evidence["block"])
                self.assertEqual(evidence["portfolio"]["rebalance_fees_minor"], 0)
            self.assertIn(binding["manifest_sha256"], self.execute(quant)["result"]["output"])
        again = self.execute(self.create({**body, "idempotency_key": "optimizer-repeat"}))
        remaining = self.request(BASE + "/" + again["id"])["directions"]
        self.assertEqual([row["fixture"] for row in remaining], ["optimizer_gmv_v1"])

    def test_order_constraints_bind_partial_run_to_quant(self):
        self.start()
        body = {**REQUEST, "topic": "order_constraints", "focus": "报价缺失与成交限制"}
        self.request(BASE, {**body, "topic": "unknown"}, 400)
        task = self.execute(self.create(body))
        self.request(BASE, REQUEST, 409)
        path = BASE + "/" + task["id"]
        selected = self.request(path + "/select", self.selection(task, "zero-capacity", "missing-ask"))
        self.assertEqual(len(selected["directions"]), 3)
        self.assertIsNone(selected["directions"][0]["run_id"])
        for row in selected["directions"][1:]:
            run = self.h.get(row["run_id"])
            self.assertEqual(run["status"], "awaiting_approval")
            self.h.approve(run)
            saved = self.h.terminal(run["run_id"], "blocked")
            payload = {"run_id": run["run_id"], "manifest_sha256": saved["manifest_sha256"]}
            quant = self.request(path + "/analysis", payload)["task"]
            context = json.loads(quant["context"])
            self.assertEqual(context["order_evidence"], saved["result"])
            case = context["order_evidence"]["case"]
            self.assertEqual(case["ledger_proof"]["fill_count"], 3)
            self.assertIsNone(case["fully_known_fill_rate"])
            self.assertEqual(case["orders"][3]["status"],
                             "unknown" if row["fixture"] == "order_missing_ask_v1" else "rejected")
            mode = self.h.root / "usage-mode"
            mode.write_text("20")
            self.assertEqual(self.execute(quant, "awaiting_approval")["error"], "weekly_usage_limit")
            mode.write_text("19")
            self.assertIn(payload["manifest_sha256"], self.execute(quant)["result"]["output"])
        next_task = self.execute(self.create({**body, "idempotency_key": "order-repeat"}))
        remaining = self.request(BASE + "/" + next_task["id"])["directions"]
        self.assertEqual([row["fixture"] for row in remaining], ["order_reference_v1"])

    def test_selection_approval_analysis_and_restart(self):
        self.start()
        draft = self.create()
        self.request(TASKS + "/" + draft["id"] + "/approve", {"definition_sha256": "0" * 64}, 409)
        task = self.execute(draft)
        path = BASE + "/" + task["id"]
        detail = self.request(path)
        self.assertEqual({r["proposal"]["candidate_id"]: r["fixture"] for r in detail["directions"]},
                         FIXTURES)
        self.assertEqual(detail["remaining_selection_units"], 2)
        self.assertTrue(all(r["run_id"] is None for r in detail["directions"]))
        select_path = path + "/select"
        payload = self.selection(task, "rank-signal", "fixed-lot")
        self.request(select_path, {**payload, "artifact_sha256": "0" * 64}, 409)
        self.request(select_path, payload, 403, token=self.h.agent_token, owner=None)
        self.request(select_path, payload, 404, owner=http.OTHER)
        for ids in ([], ["unknown"], ["rank-signal", "rank-signal"]):
            self.request(select_path, self.selection(task, *ids), 400)
        self.request(http.BASE, self.h.definition("pit_ic_v1", f'direction/{task["id"]}.rank-signal'),
                     400, token=self.h.agent_token, owner=None)
        with ThreadPoolExecutor(2) as pool:
            first, second = list(pool.map(lambda _: self.request(select_path, payload), range(2)))
        self.assertEqual(first["directions"], second["directions"])
        self.assertEqual(first["remaining_selection_units"], 0)
        self.request(select_path, self.selection(task, "weighted-difference"), 429)
        rows = {row["fixture"]: row for row in self.request(path)["directions"]}
        self.assertEqual(rows["weighted_difference_v1"]["action"], "insufficient_budget")
        for fixture, field, source in (("pit_ic_v1", "calculation", "calculation"),
                                       ("portfolio_v1", "portfolio", "result")):
            run = self.h.get(rows[fixture]["run_id"])
            self.h.assert_run(run, spent=0, attempts=0)
            self.assertEqual(run["status"], "awaiting_approval")
            self.assertEqual(run["budget"]["reserved_units"], 0)
            self.assertIn(task["artifact_sha256"], run["definition"]["question"])
            wrong = {"run_id": run["run_id"], "manifest_sha256": "0" * 64}
            self.request(path + "/analysis", wrong, 409)
            self.h.approve(run)
            receipt = self.h.terminal(run["run_id"], "succeeded")
            if fixture == "portfolio_v1" and os.environ.get("ALPHALAB_DIRECTIONS_APP_SERVER") == "1":
                self.check_mcp(receipt)
            self.request(path + "/analysis", wrong, 409)
            evidence = {"run_id": run["run_id"], "manifest_sha256": receipt["manifest_sha256"]}
            self.request(path + "/analysis", {**evidence, "run_id": "a" * 32}, 404)
            self.request(path + "/analysis", evidence, 403, token=self.h.agent_token, owner=None)
            quant = self.request(path + "/analysis", evidence)["task"]
            self.assertEqual(quant["status"], "awaiting_approval")
            self.assertEqual(quant["role"], "quant")
            context = json.loads(quant["context"])
            self.assertEqual(context[field], receipt["result"][source])
            self.assertEqual(context["result_sha256"], receipt["manifest"]["result_sha256"])
            self.assertIn(receipt["manifest_sha256"], self.execute(quant)["result"]["output"])
            self.assertEqual(self.request(path + "/analysis", evidence)["task"]["id"], quant["id"])
        self.h.stop()
        self.start()
        self.assertEqual(self.request(BASE, REQUEST, 201)["task"]["id"], task["id"])
        after = self.request(select_path, payload)
        self.assertEqual(after["owner_budget_snapshot"]["spent_units"], 2)
        self.assertEqual([r["run_id"] for r in after["directions"]],
                         [r["run_id"] for r in first["directions"]])

    def test_stale_history_rolls_back_whole_selection(self):
        self.start()
        task = self.execute(self.create())
        path = BASE + "/" + task["id"]
        self.h.submit(self.h.definition("portfolio_v1", "independent-draft"))
        self.request(path + "/select", self.selection(task, "rank-signal", "fixed-lot"), 409)
        rows = self.request(path)["directions"]
        self.assertTrue(all(row["run_id"] is None for row in rows))
        self.assertEqual(rows[0]["action"], "propose_submission")
        result = self.request(path + "/select", self.selection(task, "weighted-difference"))
        run = self.h.get(next(r["run_id"] for r in result["directions"] if r["run_id"]))
        self.h.approve(run)
        receipt = self.h.terminal(run["run_id"], "succeeded")
        self.assertTrue(receipt["result"]["calculation"]["periods"])
        next_task = self.execute(self.create({**REQUEST, "idempotency_key": "new-snapshot"}))
        eligible = self.request(BASE + "/" + next_task["id"])["directions"]
        self.assertEqual([r["fixture"] for r in eligible], ["pit_ic_v1"])

    def test_reject_malformed_proposals_and_allow_abstention(self):
        self.start()
        for focus in ("unknown", "extra", "duplicate", "empty"):
            task = self.execute(self.create({**REQUEST, "focus": focus, "idempotency_key": focus}))
            path = BASE + "/" + task["id"]
            if focus == "empty":
                self.assertEqual(self.request(path)["directions"], [])
                self.request(path + "/select", self.selection(task, "rank-signal"), 400)
            else:
                self.request(path, status=422)
                self.request(path + "/select", self.selection(task, "rank-signal"), 422)

    def test_budget_rollback_and_tampered_artifact(self):
        self.start()
        task = self.execute(self.create({**REQUEST, "budget_units": 1}))
        path = BASE + "/" + task["id"]
        payload = self.selection(task, "rank-signal", "fixed-lot")
        self.request(path + "/select", payload, 429)
        untouched = self.request(path)
        self.assertEqual(untouched["remaining_selection_units"], 1)
        self.assertTrue(all(row["run_id"] is None for row in untouched["directions"]))
        # Only damage the disposable test artifact.
        artifact = self.h.workspace / "artifacts" / task["id"] / "result.json"
        artifact.write_bytes(artifact.read_bytes() + b" ")
        self.request(path, status=503)
        self.request(path + "/select", self.selection(task, "rank-signal"), 503)

    def test_history_limit_preserves_prior_selection_only(self):
        self.start()
        task = self.execute(self.create())
        path = BASE + "/" + task["id"]
        payload = self.selection(task, "rank-signal")
        original = self.request(path + "/select", payload)["directions"][0]["run_id"]
        for i in range(64):
            self.h.submit(self.h.definition("pit_ic_late_v1", f"history-{i}"))
        snapshot = self.request(path)
        self.assertFalse(snapshot["history_complete"])
        self.assertIsNone(snapshot["owner_budget_snapshot"])
        self.assertEqual(snapshot["remaining_selection_units"], 0)
        retry = self.request(path + "/select", payload)
        self.assertEqual(retry["directions"][0]["run_id"], original)
        self.request(path + "/select", self.selection(task, "fixed-lot"), 409)
        self.request(BASE, {**REQUEST, "idempotency_key": "blocked"}, 409)


if __name__ == "__main__":
    unittest.main()
