"""Official SDK and closed-projection checks for optional upstream metering.

Uses only the bundled synthetic comparison and trusted local failure scripts.
Run: python3 -I -B tests/test_upstream_metering_mcp.py
"""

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
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
FIXTURE = ROOT / "examples/research/qlib/ic.synthetic.json"
spec = importlib.util.spec_from_file_location("_upstream_metering_projection", SERVER)
API = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = API
spec.loader.exec_module(API)


@asynccontextmanager
async def connected(binary=BINARY):
    parameters = StdioServerParameters(command=sys.executable,
        args=["-I", "-B", str(SERVER), "--binary", str(binary)],
        env={"ALPHALAB_BASELINE_TOOLS": "1"})
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log:
        async with stdio_client(parameters, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=40)) as session:
                await session.initialize()
                yield session


def fixture_usage():
    arm = {"state": "exited", "exit_code": 0, "wall_ns": 12, "user_cpu_us": 1, "system_cpu_us": 0}
    return {"method": "linux_wait4", "cpu_scope": "child_and_descendants_it_reaped",
            "wall_scope": "monotonic_before_launch_through_observed_reap",
            "arms": {"baseline": dict(arm), "current": dict(arm)}}


class UpstreamMeteringMcpTests(unittest.IsolatedAsyncioTestCase):
    def content(self, result):
        self.assertEqual([json.loads(item.text) for item in result.content], [result.structuredContent])
        return result.structuredContent

    async def test_real_measurement_and_default_tool_compatibility(self):
        async with connected() as session:
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            self.assertEqual(set(tools), {"research_pit_ic", "research_portfolio_replay", "compare_upstream_fixture"})
            schema = tools["compare_upstream_fixture"].inputSchema
            self.assertEqual(set(schema["properties"]), {"measure_resources"})
            self.assertEqual(schema["properties"]["measure_resources"]["type"], "boolean")
            self.assertIs(schema["additionalProperties"], False)
            plain = await session.call_tool("compare_upstream_fixture", {})
            disabled = await session.call_tool("compare_upstream_fixture", {"measure_resources": False})
            measured = await session.call_tool("compare_upstream_fixture", {"measure_resources": True})
            for reply in (plain, disabled, measured):
                self.assertFalse(reply.isError, reply.content)
                self.content(reply)
            self.assertNotIn("resource_usage", plain.structuredContent)
            self.assertEqual(plain.structuredContent, disabled.structuredContent)
            result = measured.structuredContent
            self.assertEqual({key: value for key, value in result.items() if key != "resource_usage"}, plain.structuredContent)
            self.assertEqual(result["input_sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
            self.assertEqual(result["status"], "matched")
            for usage in result["resource_usage"]["arms"].values():
                self.assertEqual((usage["state"], usage["exit_code"]), ("exited", 0))
                for field in ("wall_ns", "user_cpu_us", "system_cpu_us"):
                    self.assertIs(type(usage[field]), int)
                    self.assertGreaterEqual(usage[field], 0)
            self.assertIs(result["research_validated"], False)
            self.assertIs(result["deployment_permitted"], False)

    async def test_bad_arguments_do_not_launch_and_real_failure_keeps_safe_usage(self):
        with tempfile.TemporaryDirectory(prefix="alphalab-upstream-sdk-failure-") as directory:
            root = Path(directory)
            marker = root / "called"
            binary = root / "trusted-failure"
            binary.write_text("#!" + sys.executable + "\nfrom pathlib import Path\nimport sys\n"
                              "Path(" + repr(str(marker)) + ").write_text('called')\n"
                              "sys.stderr.write('private-test-diagnostic-never-forward')\nraise SystemExit(7)\n")
            binary.chmod(0o700)
            async with connected(binary) as session:
                for value in (None, 0, 1, "true", "false", [], {}):
                    reply = await session.call_tool("compare_upstream_fixture", {"measure_resources": value})
                    self.assertTrue(reply.isError)
                    self.assertIsNone(reply.structuredContent)
                for arguments in ({"path": "/tmp/test"}, {"command": "test"},
                                  {"measure_resources": True, "binary": str(binary)}):
                    reply = await session.call_tool("compare_upstream_fixture", arguments)
                    self.assertTrue(reply.isError)
                    self.assertIsNone(reply.structuredContent)
                self.assertFalse(marker.exists())
                result = await session.call_tool("compare_upstream_fixture", {"measure_resources": True})
                self.assertTrue(result.isError)
                receipt = self.content(result)
                self.assertTrue(marker.exists())
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(receipt["error"], "current_execution_failed")
                self.assertEqual(receipt["input_sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
                self.assertEqual(receipt["resource_usage"]["arms"]["baseline"]["exit_code"], 0)
                self.assertEqual(receipt["resource_usage"]["arms"]["current"]["exit_code"], 7)
                self.assertIs(receipt["research_validated"], False)
                self.assertIs(receipt["deployment_permitted"], False)
                self.assertNotIn("private-test-diagnostic", result.model_dump_json())
                old_failure = await session.call_tool("compare_upstream_fixture", {})
                self.assertTrue(old_failure.isError)
                self.assertIsNone(old_failure.structuredContent)

    def test_measurement_projection_rejects_invented_or_inconsistent_usage(self):
        good = fixture_usage()
        self.assertEqual(API.project_upstream_usage(good, completed=True), good)
        invalid = []
        for field, value in (("method", "untrusted"), ("cpu_scope", "global_cpu"), ("wall_scope", "unknown")):
            bad = deepcopy(good)
            bad[field] = value
            invalid.append(bad)
        for field, value in (("wall_ns", True), ("user_cpu_us", -1), ("system_cpu_us", None),
                             ("wall_ns", 2**53), ("exit_code", False), ("state", "running")):
            bad = deepcopy(good)
            bad["arms"]["current"][field] = value
            invalid.append(bad)
        incomplete = deepcopy(good)
        incomplete["arms"]["current"] = {"state": "not_started", "exit_code": None,
                                         "wall_ns": None, "user_cpu_us": None, "system_cpu_us": None}
        self.assertEqual(API.project_upstream_usage(incomplete), incomplete)
        with self.assertRaises(ValueError):
            API.project_upstream_usage(incomplete, completed=True)
        invented = deepcopy(incomplete)
        invented["arms"]["current"]["wall_ns"] = 0
        invalid.append(invented)
        out_of_order = deepcopy(good)
        out_of_order["arms"]["baseline"]["exit_code"] = 7
        invalid.append(out_of_order)
        for usage in invalid:
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                API.project_upstream_usage(usage)
        sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        failed = {"error": "current_execution_failed", "input_sha256": sha, "resource_usage": deepcopy(good),
                  "synthetic_only": True, "controlled_baseline_study": "NOT_RUN",
                  "research_validated": False, "deployment_permitted": False}
        failed["resource_usage"]["arms"]["current"]["exit_code"] = 7
        self.assertEqual(API.project_upstream_failure(failed, sha)["error"], "current_execution_failed")
        for earlier_error in ("incompatible_factor_coverage", "current_binary_unavailable"):
            with self.subTest(earlier_error=earlier_error), self.assertRaises(ValueError):
                API.project_upstream_failure({**failed, "error": earlier_error}, sha)
        for field, value in (("error", "secret arbitrary diagnostic"), ("input_sha256", "0" * 64),
                             ("research_validated", 0), ("deployment_permitted", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                API.project_upstream_failure({**failed, field: value}, sha)


if __name__ == "__main__":
    unittest.main(verbosity=2)
