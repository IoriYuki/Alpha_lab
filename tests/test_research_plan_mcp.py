"""Official SDK stdio planning checks against mock and disposable Rust services.

Run with python3 -I -B tests/test_research_plan_mcp.py after building the release.
ALPHALAB_TEST_BINARY may select another current build.
"""

from contextlib import asynccontextmanager, closing
from copy import deepcopy
from datetime import timedelta
import hashlib
import http.client
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
from tempfile import TemporaryFile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
ADAPTER = runpy.run_path(str(SERVER.with_name("planning.py")), run_name="planning_adapter_fixture")
HISTORY = runpy.run_path(str(ROOT / "tests/test_research_history_mcp.py"), run_name="planning_history_fixture")
PLAN = "/v1/workspace/research/runs/plan"
FLAG = "ALPHALAB_RESEARCH_PLANNING_TOOLS"
TOKEN = HISTORY["TOKEN"]
BASE = HISTORY["BASE"]
RUNS = HISTORY["RUNS"]


def candidate(identifier, fixture):
    return {
        "candidate_id": identifier, "fixture": fixture,
        "mechanism": "固定合成分数必须在决策前可见。",
        "falsifying_observation": "任一必要分数晚于受理时点。",
    }


def body_bytes(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


@asynccontextmanager
async def client(origin=None, token=None, enabled="1", *, diagnostics=sys.stderr):
    environment = {"PATH": os.defpath}
    if enabled is not None:
        environment[FLAG] = enabled
    if origin is not None:
        environment["SYNTHETIC_RUN_URL"] = origin
    if token is not None:
        environment["SYNTHETIC_RUN_TOKEN"] = token
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", str(SERVER), "--binary", sys.executable],
        env=environment,
    )
    async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=12)) as session:
            await session.initialize()
            yield session


def ledger_contents(research):
    with closing(sqlite3.connect(f"file:{research / 'runs.sqlite3'}?mode=ro", uri=True)) as connection:
        return hashlib.sha256("\n".join(connection.iterdump()).encode()).hexdigest()


