"""Official SDK boundary checks for the opt-in, read-only fixed-grid projection."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
TOKEN = "c" * 64
BASE = {"research_pit_ic", "research_portfolio_replay"}
RUNS = {"submit_research", "get_run_status"}


def helper(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = value
    spec.loader.exec_module(value)
    return value


history = helper("_grid_history", ROOT / "tests/research_history_http.py")
transport = helper("_grid_mock", ROOT / "tests/test_research_run_tools.py")
grid = helper("_grid_projection", ROOT / "integrations/research_mcp/grid.py")


def outcome_example(key):
    plan_sha = "a" * 64
    slots = []
    for (fixture, name, parameters), symbol in zip(grid.GRID_POINTS, "123", strict=True):
        normalized = {"left_weight": 1, "right_weight": 2 if name == "w12" else 1}
        model_sha = grid.canonical_sha({"version": "positive-coefficient-ratio-v1", "plan_sha256": plan_sha,
                                       **normalized})
        slots.append({
            "slot": name, "fixture": fixture, "factor_sha256": grid.formula_hash(parameters),
            "model_sha256": model_sha, "normalized_coefficients": normalized, "run_id": symbol * 32,
            "definition_sha256": symbol * 64, "attempt": 1, "manifest_sha256": symbol * 64,
            "status": "succeeded", "charged_attempts": 1, "work_units": 1,
            "execution_cpu_us": 10, "cpu_reason": None,
            "review": {"status": "matched", "review_id": symbol * 32, "assignment_sha256": symbol * 64,
                       "verification_sha256": symbol * 64, "method": "independent_weighted_difference_pit_oracle"},
        })
    models = [{
        "model_sha256": members[0]["model_sha256"], "normalized_coefficients": members[0]["normalized_coefficients"],
        "slots": [slot["slot"] for slot in members], "registered_runs": len(members),
        "status": "matched", "reason": None, "raw_matched_attempts": len(members),
    } for members in (slots[:2], slots[2:])]

    def ratio(numerator, denominator):
        return {"value": numerator / denominator, "numerator": numerator, "denominator": denominator, "reason": None}

    return {
        "schema_version": 1, "scope": "synthetic_factor_grid_outcomes", "policy_version": "grid-outcomes-v1",
        "status": "complete", "study_key": key, "study_instance_sha256": "b" * 64, "plan_sha256": plan_sha,
        "audit_evidence": "configured_snapshot",
        "counting": {"deduplication": "positive_coefficient_ratio_within_verified_frozen_grid",
                     "group_rule": "all_predeclared_members_succeeded_and_matched",
                     "http_submissions": "not_recorded", "cpu_scope": "attempt_thread_plus_reaped_subprocesses"},
        "counts": {"declared_slots": 3, "registered_runs": 3, "charged_attempts": 3, "terminal_runs": 3,
                   "succeeded_runs": 3, "http_submissions": None, "distinct_candidate_models": 2,
                   "duplicate_registered_runs": 1, "raw_matched_attempts": 3, "unique_matched_models": 2},
        "costs": {"work_units": 3, "paid_api_usd": 0, "execution_cpu_us": 30, "cpu_reason": None,
                  "real_full_cost_usd": None},
        "ratios": {"raw_matched_per_charged_attempt": ratio(3, 3), "unique_matched_per_candidate": ratio(2, 2),
                   "work_units_per_unique_match": ratio(3, 2), "execution_cpu_us_per_unique_match": ratio(30, 2),
                   "paid_api_usd_per_unique_match": ratio(0, 2)},
        "slots": slots, "models": models, "limitations": grid.OUTCOME_LIMITATIONS,
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
        "read_only": True, "review_signature_created": False,
    }


class ResearchGridMcpTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()
        cls.binary = history.helper.ResearchRunsHttpTests.binary

    def setUp(self):
        self.fixture = history.ResearchHistoryHttpTests("test_literal_related_duplicate_questions_and_owner_isolation")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)

    @asynccontextmanager
    async def client(self, origin=None, token=None, flag="1", history_enabled=False):
        environment = {"PATH":os.defpath}
        if origin is not None:
            environment["SYNTHETIC_RUN_URL"] = origin
        if token is not None:
            environment["SYNTHETIC_RUN_TOKEN"] = token
        if flag is not None:
            environment["ALPHALAB_RESEARCH_GRID_TOOLS"] = flag
        if history_enabled:
            environment["ALPHALAB_RESEARCH_HISTORY_TOOLS"] = "1"
        params = StdioServerParameters(command=sys.executable,
            args=["-I","-B",str(SERVER),"--binary",str(self.binary)],env=environment)
        with tempfile.TemporaryFile(mode="w+",encoding="utf-8") as log:
            async with stdio_client(params,errlog=log) as (reader,writer):
                async with ClientSession(reader,writer,read_timeout_seconds=timedelta(seconds=20)) as session:
                    await session.initialize()
                    yield session

    def unwrap(self, response):
        self.assertFalse(response.isError,response.content)
        self.assertEqual([json.loads(item.text) for item in response.content if item.type == "text"],
                         [response.structuredContent])
        return response.structuredContent

    async def test_exact_flag_grant_and_read_only_inventory(self):
        with transport.endpoint(lambda *_:(404,{})) as (origin,calls):
            for flag,address,token,history_enabled,expected in (
                (None,None,None,False,BASE),("1",None,None,False,BASE),
                ("true",origin,TOKEN,False,BASE|RUNS),("0",origin,TOKEN,False,BASE|RUNS),
                (None,origin,TOKEN,True,BASE|RUNS|{"search_research","compare_factors","search_factor_history"}),
                ("1",origin,TOKEN,False,BASE|RUNS|{"get_factor_grid","get_factor_grid_outcomes"}),
            ):
                async with self.client(address,token,flag,history_enabled) as session:
                    tools = {item.name:item for item in (await session.list_tools()).tools}
                    self.assertEqual(set(tools),expected)
                    for name in ("get_factor_grid", "get_factor_grid_outcomes"):
                        if name not in tools:
                            continue
                        tool = tools[name]
                        self.assertTrue(tool.annotations.readOnlyHint)
                        self.assertTrue(tool.annotations.idempotentHint)
                        self.assertFalse(tool.annotations.destructiveHint)
                        self.assertFalse(tool.annotations.openWorldHint)
                        self.assertFalse(tool.inputSchema["additionalProperties"])
                        for invalid in ({},{"study_key":None},{"study_key":1},{"study_key":"x","owner":"other"},
                                        {"study_key":"../x"},{"study_key":"x"*111},{"study_key":"x\u0000"}):
                            result = await session.call_tool(name,invalid)
                            self.assertTrue(result.isError)
                            self.assertIsNone(result.structuredContent)
            self.assertEqual(calls,[])

    async def test_actual_partial_grid_and_corrupt_response_binding_without_workers(self):
        self.fixture.start(without_python=True)
        key = "grid-mcp-boundary"
        run = self.h.submit({"idempotency_key":key+".w22","question":"Read frozen sensitivity evidence",
                             "fixture":"factor_grid_22_v1","budget_units":1},owner=history.OWNER)
        self.assertEqual(run["status"],"awaiting_approval")
        code,original = self.h.call("POST",history.helper.BASE+"/factor-grid",{"study_key":key},owner=history.OWNER)
        self.assertEqual(code,200)
        before = self.fixture.ledger()
        async with self.client(f"http://{self.h.host}:{self.h.port}",self.h.agent_token) as session:
            value = self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key}))
            self.assertEqual(value,original)
            self.assertEqual(value["status"],"incomplete")
            self.assertEqual(value["usage"]["recipe_attempts"],0)
            self.assertEqual([row["status"] for row in value["attempts"]],["not_submitted","awaiting_approval","not_submitted"])
            self.assertEqual(value["plan_sha256"],hashlib.sha256(json.dumps(value["plan"],sort_keys=True,separators=(",",":")).encode()).hexdigest())
            self.assertEqual(self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key})),value)
            missing = await session.call_tool("get_factor_grid",{"study_key":"other-study"})
            self.assertTrue(missing.isError)
            status, expected = self.h.call("POST", history.helper.BASE + "/factor-grid-outcomes",
                                           {"study_key": key}, owner=history.OWNER)
            self.assertEqual(status, 200)
            outcomes = self.unwrap(await session.call_tool("get_factor_grid_outcomes", {"study_key": key}))
            self.assertEqual(outcomes, expected)
            self.assertEqual(outcomes["audit_evidence"], "not_configured")
            self.assertEqual(outcomes["counts"]["registered_runs"], 1)
            self.assertEqual(outcomes["counts"]["distinct_candidate_models"], 1)
            self.assertEqual(outcomes["ratios"]["unique_matched_per_candidate"],
                             {"value": None, "numerator": 0, "denominator": 1, "reason": "grid_incomplete"})
        self.assertEqual(self.fixture.ledger(),before)
        corrupted = []
        for kind in ("request","parameters","factor","plan","budget","missing","completion","metric","selection","signature"):
            bad = deepcopy(original)
            if kind == "request": bad["study_key"] = "other-study"
            elif kind == "parameters": bad["attempts"][1]["parameters"]["left_weight"] = 1
            elif kind == "factor": bad["attempts"][1]["factor_sha256"] = "0"*64
            elif kind == "plan": bad["plan_sha256"] = "0"*64
            elif kind == "budget": bad["usage"]["spent_units"] = 1
            elif kind == "missing": bad["attempts"].pop()
            elif kind == "completion": bad["status"] = "computed"
            elif kind == "metric": bad["attempts"][1]["metrics"]["pearson_ic"] = {"value":1.0,"reason":None}
            elif kind == "selection": bad["candidate_selection"] = "attempt-2"
            else: bad["review_signature_created"] = True
            corrupted.append(bad)
        replies = iter([(200,bad) for bad in corrupted] + [(200,original)])
        with transport.endpoint(lambda *_:next(replies)) as (origin,calls):
            async with self.client(origin,TOKEN) as session:
                for _ in corrupted:
                    result = await session.call_tool("get_factor_grid",{"study_key":key})
                    self.assertTrue(result.isError)
                    self.assertIsNone(result.structuredContent)
                    self.assertNotIn(TOKEN,str(result))
                self.assertEqual(self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key})),original)
            for method,path,headers,body in calls:
                self.assertEqual((method,path,body),("POST",history.helper.BASE+"/factor-grid",{"study_key":key}))
                self.assertNotIn("x-alpha-user-id",headers)
                self.assertNotIn("origin",headers)
        self.assertEqual(self.fixture.ledger(),before)

    async def test_outcomes_preserve_failed_review_and_reject_forged_accounting(self):
        key = "outcome-boundary"
        good = outcome_example(key)
        failed = deepcopy(good)
        failed["slots"][0]["status"] = "failed"
        failed["slots"][0]["review"].update(status="blocked", method="none")
        failed["models"][0].update(status="not_matched", reason="member_not_matched", raw_matched_attempts=1)
        failed["counts"].update(succeeded_runs=2, raw_matched_attempts=2, unique_matched_models=1)
        for name, ratio in failed["ratios"].items():
            if name == "raw_matched_per_charged_attempt":
                ratio.update(numerator=2)
            elif name == "unique_matched_per_candidate":
                ratio.update(numerator=1)
            else:
                ratio.update(denominator=1)
            ratio["value"] = ratio["numerator"] / ratio["denominator"]
        unmeasured = deepcopy(failed)
        unmeasured["slots"][0].update(execution_cpu_us=None, cpu_reason="missing_execution_measurement")
        unmeasured["costs"].update(execution_cpu_us=None, cpu_reason="missing_execution_measurement")
        unmeasured["ratios"]["execution_cpu_us_per_unique_match"].update(
            value=None, numerator=None, reason="cost_unknown",
        )
        no_matches = deepcopy(unmeasured)
        for slot in no_matches["slots"]:
            slot.update(status="failed")
            slot["review"].update(status="blocked", method="none")
        for model in no_matches["models"]:
            model.update(status="not_matched", reason="member_not_matched", raw_matched_attempts=0)
        no_matches["counts"].update(succeeded_runs=0, raw_matched_attempts=0, unique_matched_models=0)
        for name, ratio in no_matches["ratios"].items():
            if name in ("raw_matched_per_charged_attempt", "unique_matched_per_candidate"):
                ratio.update(value=0.0, numerator=0)
            else:
                ratio.update(value=None, denominator=0, reason="zero_denominator")
        rejected = []
        for section, field, forged in (
            ("counts", "unique_matched_models", 3), ("counts", "http_submissions", 3),
            ("costs", "execution_cpu_us", 31), ("costs", "real_full_cost_usd", 0),
        ):
            value = deepcopy(good)
            value[section][field] = forged
            rejected.append(value)
        for field, forged in (("denominator", 3), ("numerator", 0), ("value", None), ("reason", "cost_unknown")):
            value = deepcopy(good)
            value["ratios"]["work_units_per_unique_match"][field] = forged
            rejected.append(value)
        wrong_method = deepcopy(good)
        wrong_method["slots"][0]["review"]["method"] = "independent_pit_oracle"
        wrong_key = {**good, "study_key": "other"}
        leaked = {**good, "limitations": [TOKEN] * 4}
        rejected.extend((wrong_method, wrong_key, leaked))
        valid = (good, failed, unmeasured, no_matches)
        responses = iter([*valid, *rejected])
        with transport.endpoint(lambda *_: (200, next(responses))) as (origin, calls):
            async with self.client(origin, TOKEN) as session:
                name = "get_factor_grid_outcomes"
                params = {"study_key": key}
                for expected in valid:
                    self.assertEqual(self.unwrap(await session.call_tool(name, params)), expected)
                for _ in rejected:
                    reply = await session.call_tool(name, params)
                    self.assertTrue(reply.isError)
                    self.assertIsNone(reply.structuredContent)
                    self.assertNotIn(TOKEN, str(reply))
            for method, path, headers, body in calls:
                self.assertEqual((method, path, body), ("POST", history.helper.BASE + "/factor-grid-outcomes", {"study_key": key}))
                self.assertNotIn("x-alpha-user-id", headers)
                self.assertNotIn("origin",headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
