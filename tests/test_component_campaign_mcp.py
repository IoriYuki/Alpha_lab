"""Tests for campaign-only submission, read receipts and effective grants."""

import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("component_fixtures", Path(__file__).with_name("test_component_study_mcp.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
transport = fixtures.transport
comparison = fixtures.projection
TOKEN = fixtures.TOKEN
KEY = "component-campaign-fixture"
CPU, WALL = 5_000_000, 15_000_000_000


def campaign_report():
    blank = {"status": "not_submitted", **dict.fromkeys((
        "run_id", "definition_sha256", "manifest_sha256", "result_sha256", "cancellation_sha256",
        "attempt", "work_units", "allocated_cpu_us", "allocated_wall_ns", "spent_cpu_us", "spent_wall_ns",
    ))}
    idle = {"status": "ready", "next_round": 1, "can_submit_next": True,
            "spent_cpu_us": 0, "spent_wall_ns": 0, "remaining_cpu_us": CPU, "remaining_wall_ns": WALL,
            "rounds": [{**blank, "round": index} for index in range(1, 4)]}
    baseline = copy.deepcopy(idle)
    baseline.update(next_round=2, spent_cpu_us=1000, spent_wall_ns=4000,
                    remaining_cpu_us=CPU - 1000, remaining_wall_ns=WALL - 4000)
    baseline["rounds"][0].update(
        status="failed", run_id="a" * 32, definition_sha256="b" * 64, manifest_sha256="c" * 64,
        attempt=1, work_units=1, allocated_cpu_us=CPU, allocated_wall_ns=WALL, spent_cpu_us=1000, spent_wall_ns=4000,
    )
    return {"schema_version": 1, "scope": "synthetic_ic_component_campaign",
            "policy_version": "fixed-ic-component-campaign-v1", "campaign_key": KEY, "campaign_sha256": "d" * 64,
            "limits": {"cpu_us": CPU, "wall_ns": WALL, "max_rounds_per_arm": 3},
            "arms": {"baseline": baseline, "current": idle}, "read_only": True, "synthetic_only": True,
            "research_validated": False, "deployment_permitted": False}


class CampaignProjectionTests(unittest.TestCase):
    def test_pair_grants_are_exclusive_to_bound_v3_rounds(self):
        legacy = fixtures.completed_report()
        v2 = {**legacy, "policy_version": comparison.REPORT_V2, "worker_limits": fixtures.CAPS}
        v3 = copy.deepcopy(v2)
        v3.update(policy_version=comparison.REPORT_V3, study_key=KEY + ".r2",
                  campaign={"schema_version": 1, "scope": "synthetic_ic_component_campaign_pair",
                            "campaign_key": KEY, "campaign_sha256": "e" * 64, "round": 2})
        for index, arm in enumerate(v3["arms"].values(), 1):
            arm["allocated_grant"] = {"cpu_us": CPU - index, "wall_ns": WALL - 10}
        self.assertEqual(comparison.project_report(legacy["study_key"], legacy), legacy)
        self.assertEqual(comparison.project_report(v2["study_key"], v2), v2)
        self.assertEqual(comparison.project_report(v3["study_key"], v3), v3)
        rejected_evidence = copy.deepcopy(v3)
        rejected_evidence.update(status="incomplete", reason="arms_incomplete", periods=None)
        arm = rejected_evidence["arms"]["baseline"]
        arm.update(status="failed", reason="campaign_evidence_mismatch", result_sha256=None,
                   engine_commit=None, worker_sha256=None, periods=None, resource_usage=None)
        arm["budget"]["spent_units"] = 0
        rejected_evidence["budget"]["spent_units"] = 1
        self.assertEqual(comparison.project_report(v3["study_key"], rejected_evidence), rejected_evidence)
        arm["budget"]["spent_units"] = 1
        rejected_evidence["budget"]["spent_units"] = 2
        with self.assertRaises(ValueError):
            comparison.project_report(v3["study_key"], rejected_evidence)
        old = copy.deepcopy(v2)
        old["arms"]["baseline"]["reason"] = "campaign_evidence_mismatch"
        with self.assertRaises(ValueError):
            comparison.project_report(v2["study_key"], old)
        for change in ("wrong_pair", "missing_grant", "excess_grant", "old_version", "limit_mismatch"):
            bad = copy.deepcopy(v3)
            arm = bad["arms"]["baseline"]
            if change == "wrong_pair":
                bad["campaign"]["round"] = 3
            elif change == "missing_grant":
                arm["allocated_grant"] = None
            elif change == "excess_grant":
                arm["allocated_grant"]["cpu_us"] = CPU + 1
            elif change == "old_version":
                bad["policy_version"] = comparison.REPORT_V2
            elif change == "limit_mismatch":
                bad.update(status="incomplete", reason="arms_incomplete", periods=None)
                arm.update(status="failed", reason="component_cpu_limit", result_sha256=None,
                           engine_commit=None, worker_sha256=None, periods=None)
                arm["resource_usage"]["total_cpu_us"] = 1
            with self.subTest(change=change), self.assertRaises(ValueError):
                comparison.project_report(v3["study_key"], bad)

    def test_run_projection_enforces_the_frozen_grant_on_current_attempt(self):
        definition = fixtures.definition(comparison.PLAN_V2)
        binding = {"schema_version": 1, "scope": "synthetic_ic_campaign_allocation",
                   "campaign_key": KEY, "campaign_sha256": "a" * 64, "study_instance_sha256": "d" * 64,
                   "arm": "current", "round": 2, "cpu_limit_us": CPU, "wall_limit_ns": WALL, "max_rounds": 3,
                   "prior_spent_cpu_us": CPU - 2000, "prior_spent_wall_ns": WALL - 5000,
                   "allocated_cpu_us": 2000, "allocated_wall_ns": 5000, "prior_evidence_sha256": "b" * 64}
        definition.execution_admission["component_campaign"] = binding
        self.assertEqual(comparison.project_definition(definition)["execution_admission"]["component_campaign"], binding)
        child = {"sequence": 1, "worker_sha256": "b" * 64, "state": "exited", "exit_code": 0,
                 "wall_ns": 4000, "user_cpu_us": 1998, "system_cpu_us": 1}
        usage = {"method": "linux_rusage_thread_wait4", "subprocesses": [child]}
        manifest = {"status": "succeeded", "error": None, "work_units": 1, "started_at": 1,
                    "result_sha256": "c" * 64, "resource_usage": usage}
        comparison.check_attempt_evidence(definition, manifest)
        child["user_cpu_us"] += 1
        with self.assertRaises(ValueError):
            comparison.check_attempt_evidence(definition, manifest)
        manifest.update(status="failed", error="component_cpu_limit", result_sha256=None)
        comparison.check_attempt_evidence(definition, manifest)
        child["user_cpu_us"] -= 1
        with self.assertRaises(ValueError):
            comparison.check_attempt_evidence(definition, manifest)
        unstarted = {"status": "failed", "error": "campaign_evidence_mismatch", "work_units": 0,
                     "started_at": None, "result_sha256": None}
        comparison.check_attempt_evidence(definition, unstarted)
        for changes in ({"started_at": 1}, {"work_units": 1}, {"result_sha256": "c" * 64},
                        {"resource_usage": usage}):
            with self.assertRaises(ValueError):
                comparison.check_attempt_evidence(definition, {**unstarted, **changes})
        with self.assertRaises(ValueError):
            comparison.check_attempt_evidence(fixtures.definition(comparison.PLAN_V2), unstarted)
        binding["allocated_cpu_us"] += 1
        with self.assertRaises(ValueError):
            comparison.project_definition(definition)


class CampaignWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_campaign_mcp_rejects_forged_reports_and_inputs(self):
        good = campaign_report()
        forged = []
        for change in ("totals", "missing_run", "alloc", "owner", "round", "input_key"):
            value = copy.deepcopy(good)
            baseline = value["arms"]["baseline"]
            if change == "totals":
                baseline["remaining_wall_ns"] = WALL
            elif change == "missing_run":
                baseline["rounds"][0]["run_id"] = None
            elif change == "alloc":
                baseline["rounds"][0]["allocated_cpu_us"] -= 1
            elif change == "owner":
                value["owner"] = TOKEN
            elif change == "round":
                baseline["rounds"][1]["round"] = 3
            elif change == "input_key":
                value["campaign_key"] = "another-campaign"
            forged.append(value)
        responses = iter([good, *forged])
        with transport.endpoint(lambda *_: (200, next(responses))) as (origin, calls):
            settings = {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN}
            with transport.TemporaryFile() as diagnostics:
                async with transport.connected(settings, diagnostics) as session:
                    self.assertNotIn("get_component_campaign", {tool.name for tool in (await session.list_tools()).tools})
                settings["ALPHALAB_COMPONENT_STUDY_TOOLS"] = "1"
                async with transport.connected(settings, diagnostics) as session:
                    tool = next(tool for tool in (await session.list_tools()).tools if tool.name == "get_component_campaign")
                    self.assertIs(tool.annotations.readOnlyHint, True)
                    self.assertIs(tool.inputSchema["additionalProperties"], False)
                    for arguments in ({"campaign_key": KEY, "owner": TOKEN}, {"campaign_key": 1},
                                      {"campaign_key": "X" * 101}, {"campaign_key": "invalid/path"}):
                        self.assertTrue((await session.call_tool(tool.name, arguments)).isError)
                    self.assertEqual(calls, [])
                    result = await session.call_tool(tool.name, {"campaign_key": KEY})
                    self.assertEqual(result.structuredContent, good)
                    for _ in forged:
                        result = await session.call_tool(tool.name, {"campaign_key": KEY})
                        self.assertTrue(result.isError)
                        self.assertNotIn(TOKEN, result.model_dump_json())
            for method, path, headers, body in calls:
                self.assertEqual((method, path, body), ("POST", "/v1/workspace/research/runs/component-campaign",
                                                       {"campaign_key": KEY}))
                self.assertNotIn("x-alpha-user-id", headers)

    async def test_submit_omits_campaign_for_legacy_and_requires_explicit_canonical_opt_in(self):
        body = {"idempotency_key": KEY + ".r2.ic_current", "fixture": "component_current_v1",
                "question": "Synthetic component fixture", "budget_units": 1}
        with transport.endpoint(lambda *_: (400, {})) as (origin, calls):
            settings = {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN}
            with transport.TemporaryFile() as diagnostics:
                async with transport.connected(settings, diagnostics) as session:
                    for override in ({"component_campaign": None}, {"component_campaign": 1},
                                     {"component_campaign": "foreign"}, {"component_campaign": KEY, "fixture": "pit_ic_v1"},
                                     {"component_campaign": KEY, "idempotency_key": KEY + ".r4.ic_current"}):
                        self.assertTrue((await session.call_tool("submit_research", {**body, **override})).isError)
                    self.assertEqual(calls, [])
                    await session.call_tool("submit_research", body)
                    await session.call_tool("submit_research", {**body, "component_campaign": KEY})
            self.assertEqual([request[3] for request in calls], [body, {**body, "component_campaign": KEY}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
