"""Official SDK tests for single-tool evidence roles against isolated HTTP fixtures.

No Rust process, model, run execution, or existing database is used here. The
unchanged receipt fixtures and ordinary entry point provide projection controls.
Run: python3 -I -B tests/test_evidence_role_config.py
"""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
TOKEN = "9" * 64
OTHER_TOKEN = "8" * 64
ROLE_TOOLS = {
    "researcher": ("get_run_status", "run_id", "a" * 32),
    "reviewer": ("get_audit_evidence", "review_id", "a" * 32),
}


def fixture_module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RUN_FIXTURES = fixture_module("test_research_run_tools")
AUDIT_FIXTURES = fixture_module("test_research_audit_mcp")


def general_environment(origin):
    return {
        "CATALOG_URL": origin, "CATALOG_READER_TOKEN": OTHER_TOKEN,
        "SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": OTHER_TOKEN,
        "RESEARCH_AUDIT_URL": origin, "RESEARCH_AUDITOR_TOKEN": OTHER_TOKEN,
        "SYNTHETIC_CANCEL_URL": origin, "SYNTHETIC_CANCEL_TOKEN": OTHER_TOKEN,
        **{name: "1" for name in (
            "ALPHALAB_BASELINE_TOOLS", "ALPHALAB_BASELINE_PLAN_TOOLS",
            "ALPHALAB_RESEARCH_READ_TOOLS", "ALPHALAB_RESEARCH_HISTORY_TOOLS",
            "ALPHALAB_RESEARCH_CANCEL_TOOLS", "ALPHALAB_RESEARCH_PLANNING_TOOLS",
            "ALPHALAB_RESEARCH_GRID_TOOLS", "ALPHALAB_COMPONENT_STUDY_TOOLS",
            "ALPHALAB_PORTFOLIO_OPTIMIZER_TOOLS",
            "ALPHALAB_PORTFOLIO_DEPTH_TOOLS",
        )},
    }