def direct_plan(port, grant, raw):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", PLAN, body=raw, headers={
            "Authorization": "Bearer " + grant,
            "Content-Type": "application/json",
        })
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class ResearchPlanningMcpTests(unittest.IsolatedAsyncioTestCase):
    def assert_error(self, value):
        self.assertTrue(value.isError)
        self.assertIsNone(value.structuredContent)
        self.assertNotIn(TOKEN, value.model_dump_json())

    def unwrap(self, value):
        self.assertFalse(value.isError, value.content)
        self.assertEqual(json.loads(value.content[0].text), value.structuredContent)
        return value.structuredContent

    async def test_exposure_requires_exact_flag_and_restricted_grant(self):
        with HISTORY["mock_history"](lambda *_: (404, {})) as (origin, requests), TemporaryFile() as diagnostics:
            for address, credential, enabled, names in (
                (None, None, "1", BASE),
                (origin, None, "1", BASE),
                (origin, TOKEN, None, BASE | RUNS),
                (origin, TOKEN, "true", BASE | RUNS),
                (origin, TOKEN, "1", BASE | RUNS | {"plan_research"}),
            ):
                with self.subTest(enabled=enabled, configured=bool(credential)):
                    async with client(address, credential, enabled, diagnostics=diagnostics) as session:
                        listed = {item.name: item for item in (await session.list_tools()).tools}
                        self.assertEqual(set(listed), names)
                        if "plan_research" in listed:
                            tool = listed["plan_research"]
                            self.assertTrue(tool.annotations.readOnlyHint)
                            self.assertFalse(tool.annotations.destructiveHint)
                            self.assertFalse(tool.annotations.openWorldHint)
                            self.assertFalse(tool.inputSchema["additionalProperties"])
                            self.assertEqual(set(tool.inputSchema["required"]), {"budget_units", "candidates"})
            self.assertEqual(requests, [])

    async def test_closed_schema_and_response_digest_or_authority_mismatch(self):
        question = candidate("existing-test", "portfolio_v1")
        submission = {"budget_units": 1, "candidates": [question]}
        blocked = {
            "schema_version": 1, "scope": "synthetic_research_planning", "policy_version": "bounded-fixed-research-plan-v1",
            "request_sha256": hashlib.sha256(body_bytes(submission)).hexdigest(),
            "status": "blocked", "action": "history_scan_limit", "detail": {
                "history_complete": False, "history_run_limit": 64, "budget": None, "candidates": [],
            },
            "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
            "execution_authorized": False, "data_or_factor_adopted": False, "model_calls": 0, "paid_api_cost_usd": 0,
            "limitations": ADAPTER["LIMITATIONS"],
        }
        replies = iter([
            (200, blocked), (200, {**blocked, "request_sha256": "0" * 64}),
            (200, {**blocked, "execution_authorized": True}),
            (200, {**blocked, "detail": {**blocked["detail"], "private_owner": TOKEN}}),
            (401, {"error": TOKEN}),
        ])
        with HISTORY["mock_history"](lambda *_: next(replies)) as (origin, requests):
            async with client(origin, TOKEN) as session:
                for invalid in (
                    {**submission, "owner": "forged"},
                    {**submission, "budget_units": True},
                    {**submission, "budget_units": 11},
                    {**submission, "candidates": json.dumps([question])},
                    {**submission, "candidates": [{**question, "fixture": "unmapped"}]},
                    {**submission, "candidates": [{**question, "falsifying_observation": " "}]},
                    {**submission, "candidates": [{**question, "url": "http://127.0.0.1"}]},
                    {**submission, "candidates": [question, question]},
                    {**submission, "candidates": [
                        {**question, "candidate_id": f"wide-{index}", "mechanism": "🧪" * 500,
                         "falsifying_observation": "字" * 500} for index in range(3)
                    ]},
                ):
                    self.assert_error(await session.call_tool("plan_research", invalid))
                self.assertEqual(requests, [])
                self.assertEqual(self.unwrap(await session.call_tool("plan_research", submission)), blocked)
                for _ in range(4):
                    self.assert_error(await session.call_tool("plan_research", submission))
            self.assertEqual(requests, [(PLAN, submission, True, None, None)] * 5)

    async def test_source_clock_opt_in_binds_policy_and_preserves_legacy_request_bytes(self):
        old = {"budget_units": 1, "candidates": [candidate("first", "pit_ic_v1")]}
        opted_in = {**old, "include_source_clocks": True}
        common = {"schema_version": 1, "scope": "synthetic_research_planning",
                  "status": "blocked", "action": "history_scan_limit",
                  "detail": {"history_complete": False, "history_run_limit": 64, "budget": None, "candidates": []},
                  "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
                  "execution_authorized": False, "data_or_factor_adopted": False, "model_calls": 0,
                  "paid_api_cost_usd": 0, "limitations": ADAPTER["LIMITATIONS"]}
        legacy = {**common, "policy_version": "bounded-fixed-research-plan-v1",
                  "request_sha256": hashlib.sha256(body_bytes(old)).hexdigest()}
        modern = {**common, "policy_version": "bounded-fixed-research-plan-v2",
                  "request_sha256": hashlib.sha256(body_bytes(opted_in)).hexdigest()}
        replies = iter([(200, legacy), (200, legacy), (200, modern),
                        (200, {**modern, "policy_version": legacy["policy_version"]}),
                        (200, {**modern, "request_sha256": legacy["request_sha256"]})])
        with HISTORY["mock_history"](lambda *_: next(replies)) as (origin, requests):
            async with client(origin, TOKEN) as session:
                for invalid in (None, 0, "true"):
                    result = await session.call_tool("plan_research", {**old, "include_source_clocks": invalid})
                    self.assert_error(result)
                self.assertEqual(requests, [])
                for request, expected in ((old, legacy), ({**old, "include_source_clocks": False}, legacy),
                                          (opted_in, modern)):
                    self.assertEqual(self.unwrap(await session.call_tool("plan_research", request)), expected)
                for _ in range(2):
                    self.assert_error(await session.call_tool("plan_research", opted_in))
            self.assertEqual([item[1] for item in requests], [old, old, opted_in, opted_in, opted_in])

    async def test_opted_in_receipt_rejects_forged_clock_evidence_and_candidate_placement(self):
        payload = {"budget_units": 2, "candidates": [candidate("pit", "pit_ic_v1"),
                   candidate("duplicate", "pit_ic_v1"), candidate("portfolio", "portfolio_v1")],
                   "include_source_clocks": True}
        with HISTORY["temporary_history"]() as (port, _, grant, _):
            status, reference = direct_plan(port, grant, body_bytes(payload))
        self.assertEqual(status, 200)
        bad = []
        for change in ("claims_sha", "recipe_sha", "fake_clock", "foreign_field", "missing",
                       "duplicate", "portfolio", "fake_block"):
            forged = deepcopy(reference)
            first, duplicate, portfolio = forged["detail"]["candidates"]
            clocks = first["source_clocks"]
            if change == "claims_sha":
                clocks["claims_sha256"] = "0" * 64
            elif change == "recipe_sha":
                first["fixed_recipe_identity"]["inputs"] = "0" * 64
            elif change == "fake_clock":
                clocks["rows"][0]["source_available_utc_s"] = 209
            elif change == "foreign_field":
                clocks["rows"][0]["original_value"] = TOKEN
            elif change == "missing":
                del first["source_clocks"]
            elif change == "fake_block":
                first.update(action="known_late_evidence_block", known_block="score_received_after_decision",
                             invocation_units_if_approved=None)
                forged["detail"]["eligible_candidate_ids"] = ["portfolio"]
                forged["action"] = "consider_one_submission"
            else:
                (duplicate if change == "duplicate" else portfolio)["source_clocks"] = clocks
            bad.append(forged)
        responses = iter([(200, value) for value in [reference, *bad]])
        with HISTORY["mock_history"](lambda *_: next(responses)) as (origin, requests):
            async with client(origin, TOKEN) as session:
                self.assertEqual(self.unwrap(await session.call_tool("plan_research", payload)), reference)
                for _ in bad:
                    self.assert_error(await session.call_tool("plan_research", payload))
            self.assertEqual([item[1] for item in requests], [payload] * (len(bad) + 1))

    async def test_real_owner_ledger_empty_then_review_order_and_original_digests(self):
        with HISTORY["temporary_history"]() as (port, owner_token, grant, research):
            origin = f"http://127.0.0.1:{port}"
            empty = {
                "budget_units": 2,
                "candidates": [candidate("portfolio", "portfolio_v1"), candidate("ic", "pit_ic_v1"),
                               candidate("late", "pit_ic_late_v1")],
            }
            before = ledger_contents(research)
            async with client(origin, grant) as session:
                weighted = {"budget_units":1,"candidates":[candidate("weighted","weighted_difference_v1")]}
                advice = self.unwrap(await session.call_tool("plan_research", weighted))
                self.assertEqual(advice["detail"]["eligible_candidate_ids"],["weighted"])
                self.assertEqual(advice["detail"]["candidates"][0]["action"],"propose_submission")
                self.assertIs(advice["execution_authorized"],False)
                self.assertEqual(ledger_contents(research),before)
                study = {"budget_units":2,"candidates":[candidate("study-base","portfolio_study_baseline_v1"),
                                                        candidate("study-overlay","portfolio_study_candidate_v1")]}
                planned = self.unwrap(await session.call_tool("plan_research",study))
                self.assertEqual(planned["detail"]["eligible_candidate_ids"],["study-base","study-overlay"])
                self.assertEqual(planned["limitations"][2],ADAPTER["STUDY_BUDGET_LIMITATION"])
                self.assertEqual(ledger_contents(research),before)
                grid = {"budget_units":3,"candidates":[candidate(point,"factor_grid_"+point+"_v1") for point in ("11","22","12")]}
                advice = self.unwrap(await session.call_tool("plan_research",grid))
                self.assertEqual(advice["detail"]["eligible_candidate_ids"],["11","22","12"])
                self.assertEqual(advice["limitations"][2],ADAPTER["GRID_BUDGET_LIMITATION"])
                mixed = {"budget_units":2,"candidates":[candidate("grid","factor_grid_22_v1"),candidate("study","portfolio_study_baseline_v1")]}
                mixed_advice = self.unwrap(await session.call_tool("plan_research",mixed))
                self.assertEqual(mixed_advice["limitations"][2],ADAPTER["MIXED_BUDGET_LIMITATION"])
                self.assertEqual(ledger_contents(research),before)
                initial = self.unwrap(await session.call_tool("plan_research", empty))
                self.assertEqual(initial["action"], "human_choose_one_candidate")
                self.assertEqual(initial["detail"]["eligible_candidate_ids"], ["portfolio", "ic"])
                self.assertEqual(initial["detail"]["history_run_count"], 0)
                self.assertEqual(initial["detail"]["budget"]["spent_units"], 0)
                self.assertEqual(initial["detail"]["candidates"][2]["action"], "known_late_evidence_block")
                self.assertEqual(initial["request_sha256"], hashlib.sha256(body_bytes(empty)).hexdigest())
                status, original = direct_plan(port, grant, body_bytes(empty))
                self.assertEqual(status, 200)
                self.assertEqual(initial, original)
            self.assertEqual(ledger_contents(research), before)

            seed_run = HISTORY["seed_run"]
            owner, other = HISTORY["OWNER"], HISTORY["OTHER"]
            stored = seed_run(port, owner_token, owner, "first", "Completed nearby synthetic question.", "portfolio_v1", approve=True)
            self.assertEqual(stored["status"], "succeeded")
            pending = seed_run(port, owner_token, owner, "second", "Pending nearby synthetic question.", "portfolio_v1")
            foreign = seed_run(port, owner_token, other, "foreign", "Other owner's private synthetic submission.", "pit_ic_v1")
            late = seed_run(port, owner_token, owner, "late", "A late synthetic score.", "pit_ic_late_v1", approve=True)
            self.assertEqual(late["status"], "blocked")
            before = ledger_contents(research)
            current = {
                "budget_units": 2,
                "candidates": [candidate("first-portfolio", "portfolio_v1"), candidate("same-again", "portfolio_v1"),
                               candidate("fresh-ic", "pit_ic_v1")],
            }
            async with client(origin, grant) as session:
                receipt = self.unwrap(await session.call_tool("plan_research", current))
                self.assertEqual(receipt["action"], "consider_one_submission")
                self.assertEqual(receipt["request_sha256"], hashlib.sha256(body_bytes(current)).hexdigest())
                self.assertEqual(receipt["detail"]["budget"]["spent_units"], 2)
                self.assertEqual(receipt["detail"]["history_run_count"], 3)
                first, duplicate, fresh = receipt["detail"]["candidates"]
                self.assertEqual(first["action"], "review_existing_result")
                self.assertEqual(
                    [item["run_id"] for item in first["existing_runs"]],
                    sorted([stored["run_id"], pending["run_id"]]),
                )
                self.assertEqual(
                    first["fixed_recipe_identity"],
                    {name: stored["definition"][name]["sha256"] for name in ("recipe", "inputs", "code", "environment")},
                )
                prior = next(item for item in first["existing_runs"] if item["run_id"] == stored["run_id"])
                self.assertEqual(prior["definition_sha256"], stored["definition_sha256"])
                self.assertEqual(prior["attempts"][0]["manifest_sha256"], stored["manifest_sha256"])
                self.assertEqual(prior["attempts"][0]["result_sha256"], stored["manifest"]["result_sha256"])
                self.assertEqual(duplicate["same_recipe_as"], "first-portfolio")
                self.assertEqual(duplicate["action"], "duplicate_candidate")
                self.assertEqual(fresh["action"], "propose_submission")
                self.assertEqual(fresh["existing_runs"], [])
                self.assertEqual(receipt["detail"]["eligible_candidate_ids"], ["fresh-ic"])
                self.assertNotIn(foreign["run_id"], json.dumps(receipt))
                self.assertFalse(receipt["execution_authorized"])
                self.assertFalse(receipt["data_or_factor_adopted"])
                known_late = self.unwrap(await session.call_tool(
                    "plan_research", {"budget_units": 0, "candidates": [candidate("late-evidence", "pit_ic_late_v1")]},
                ))["detail"]["candidates"][0]
                self.assertEqual(known_late["action"], "known_late_evidence_block")
                self.assertEqual(known_late["existing_runs"][0]["attempts"][0]["manifest_sha256"], late["manifest_sha256"])
                self.assertEqual(known_late["existing_runs"][0]["attempts"][0]["result_sha256"], late["manifest"]["result_sha256"])
            async with client(origin, "0" * 64 if grant != "0" * 64 else "1" * 64) as session:
                self.assert_error(await session.call_tool("plan_research", current))
            self.assertEqual(ledger_contents(research), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
