"""Official SDK wire checks for archived component comparisons."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("component_transport", ROOT / "tests/test_research_run_tools.py")
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
spec = importlib.util.spec_from_file_location("component_projection", ROOT / "integrations/research_mcp/component_study.py")
projection = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = projection
spec.loader.exec_module(projection)
KEY = "component-wire-fixture"
TOKEN = "f" * 64
PANEL_SHA = "04b81fe375e48a6daf9cf2dced2f8dd132026e3f6dff98e7c96e890e63bb18e7"
CAPS = {"scope": "per_arm_numeric_worker", "cpu_seconds": 5, "wall_seconds": 15, "max_workers": 1}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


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


def definition(version):
    name = "examples/research/qlib/ic.synthetic.json"
    original = (ROOT / name).read_bytes()
    source = {"slot": "panel", "source": name, "sha256": PANEL_SHA, "bytes": len(original)}
    panel = {**source, "embedded_source_sha256": PANEL_SHA, "encoding": "utf-8", "content": original.decode()}
    inputs = {"documents": [panel], "sha256": digest([panel])}
    sources = []
    for path in projection.SOURCE_PATHS:
        raw = (ROOT / path).read_bytes()
        sources.append({"path": path, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
    arms = {
        role: {"fixture": f"component_{role}_v1", "engine_commit": commit, "worker_sha256": symbol * 64,
               "coverage_component": projection.COVERAGE_COMPONENT if role == "baseline" else None}
        for (role, commit), symbol in zip(projection.ENGINE_COMMITS.items(), ("a", "b"), strict=True)
    }
    flags = {"synthetic_only": True, "research_validated": False, "deployment_permitted": False,
             "full_rdagent_workflow_executed": False}
    plan = {"schema_version": 1, "scope": "synthetic_ic_component_plan", "policy_version": version,
            "engine": "qlib.calc_ic", "runtime": {"python": "3.12.14", "numpy": "2.3.5", "pandas": "2.2.3", "scipy": "1.17.0"},
            "absolute_tolerance": 1e-12, "comparison_fields": ["pearson_ic", "rank_ic"],
            "periods": [{"decision_utc_s": decision, "label_end_utc_s": label, "sample_size": size}
                        for decision, label, size in projection.PERIOD_KEYS],
            "rdagent_commit": projection.RDAGENT_COMMIT,
            "executor": {"binary_sha256": "e" * 64,
                         "method": "fixed_python.run_component" if version.endswith("v2") else "fixed_python.run"},
            "input": source, "arms": arms, "sources": sources, "max_recipe_attempts": 2, "max_retries": 0, **flags}
    if version.endswith("v2"):
        plan["worker_limits"] = CAPS.copy()
    fixture = "component_current_v1"
    recipe = {"id": fixture, "version": 1, "calculator": "research_component::evaluate", "inputs_sha256": inputs["sha256"],
              "transformation": {"version": 1, "kind": "pinned_ic_component", "arm": "current", "input_slot": "panel",
                                 "component_plan_version": version, "engine": "qlib.calc_ic", "engine_commit": arms["current"]["engine_commit"],
                                 "worker_sha256": arms["current"]["worker_sha256"], "absolute_tolerance": 1e-12,
                                 "full_rdagent_workflow_executed": False}}
    code = {"manifest": {"executable": {"sha256": "e" * 64, "kind": "running_linux_executable_bytes"}}}
    admission = {"component_plan": plan, "component_plan_sha256": digest(plan), "study_instance_sha256": "d" * 64,
                 "scope": "explicit_builtin_synthetic_recipe", "units_per_attempt": 1}
    return SimpleNamespace(fixture=fixture, code=code, inputs=inputs, execution_admission=admission,
                           recipe={"manifest": recipe, "sha256": digest(recipe)})


class ComponentProjectionTests(unittest.TestCase):
    def test_rehashed_caps_and_executor_must_match_the_archive_version(self):
        versions = ("fixed-ic-component-v1", "fixed-ic-component-v2")
        for version in versions:
            original = definition(version)
            rendered = projection.project_definition(original)
            self.assertEqual(rendered["plan"], original.execution_admission["component_plan"])
            self.assertEqual("worker_limits" in rendered["plan"], version == versions[1])

        for version, key, value in [(versions[0], "worker_limits", CAPS),
                                    (versions[1], "worker_limits", {**CAPS, "cpu_seconds": 6}),
                                    (versions[1], "worker_limits", {**CAPS, "max_workers": True}),
                                    (versions[1], "executor", {"method": "fixed_python.run", "binary_sha256": "e" * 64})]:
            changed = definition(version)
            admission = changed.execution_admission
            admission["component_plan"][key] = value
            admission["component_plan_sha256"] = digest(admission["component_plan"])
            with self.assertRaises(ValueError):
                projection.project_definition(changed)

    def test_attestation_uses_reaped_worker_counters_and_sealed_limit_reason(self):
        v1, v2 = (definition(version) for version in ("fixed-ic-component-v1", "fixed-ic-component-v2"))
        child = {"sequence": 1, "worker_sha256": "b" * 64, "state": "exited", "exit_code": 0,
                 "wall_ns": 14_000_000_000, "user_cpu_us": 4_000_000, "system_cpu_us": 1}
        usage = {"method": "linux_rusage_thread_wait4", "wall_ns": 16_000_000_000,
                 "total_cpu_us": 6_000_000, "subprocesses": [child]}
        done = {"status": "succeeded", "error": None, "work_units": 1, "started_at": 1,
                "result_sha256": "c" * 64, "resource_usage": usage}
        projection.check_attempt_evidence(v1, {key: val for key, val in done.items() if key != "resource_usage"})
        projection.check_attempt_evidence(v2, done)
        for changes in ({"user_cpu_us": 5_000_000}, {"wall_ns": 15_000_000_000},
                        {"system_cpu_us": None}, {"worker_sha256": "a" * 64}, {"state": "wait_failed"}):
            tampered = {**done, "resource_usage": {**usage, "subprocesses": [{**child, **changes}]}}
            with self.assertRaises(ValueError):
                projection.check_attempt_evidence(v2, tampered)
        for cause, counters in [("component_cpu_limit", {"user_cpu_us": 5_000_000}),
                                ("component_wall_limit", {"wall_ns": 15_000_000_000})]:
            failed = {**done, "status": "failed", "error": cause, "result_sha256": None}
            with self.assertRaises(ValueError):
                projection.check_attempt_evidence(v2, failed)
            failed = {**failed, "resource_usage": {**usage, "subprocesses": [{**child, **counters}]}}
            projection.check_attempt_evidence(v2, failed)
            with self.assertRaises(ValueError):
                projection.check_attempt_evidence(v1, failed)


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

    async def test_v2_reports_require_exact_limits_and_only_annotate_failed_arms(self):
        legacy = completed_report()
        bounded = {**legacy, "policy_version": "fixed-ic-component-comparison-v2", "worker_limits": CAPS}
        failure = copy.deepcopy(bounded)
        failure.update(status="incomplete", reason="arms_incomplete", periods=None)
        for role, code in [("baseline", "component_cpu_limit"), ("current", "component_wall_limit")]:
            failure["arms"][role].update(status="failed", reason=code, result_sha256=None,
                                          worker_sha256=None, engine_commit=None, periods=None)
        no_limits = {key: value for key, value in bounded.items() if key != "worker_limits"}
        old_failure = {**failure, "policy_version": legacy["policy_version"]}
        del old_failure["worker_limits"]
        wrong_status, missing_meter = copy.deepcopy(bounded), copy.deepcopy(failure)
        wrong_status["arms"]["baseline"]["reason"] = "component_cpu_limit"
        missing_meter["arms"]["baseline"]["resource_usage"] = None
        invalid = [no_limits, {**bounded, "worker_limits": None},
                   {**legacy, "worker_limits": CAPS}, {**legacy, "worker_limits": None},
                   old_failure, wrong_status, missing_meter]
        for key, forged in [("cpu_seconds", 4), ("wall_seconds", 15.0), ("max_workers", True),
                            ("scope", "whole_attempt"), ("runtime_path", TOKEN)]:
            invalid.append({**bounded, "worker_limits": {**CAPS, key: forged}})
        accepted = [legacy, bounded, failure]
        replies = iter(accepted + invalid)
        with transport.endpoint(lambda *_: (200, next(replies))) as (origin, calls):
            env = {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN,
                   "ALPHALAB_COMPONENT_STUDY_TOOLS": "1"}
            with transport.TemporaryFile() as diagnostics:
                async with transport.connected(env, diagnostics) as client:
                    for expected in accepted:
                        result = await client.call_tool("get_component_comparison", {"study_key": KEY})
                        self.assertFalse(result.isError, result.content)
                        self.assertEqual(result.structuredContent, expected)
                        self.assertEqual(json.loads(result.content[0].text), expected)
                    for _ in invalid:
                        result = await client.call_tool("get_component_comparison", {"study_key": KEY})
                        self.assertTrue(result.isError)
                        self.assertNotIn(TOKEN, result.model_dump_json())
        self.assertEqual(len(calls), len(accepted) + len(invalid))


if __name__ == "__main__":
    unittest.main(verbosity=2)
