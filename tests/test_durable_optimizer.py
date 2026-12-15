"""Durable owner-approved optimizer recipes and constrained MCP readback."""
import asyncio
from copy import deepcopy
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import research_runs_http as http
from test_durable_order_cases import digest
from test_research_plan_mcp import client, ledger_contents
from test_research_run_tools import SERVER, connected, run_environment

ROOT = Path(__file__).resolve().parents[1]
CASES = [case["id"] for case in json.loads(
    (ROOT / "examples/research/portfolio-optimizer/protocol.synthetic.json").read_text())["cases"]]


class DurableOptimizer(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        http.ResearchRunsHttpTests.setUpClass()
        spec = importlib.util.spec_from_file_location("durable_optimizer_mcp", SERVER)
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
        for token in (self.h.token, self.h.agent_token):
            self.assertFalse(token in reply.model_dump_json(), "credential in MCP result")
        return reply.structuredContent

    async def test_eight_cases_approval_idempotency_and_restart(self):
        h = self.h
        h.start(agent_owner=http.OWNER)
        archived = []
        plans = [{"budget_units": 3, "candidates": [
            {"candidate_id": case, "fixture": f"optimizer_{case}_v1",
             "mechanism": "Measure simulated trading constraints after rounding",
             "falsifying_observation": "A simulated allocation breaches a fixed limit"}
            for case in CASES[start:start+3]]} for start in range(0, len(CASES), 3)]
        async with self.sdk() as session:
            before = ledger_contents(h.research)
            for plan in plans:
                reply = await self.checked(session, "plan_research", plan)
                self.assertEqual(reply["detail"]["eligible_candidate_ids"],
                                 [item["candidate_id"] for item in plan["candidates"]])
            self.assertEqual(ledger_contents(h.research), before)
            for case in CASES:
                body = h.definition(f"optimizer_{case}_v1", case)
                invalid = {**body, "budget_units": 2}
                self.assertTrue((await session.call_tool("submit_research", invalid)).isError)
                self.assertEqual(h.call("POST", http.BASE, invalid)[0], 400)
                draft = await self.checked(session, "submit_research", body)
                self.assertEqual(draft["status"], "awaiting_approval")
                self.assertEqual(draft["definition"]["optimizer_plan"]["scenario"]["id"], case)
                self.assertEqual((draft["budget"]["spent_units"], draft["attempts"]), (0, []))
                self.assertIsNone(draft["result"])
                run_id = draft["run_id"]
                self.assertEqual((await self.checked(session, "submit_research", body))["run_id"], run_id)
                path = f"{http.BASE}/{run_id}/approve"
                binding = {"definition_sha256": draft["definition_sha256"]}
                self.assertEqual(h.call("POST", path, binding, owner=http.OTHER)[0], 404)
                self.assertEqual(h.call("POST", path, binding, owner=None, token=h.agent_token)[0], 403)
                self.assertEqual(h.get(run_id)["status"], "awaiting_approval")
                h.approve(draft)
                final = await asyncio.to_thread(h.terminal, run_id, "succeeded" if case in {"gmv", "mvo"} else "blocked")
                observed = await self.checked(session, "get_run_status", {"run_id": run_id})
                self.assertEqual(observed["result"], final["result"])
                self.assertEqual(final["manifest"]["result_sha256"], digest(final["result"]))
                self.assertIs(final["result"]["result"] is None, case not in ("gmv", "mvo"))
                workers = final["manifest"]["resource_usage"]["subprocesses"]
                expected = [final["result"]["ledger"]["worker_sha256"]]
                if case != "infeasible":
                    expected.insert(0, final["result"]["worker_sha256"])
                self.assertEqual([row["worker_sha256"] for row in workers], expected)
                self.assertEqual(final["budget"]["spent_units"], 1)
                self.assertEqual(final["attempt_number"], 1)
                self.assertEqual(h.call("POST", path, {**binding, "expected_attempt": 1})[0], 409)
                self.assertEqual((await self.checked(session, "submit_research", body))["manifest_sha256"],
                                 final["manifest_sha256"])
                archived.append(final)
            for plan in plans:
                history = await self.checked(session, "plan_research", plan)
                self.assertEqual(history["detail"]["budget"]["spent_units"], len(CASES))
                self.assertFalse(history["detail"]["eligible_candidate_ids"])
        h.stop()
        h.start(without_python=True)
        before = ledger_contents(h.research)
        async with self.sdk() as session:
            for final in archived:
                actual = await self.checked(session, "get_run_status", {"run_id": final["run_id"]})
                for key in ("status", "result", "attempts", "manifest_sha256"):
                    self.assertEqual(actual[key], final[key])
        await self.read_as_role("researcher", archived[1]["run_id"], archived[1])
        settings = {**run_environment(f"http://127.0.0.1:{h.port}", h.agent_token),
                    "ALPHALAB_RESEARCH_HISTORY_TOOLS": "1"}
        refs = [{"run_id": item["run_id"], "attempt": 1} for item in archived]
        with TemporaryFile() as diagnostics:
            async with connected(settings, diagnostics) as history:
                for index in (1, 2):
                    pair = {"left": refs[0], "right": refs[index]}
                    result = await self.checked(history, "compare_factors", pair)
                    self.assertEqual(result["scope"], "synthetic_optimizer_comparison")
                    self.assertEqual(result["left"]["manifest_sha256"], archived[0]["manifest_sha256"])
                    if index == 1:
                        self.assertEqual(result["right_minus_left"], dict(cash_minor=-390, nav_minor=10,
                            rebalance_fees_minor=-10, rebalance_notional_minor=-1600))
                    else:
                        self.assertEqual(result["reason"], "allocation_unavailable")
                        self.assertEqual(result["right"]["reason"], "executed_turnover")
                        self.assertIsNone(result["right_minus_left"])
                    result["right_minus_left"] = {"nav_minor": 999999}
                    with self.assertRaises(ValueError):
                        self.adapter.load_local_adapter("portfolio_optimizer").compare(
                            result, archived[0], archived[index])
                same = {"left": refs[0], "right": refs[0]}
                self.assertTrue((await history.call_tool("compare_factors", same)).isError)
                self.assertEqual(h.call("POST", http.BASE + "/compare", pair, owner=http.OTHER)[0], 404)
        self.assertEqual(before, ledger_contents(h.research))

    async def read_as_role(self, role, identifier, original):
        if os.getenv("ALPHALAB_ORDER_APP_SERVER") == "1":
            from evidence_roles_stdio import host_read
            grants = json.loads((self.h.research / "research-evidence-readers.json").read_bytes())
            trace = await host_read(self, role, grants[role]["token"], identifier)
            self.assertEqual(trace["tools"], ["get_run_status" if role == "researcher" else "get_audit_evidence"])
            self.assertEqual(trace["model_turns"], 0)
            self.assertEqual(trace["manifest_sha256"], original["manifest_sha256"])

    async def test_failed_solver_launch_keeps_spent_invocation_without_allocation(self):
        h = self.h
        h.start(agent_owner=http.OWNER, without_python=True)
        draft = h.submit(h.definition("optimizer_gmv_v1", "no-python"))
        h.approve(draft)
        failed = h.terminal(draft["run_id"], "failed")
        self.assertEqual(failed["error"], "worker_failed")
        async with self.sdk() as session:
            read = await self.checked(session, "get_run_status", {"run_id": draft["run_id"]})
            self.assertEqual(read["budget"]["spent_units"], 1)
            self.assertIsNone(read["result"])
            self.assertIsNone(read["manifest"]["result_sha256"])

    async def test_solver_limits_are_charged_and_cannot_claim_another_stop_cause(self):
        import test_component_budget_enforcement as limits
        h = self.h
        mode, observed = limits.ComponentBudgetEnforcementTests.install_stand_in(self)
        h.start(agent_owner=http.OWNER)
        async with self.sdk() as session:
            for kind, other in (("cpu", "wall"), ("wall", "cpu")):
                mode.write_text(kind)
                draft = h.submit(h.definition("optimizer_mvo_v1", f"limit-{kind}"))
                h.approve(draft)
                original = await asyncio.to_thread(h.terminal, draft["run_id"], "failed")
                trace = json.loads(observed.read_bytes())
                self.assertEqual(trace["mode"], kind)
                self.assertNotEqual(limits.process_identity(trace["pid"]), trace["process_start"])
                read = await self.checked(session, "get_run_status", {"run_id": draft["run_id"]})
                self.assertEqual(read["error"], f"component_{kind}_limit")
                self.assertIsNone(read["result"])
                self.assertEqual(read["budget"]["spent_units"], 1)
                worker, = read["manifest"]["resource_usage"]["subprocesses"]
                if kind == "cpu":
                    self.assertGreaterEqual(worker["user_cpu_us"] + worker["system_cpu_us"], 5_000_000)
                else:
                    self.assertGreaterEqual(worker["wall_ns"], 15_000_000_000)
                changed = deepcopy(original)
                changed["error"] = changed["manifest"]["error"] = f"component_{other}_limit"
                changed["manifest_sha256"] = digest(changed["manifest"])
                for field in ("manifest", "manifest_sha256"):
                    changed["attempts"][0][field] = changed[field]
                with self.assertRaises(self.adapter.LoopbackError):
                    self.adapter.project_run_receipt(changed, None, draft["run_id"])

    async def test_rehashed_false_allocations_and_false_reviews(self):
        h = self.h
        h.start(agent_owner=http.OWNER)
        draft = h.submit(h.definition("optimizer_tight_turnover_v1", "verification"))
        h.approve(draft)
        original = await asyncio.to_thread(h.terminal, draft["run_id"], "blocked")
        project = self.adapter.project_run_receipt
        self.assertEqual(project(original, None, draft["run_id"])["result"], original["result"])
        for change in ("limit", "input", "runtime", "deployment", "cash", "turnover", "allocation",
                       "worker", "plan", "budget"):
            row = deepcopy(original)
            result = row["result"]
            if change == "limit":
                result["case"]["turnover_limit_bps"] = 9900
            elif change == "input":
                row["definition"]["inputs"]["documents"][-1]["content"] += " "
            elif change == "runtime":
                result["runtime"]["scipy"] = "unverified"
            elif change == "deployment":
                result["deployment_permitted"] = True
            elif change == "cash":
                result["simulated_fills"][-1]["cash_after_minor"] += 1
            elif change == "turnover":
                result["post_fee"]["gross_turnover"] = 0.7
            elif change == "allocation":
                result["result"] = result["post_fee"]
            elif change == "worker":
                row["manifest"]["resource_usage"]["subprocesses"][0]["worker_sha256"] = "0" * 64
            elif change == "plan":
                row["definition"]["recipe"]["manifest"]["transformation"]["wall_seconds"] = 100
            else:
                row["budget"]["spent_units"] = 0
            row["definition_sha256"] = digest(row["definition"])
            row["manifest"]["definition_sha256"] = row["definition_sha256"]
            row["manifest"]["result_sha256"] = digest(result)
            row["manifest_sha256"] = digest(row["manifest"])
            for key in ("result", "manifest", "manifest_sha256"):
                row["attempts"][0][key] = row[key]
            with self.assertRaises(self.adapter.LoopbackError, msg=change):
                project(row, None, draft["run_id"])

        binding = {key: original[key] for key in ("definition_sha256", "manifest_sha256")}
        body = {**binding, "reviewer_principal": http.OTHER, "attempt": 1}
        code, assigned = h.call("POST", http.BASE + "/" + draft["run_id"] + "/reviews", body)
        self.assertEqual(code, 201)
        review_id = assigned["review_id"]
        verify = "/v1/workspace/research/reviews/" + review_id + "/verify"
        reviewer = json.loads((h.root / "audit" / "auditor-grant.json").read_bytes())["token"]
        self.assertEqual(h.call("POST", verify, binding, owner=None, token=h.agent_token)[0], 403)
        code, reviewed = await asyncio.to_thread(h.call, "POST", verify, binding, owner=None, token=reviewer)
        self.assertEqual(code, 200)
        check = self.adapter.project_audit_receipt
        clean = check(reviewed, review_id, binding)
        self.assertEqual(clean["verdict"], "matched")
        self.assertEqual(clean["evidence"]["manifest"]["status"], "blocked")
        self.assertNotIn("result", clean["verification"]["metrics"]["verified_metrics"])
        self.assertIsNone(clean["evidence"]["result"]["result"])
        for change in ("method", "ledger", "allocation", "missing", "version"):
            bad = deepcopy(reviewed)
            metrics = bad["verification"]["metrics"]
            if change == "method":
                metrics["method"] = "independent_pit_oracle"
            elif change == "ledger":
                item = next(row for row in metrics["checks"] if row["id"] == "ledger")
                item["expected"]["fill_count"] = item["observed"]["fill_count"] = 10
            elif change == "allocation":
                metrics["verified_metrics"].append("result")
            elif change == "missing":
                metrics["checks"].pop()
            else:
                metrics["verifier_version"] = "research-audit-metrics-v3"
            bad["verification_sha256"] = digest(bad["verification"])
            with self.assertRaises(self.adapter.LoopbackError, msg=change):
                check(bad, review_id, binding)
        h.stop()
        h.start(without_python=True)
        self.assertEqual(h.call("POST", verify, binding, owner=None, token=reviewer), (200, reviewed))
        await self.read_as_role("reviewer", review_id, original)


if __name__ == "__main__":
    unittest.main()
