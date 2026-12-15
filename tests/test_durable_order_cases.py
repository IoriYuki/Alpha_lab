"""Owner-approved Qlib order cases, durable evidence and constrained MCP readback."""
import asyncio
from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import research_runs_http as http
from test_research_plan_mcp import client, ledger_contents
from test_research_run_tools import SERVER

CASES = {"reference": "filled", "zero_capacity": "rejected", "missing_ask": "unknown"}


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


class OrderRuns(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        http.ResearchRunsHttpTests.setUpClass()
        spec = importlib.util.spec_from_file_location("order_case_mcp", SERVER)
        cls.adapter = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.adapter
        spec.loader.exec_module(cls.adapter)

    def setUp(self):
        self.h = h = http.ResearchRunsHttpTests()
        h.setUp()
        self.addCleanup(h.tearDown)
        base = h.arguments
        h.arguments = lambda: base() + ["--audit-state", str(h.root / "audit"),
                                        "--audit-reviewer", http.OTHER, "--research-evidence-readers"]

    def sdk(self):
        return client(f"http://127.0.0.1:{self.h.port}", self.h.agent_token)

    async def checked(self, session, name, body):
        reply = await session.call_tool(name, body)
        self.assertFalse(reply.isError, name)
        raw = reply.model_dump_json()
        for secret in [self.h.token, self.h.agent_token]:
            self.assertFalse(secret in raw, "credential in MCP result")
        return reply.structuredContent

    async def test_plan_submit_approve_read_and_restart(self):
        h = self.h
        h.start(agent_owner=http.OWNER)
        comparison = json.loads(subprocess.check_output(
            [str(h.binary), "research-order-audit"], cwd=h.root, timeout=90))
        proposed = [{"candidate_id": case, "fixture": f"order_{case}_v1",
                     "mechanism": "Check the execution constraint", "falsifying_observation": "unexpected fill"}
                    for case in CASES]
        request = {"budget_units": 3, "candidates": proposed}
        archives = []
        async with self.sdk() as session:
            before = await self.checked(session, "plan_research", request)
            self.assertEqual(before["detail"]["eligible_candidate_ids"], list(CASES))
            for candidate, reference in zip(proposed, comparison["cases"], strict=True):
                case, fixture = candidate["candidate_id"], candidate["fixture"]
                body = h.definition(fixture, case)
                self.assertTrue((await session.call_tool("submit_research", {**body, "budget_units": 2})).isError)
                self.assertEqual(h.call("POST", http.BASE, {**body, "budget_units": 2})[0], 400)
                draft = await self.checked(session, "submit_research", body)
                self.assertEqual(draft["status"], "awaiting_approval")
                self.assertIsNone(draft["result"])
                self.assertEqual(len(draft["definition"]["order_plan"]["orders"]), 6)
                self.assertNotIn("content", draft["definition"]["inputs"])
                ident = draft["run_id"]
                run = h.get(ident)
                self.assertEqual(run["definition_sha256"], draft["definition_sha256"])
                path = f"{http.BASE}/{ident}"
                self.assertEqual(h.call(path=path, owner=http.OTHER)[0], 404)
                approve = {"definition_sha256": draft["definition_sha256"]}
                self.assertEqual(h.call("POST", path + "/approve", approve, owner=None, token=h.agent_token)[0], 403)
                h.approve(run)
                saved = await asyncio.to_thread(h.terminal, ident, "succeeded" if case == "reference" else "blocked")
                observation = await self.checked(session, "get_run_status", {"run_id": ident})
                self.assertEqual(observation["result"], saved["result"])
                self.assertEqual(observation["result"]["case"], reference)
                self.assertEqual(reference["orders"][3]["status"], CASES[case])
                self.assertEqual(observation["manifest_sha256"], saved["manifest_sha256"])
                self.assertEqual(saved["manifest"]["result_sha256"], digest(saved["result"]))
                worker, = saved["manifest"]["resource_usage"]["subprocesses"]
                self.assertEqual((worker["state"], worker["exit_code"]), ("exited", 0))
                self.assertEqual(worker["worker_sha256"], reference["ledger_proof"]["worker_sha256"])
                self.assertEqual((await self.checked(session, "submit_research", body))["run_id"], ident)
                self.assertEqual(h.call("POST", path + "/approve", {**approve, "expected_attempt": 1})[0], 409)
                self.assertEqual(h.call("POST", http.BASE + "/attempt-orders", {"run_id": ident, "attempt": 1})[0], 400)
                archives.append(saved)
            history = await self.checked(session, "plan_research", request)
            self.assertEqual(history["detail"]["budget"]["spent_units"], 3)
            self.assertFalse(history["detail"]["eligible_candidate_ids"])
        h.stop()
        h.start(without_python=True)
        initial = ledger_contents(h.research)
        async with self.sdk() as session:
            for archive in archives:
                observed = await self.checked(session, "get_run_status", {"run_id": archive["run_id"]})
                for field in ("manifest_sha256", "definition_sha256", "result", "attempts"):
                    self.assertEqual(observed[field], archive[field])
        if os.getenv("ALPHALAB_ORDER_APP_SERVER") == "1":
            from evidence_roles_stdio import host_read
            grants = json.loads((h.research / "research-evidence-readers.json").read_bytes())
            report = await host_read(self, "researcher", grants["researcher"]["token"], archives[-1]["run_id"])
            self.assertEqual(report["tools"], ["get_run_status"])
            self.assertEqual(report["model_turns"], 0)
            self.assertEqual(report["manifest_sha256"], archives[-1]["manifest_sha256"])
        self.assertEqual(ledger_contents(h.research), initial)

    async def test_separate_review_remains_readable_without_a_worker_and_rejects_forgery(self):
        h = self.h
        h.start(agent_owner=http.OWNER)
        draft = h.submit(h.definition("order_missing_ask_v1", "order-review"))
        h.approve(draft)
        run = h.terminal(draft["run_id"], "blocked")
        binding = {name: run[name] for name in ("definition_sha256", "manifest_sha256")}
        body = {**binding, "reviewer_principal": http.OTHER, "attempt": 1}
        code, assigned = h.call("POST", http.BASE + "/" + run["run_id"] + "/reviews", body)
        self.assertEqual(code, 201)
        ident = assigned["review_id"]
        verify = "/v1/workspace/research/reviews/" + ident + "/verify"
        reviewer = json.loads((h.root / "audit" / "auditor-grant.json").read_bytes())["token"]
        self.assertEqual(h.call("POST", verify, binding, owner=None, token=h.agent_token)[0], 403)
        code, reviewed = h.call("POST", verify, binding, owner=None, token=reviewer)
        self.assertEqual(code, 200)
        self.assertEqual(reviewed["verdict"], "matched")
        self.assertEqual(reviewed["evidence"]["manifest"]["status"], "blocked")
        check = self.adapter.project_audit_receipt
        self.assertEqual(check(reviewed, ident, binding)["verdict"], "matched")
        for change in ("method", "unknown_rate", "missing_check", "ledger", "digest", "version"):
            bad = deepcopy(reviewed)
            metrics = bad["verification"]["metrics"]
            if change == "method":
                metrics["method"] = "independent_pit_oracle"
            elif change == "unknown_rate":
                metrics["verified_metrics"].append("fully_known_fill_rate")
            elif change == "missing_check":
                metrics["checks"].pop()
            elif change == "ledger":
                row = next(i for i in metrics["checks"] if i["id"] == "ledger_proof")
                row["expected"]["fill_count"] = row["observed"]["fill_count"] = 4
            elif change == "version":
                metrics["verifier_version"] = "research-audit-metrics-v1"
            bad["verification_sha256"] = "0" * 64 if change == "digest" else digest(bad["verification"])
            with self.assertRaises(self.adapter.LoopbackError, msg=change):
                check(bad, ident, binding)
        h.stop()
        h.start(without_python=True)
        self.assertEqual(h.call("POST", verify, binding, owner=None, token=reviewer), (200, reviewed))
        self.assertEqual(h.get(run["run_id"]), run)
        if os.getenv("ALPHALAB_ORDER_APP_SERVER") == "1":
            from evidence_roles_stdio import host_read
            grants = json.loads((h.research / "research-evidence-readers.json").read_bytes())
            trace = await host_read(self, "reviewer", grants["reviewer"]["token"], ident)
            self.assertEqual(trace["tools"], ["get_audit_evidence"])
            self.assertEqual(trace["model_turns"], 0)
            self.assertEqual(trace["manifest_sha256"], run["manifest_sha256"])

    async def test_worker_unavailable_consumes_only_one_invocation_and_no_false_results(self):
        h = self.h
        h.start(agent_owner=http.OWNER, without_python=True)
        draft = h.submit(h.definition("order_reference_v1", "no-worker"))
        h.approve(draft)
        failed = h.terminal(draft["run_id"], "failed")
        self.assertEqual(failed["error"], "worker_failed")
        self.assertIsNone(failed["manifest"]["result_sha256"])
        self.assertEqual(h.call("POST", http.BASE + "/" + draft["run_id"] + "/approve",
                                {"definition_sha256": draft["definition_sha256"], "expected_attempt": 1})[0], 409)
        async with self.sdk() as session:
            result = await self.checked(session, "get_run_status", {"run_id": draft["run_id"]})
            self.assertIsNone(result["result"])
            self.assertEqual(result["budget"]["spent_units"], 1)
            self.assertEqual(result["attempt_number"], 1)

    async def test_projection_rejects_rehashed_false_evidence(self):
        h = self.h
        h.start(agent_owner=http.OWNER)
        draft = h.submit(h.definition("order_missing_ask_v1", "tamper-test"))
        h.approve(draft)
        original = h.terminal(draft["run_id"], "blocked")
        project = self.adapter.project_run_receipt
        self.assertIsNotNone(project(original, None, draft["run_id"])["result"])
        for change in ("quantity", "denominator", "unknown", "scenario", "protocol", "digest", "engine", "extra",
                       "worker", "budget", "status", "process_count"):
            row = deepcopy(original)
            case = row["result"]["case"]
            if change == "quantity":
                case["orders"][0]["quantity"] += 1
            elif change == "denominator":
                case["fully_known_fill_rate"] = {"numerator": 3, "denominator": 3}
            elif change == "unknown":
                case["orders"][3]["status"] = "rejected"
            elif change == "scenario":
                row["definition"]["recipe"]["manifest"]["transformation"]["scenario"]["id"] = "zero_capacity"
            elif change == "protocol":
                row["definition"]["inputs"]["documents"][-1]["content"] += " "
            elif change == "digest":
                case["orders"][0]["evidence_sha256"] = "0" * 64
            elif change == "engine":
                case["ledger_proof"]["engine_commit"] = "0" * 40
            elif change == "worker":
                row["manifest"]["resource_usage"]["subprocesses"][0]["worker_sha256"] = "0" * 64
            elif change == "process_count":
                row["manifest"]["resource_usage"]["subprocesses"] = []
            elif change == "budget":
                row["budget"]["spent_units"] = 0
            elif change == "status":
                row["status"] = "succeeded"
            else:
                case["orders"][0]["extra"] = "untrusted"
            row["definition_sha256"] = digest(row["definition"])
            row["manifest"]["definition_sha256"] = row["definition_sha256"]
            row["manifest"]["result_sha256"] = digest(row["result"])
            row["manifest_sha256"] = digest(row["manifest"])
            for key in ("result", "manifest", "manifest_sha256"):
                row["attempts"][0][key] = row[key]
            with self.assertRaises(self.adapter.LoopbackError, msg=change):
                project(row, None, draft["run_id"])


if __name__ == "__main__":
    unittest.main()