@asynccontextmanager
async def connected(role, environment):
    args = ["-I", "-B", str(SERVER)]
    if role is not None:
        args += ["--evidence-role", role, "--binary", "/nonexistent/evidence-must-not-execute"]
    else:
        args += ["--binary", sys.executable]
    parameters = StdioServerParameters(command=sys.executable, args=args, env=environment)
    with TemporaryFile(mode="w+", encoding="utf-8") as log:
        async with stdio_client(parameters, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as session:
                await session.initialize()
                yield session
        log.seek(0)
        diagnostic = log.read()
        if TOKEN in diagnostic or OTHER_TOKEN in diagnostic:
            raise AssertionError("An evidence credential appeared in diagnostics")


class EvidenceRoleConfigTests(unittest.IsolatedAsyncioTestCase):
    def assert_clean_error(self, result):
        self.assertTrue(result.isError)
        self.assertIsNone(result.structuredContent)
        rendered = result.model_dump_json()
        self.assertLess(len(rendered), 2048)
        self.assertNotIn(TOKEN, rendered)
        self.assertNotIn(OTHER_TOKEN, rendered)

    def test_invalid_configuration_exits_without_default_fallback(self):
        origin = "http://127.0.0.1:45001"
        invalid = (
            {}, {"ALPHALAB_EVIDENCE_URL": origin}, {"ALPHALAB_EVIDENCE_TOKEN": TOKEN},
            {"ALPHALAB_EVIDENCE_URL": origin, "ALPHALAB_EVIDENCE_TOKEN": ""},
            {"ALPHALAB_EVIDENCE_URL": origin, "ALPHALAB_EVIDENCE_TOKEN": "not-a-grant"},
            {"ALPHALAB_EVIDENCE_URL": origin + "/private", "ALPHALAB_EVIDENCE_TOKEN": TOKEN},
            {"ALPHALAB_EVIDENCE_URL": "https://example.invalid", "ALPHALAB_EVIDENCE_TOKEN": TOKEN},
            {"ALPHALAB_EVIDENCE_URL": "http://127.0.0.1:0", "ALPHALAB_EVIDENCE_TOKEN": TOKEN},
        )
        for role in ROLE_TOOLS:
            for settings in invalid:
                environment = {"PATH": os.defpath, **general_environment(origin), **settings}
                result = subprocess.run([sys.executable, "-I", "-B", str(SERVER), "--evidence-role", role],
                                        input=b"", capture_output=True, timeout=8, env=environment)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"Evidence role", result.stderr)
                self.assertNotIn(TOKEN.encode(), result.stderr)
                self.assertNotIn(OTHER_TOKEN.encode(), result.stderr)

    async def test_single_tool_ignores_general_grants_and_reuses_original_projection(self):
        for role, (tool, argument, identifier) in ROLE_TOOLS.items():
            receipt = (RUN_FIXTURES.run_receipt(RUN_FIXTURES.SUBMISSION) if role == "researcher"
                       else AUDIT_FIXTURES.archived_receipt())
            with RUN_FIXTURES.endpoint(lambda *_: (200, receipt)) as (origin, requests):
                settings = {**general_environment(origin), "ALPHALAB_EVIDENCE_URL": origin,
                            "ALPHALAB_EVIDENCE_TOKEN": TOKEN}
                async with connected(role, settings) as session:
                    tools = (await session.list_tools()).tools
                    self.assertEqual([item.name for item in tools], [tool])
                    selected = tools[0]
                    self.assertEqual(set(selected.inputSchema["properties"]), {argument})
                    self.assertIs(selected.inputSchema["additionalProperties"], False)
                    self.assertIs(selected.annotations.readOnlyHint, True)
                    self.assertIs(selected.annotations.idempotentHint, True)
                    self.assertIs(selected.annotations.destructiveHint, False)
                    self.assertIs(selected.annotations.openWorldHint, False)
                    actual = await session.call_tool(tool, {argument: identifier})
                    self.assertFalse(actual.isError, actual.content)
                    self.assertEqual([json.loads(item.text) for item in actual.content], [actual.structuredContent])
                if role == "researcher":
                    ordinary_env = {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": TOKEN}
                    expected_tools = {"research_pit_ic", "research_portfolio_replay", "submit_research", tool}
                    path = "/v1/workspace/research/runs/" + identifier
                else:
                    ordinary_env = {"RESEARCH_AUDIT_URL": origin, "RESEARCH_AUDITOR_TOKEN": TOKEN}
                    expected_tools = {"research_pit_ic", "research_portfolio_replay", "verify_research_attempt", tool}
                    path = "/v1/workspace/research/reviews/" + identifier
                async with connected(None, ordinary_env) as session:
                    self.assertEqual({item.name for item in (await session.list_tools()).tools}, expected_tools)
                    expected = await session.call_tool(tool, {argument: identifier})
                    self.assertFalse(expected.isError, expected.content)
                    self.assertEqual(actual.structuredContent, expected.structuredContent)
                self.assertEqual(len(requests), 2)
                for method, request_path, headers, body in requests:
                    self.assertEqual((method, request_path, body), ("GET", path, None))
                    self.assertEqual(headers["authorization"], "Bearer " + TOKEN)
                    self.assertNotIn("x-alpha-user-id", headers)
                    self.assertNotIn("origin", headers)

    async def test_disallowed_tools_and_invalid_identifiers_never_reach_http(self):
        for role, (tool, argument, identifier) in ROLE_TOOLS.items():
            with RUN_FIXTURES.endpoint(lambda *_: (404, {"error": TOKEN})) as (origin, requests):
                settings = {**general_environment(origin), "ALPHALAB_EVIDENCE_URL": origin,
                            "ALPHALAB_EVIDENCE_TOKEN": TOKEN}
                async with connected(role, settings) as session:
                    for name in (
                        "submit_research", "verify_research_attempt", "cancel_run", "plan_research",
                        "research_pit_ic", "research_portfolio_replay", "check_data_admission",
                        "check_baseline_plan", "list_datasets", "search_research", "get_factor_grid", "get_component_comparison",
                        "get_component_campaign", "get_factor_grid_outcomes",
                        "get_audit_evidence" if role == "researcher" else "get_run_status", "unknown",
                    ):
                        self.assert_clean_error(await session.call_tool(name, {}))
                    for arguments in ({}, {argument: identifier, "owner": "forged"},
                                      {argument: identifier, "token": OTHER_TOKEN},
                                      {argument: None}, {argument: True}, {argument: [identifier]},
                                      {argument: identifier + "/verify"}, {argument: "A" * 32}):
                        self.assert_clean_error(await session.call_tool(tool, arguments))
                    self.assertEqual(requests, [])
                    self.assert_clean_error(await session.call_tool(tool, {argument: identifier}))
                    self.assertEqual(len(requests), 1)

    async def test_rejected_credentials_and_mismatched_receipts_are_sanitized(self):
        for role, (tool, argument, identifier) in ROLE_TOOLS.items():
            source = (RUN_FIXTURES.run_receipt(RUN_FIXTURES.SUBMISSION) if role == "researcher"
                      else AUDIT_FIXTURES.archived_receipt())
            wrong = deepcopy(source)
            wrong[argument] = "b" * 32
            responses = iter(((401, {"error": TOKEN}), (403, {"error": TOKEN}),
                              (200, wrong), (200, {"unexpected": TOKEN}), (200, source)))
            with RUN_FIXTURES.endpoint(lambda *_: next(responses)) as (origin, requests):
                async with connected(role, {"ALPHALAB_EVIDENCE_URL": origin,
                                            "ALPHALAB_EVIDENCE_TOKEN": TOKEN}) as session:
                    for _ in range(4):
                        self.assert_clean_error(await session.call_tool(tool, {argument: identifier}))
                    result = await session.call_tool(tool, {argument: identifier})
                    self.assertFalse(result.isError, result.content)
                self.assertEqual(len(requests), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
