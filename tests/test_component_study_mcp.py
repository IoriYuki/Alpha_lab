"""Official SDK wire checks for archived component comparisons."""

import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("component_transport", ROOT / "tests/test_research_run_tools.py")
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
KEY = "component-wire-fixture"
TOKEN = "f" * 64
PANEL_SHA = "04b81fe375e48a6daf9cf2dced2f8dd132026e3f6dff98e7c96e890e63bb18e7"


def completed_report():
    periods = [{"decision_utc_s": decision, "label_end_utc_s": decision + 3600,
                "sample_size": 3, "pearson_ic": pearson, "rank_ic": rank}
               for decision, pearson, rank in ((1704153600, 0.96, 1.0), (1704240000, -1.0, -1.0))]
    arms = {}
    for role, symbol, commit in (
        ("baseline", "a", "2fb9380b342556ddb50a4b24e4fe8655d548b2b8"),
        ("current", "b", "8a165037314818e6d6b93dc165841e5582063a74"),
    ):
        arms[role] = {"fixture": f"component_{role}_v1", "status": "succeeded", "reason": None,
                      "run_id": symbol * 32, "attempt": 1, "definition_sha256": symbol * 64,
                      "manifest_sha256": "c" * 64, "result_sha256": symbol * 64, "engine_commit": commit,
                      "worker_sha256": symbol * 64, "budget": {"limit_units": 1, "reserved_units": 0, "spent_units": 1},
                      "resource_usage": {"method": "linux_rusage_thread_wait4", "wall_ns": 10000, "total_cpu_us": None},
                      "periods": copy.deepcopy(periods)}
    differences = copy.deepcopy(periods)
    for row in differences:
        for metric in ("pearson_ic", "rank_ic"):
            value = row[metric]
            row[metric] = {"baseline": value, "current": value, "absolute_difference": 0.0, "direction_match": True}
    return {"schema_version": 1, "scope": "synthetic_ic_component_comparison",
            "policy_version": "fixed-ic-component-comparison-v1", "status": "matched", "reason": None,
            "study_key": KEY, "study_instance_sha256": "d" * 64, "plan_sha256": "e" * 64,
            "input_sha256": PANEL_SHA, "absolute_tolerance": 1e-12, "arms": arms, "periods": differences,
            "budget": {"limit_units": 2, "reserved_units": 0, "spent_units": 2, "retries": 0},
            "costs": {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0},
            "read_only": True, "full_rdagent_workflow_executed": False, "synthetic_only": True,
            "research_validated": False, "deployment_permitted": False}


class ComponentWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_refuses_unbound_or_unsupported_evidence(self):
        good = completed_report()
        wrong_direction = copy.deepcopy(good)
        wrong_direction["periods"][0]["pearson_ic"]["direction_match"] = False
        wrong_role = copy.deepcopy(good)
        wrong_role["arms"]["baseline"]["engine_commit"] = wrong_role["arms"]["current"]["engine_commit"]
        wrong_budget = copy.deepcopy(good)
        wrong_budget["budget"]["spent_units"] = 1
        wrong_hash = copy.deepcopy(good)
        wrong_hash["arms"]["current"]["manifest_sha256"] = TOKEN + "/file"
        responses = iter([good, {**good, "study_key": "other"}, {**good, "input_sha256": "1" * 64},
                          {**good, "read_only": 1}, {**good, "owner": TOKEN}, wrong_direction,
                          wrong_role, wrong_budget, wrong_hash])
        with transport.endpoint(lambda *_: (200, next(responses))) as (origin, calls):
            env = {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN,
                   "ALPHALAB_COMPONENT_STUDY_TOOLS": "1"}
            with transport.TemporaryFile() as diagnostics:
                async with transport.connected(env, diagnostics) as client:
                    tool = "get_component_comparison"
                    for invalid in ({"study_key": KEY, "owner": "foreign"}, {"study_key": "A" * 109},
                                    {"study_key": "." + "/"}, {"study_key": 1}):
                        self.assertTrue((await client.call_tool(tool, invalid)).isError)
                    submit = {"idempotency_key": KEY + ".ic_current", "fixture": "component_current_v1",
                              "question": "Synthetic fixture", "budget_units": 1}
                    for invalid in ({**submit, "budget_units": 2}, {**submit, "idempotency_key": KEY + ".ic_baseline"},
                                    {**submit, "idempotency_key": "A" * 109 + ".ic_current"}):
                        self.assertTrue((await client.call_tool("submit_research", invalid)).isError)
                    self.assertEqual(len(calls), 0)
                    self.assertEqual((await client.call_tool(tool, {"study_key": KEY})).structuredContent, good)
                    for _ in range(8):
                        reply = await client.call_tool(tool, {"study_key": KEY})
                        self.assertTrue(reply.isError)
                        self.assertNotIn(TOKEN, reply.model_dump_json())
                    self.assertEqual(len(calls), 9)
                    for method, path, headers, body in calls:
                        self.assertEqual((method, path), ("POST", "/v1/workspace/research/runs/component-study"))
                        self.assertNotIn("x-alpha-user-id", headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
