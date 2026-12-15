"""Offline end-to-end checks through the official MCP 1.29 stdio client.

Run after building the Rust release binary:
    python3 -I -B tests/test_research_mcp.py
Or select an already-built absolute binary using ALPHALAB_TEST_BINARY.
All cases use synthetic fixtures; no server module or evaluator is imported.
"""

from contextlib import asynccontextmanager
from datetime import timedelta
import asyncio
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
TOOLS = ("research_pit_ic", "research_portfolio_replay")
EXAMPLES = ROOT / "examples/research"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fixture(tool):
    if tool == "research_pit_ic":
        directory = EXAMPLES / "pit-ic"
        return {
            name + "_json": (directory / (name + ".synthetic.json")).read_text(encoding="utf-8")
            for name in ("query", "roster", "scores", "prices")
        }
    directory = EXAMPLES / "portfolio"
    return {
        **{
            name + "_json": (directory / (name + ".synthetic.json")).read_text(encoding="utf-8")
            for name in ("query", "scores", "quotes")
        },
        "rosters_json": [
            (directory / f"roster{i}.synthetic.json").read_text(encoding="utf-8")
            for i in range(1, 4)
        ],
    }


def blocked_fixture(tool):
    supplied = fixture(tool)
    query = json.loads(supplied["query_json"])
    if tool == "research_pit_ic":
        scores = json.loads(supplied["scores_json"])
        scores["records"] = [
            row for row in scores["records"]
            if row["key"]["instrument"] != "SYNTHETIC_C_DELISTED_AFTER_300"
        ]
        supplied["scores_json"] = encode(scores)
        query["score_snapshot_sha256"] = digest(supplied["scores_json"])
    else:
        quotes = json.loads(supplied["quotes_json"])
        quotes["records"] = [
            row for row in quotes["records"]
            if not (
                row["key"]["instrument"] == "SYNTHETIC_A"
                and row["key"]["field"] == "mark_minor"
                and row["key"]["period_end_utc_s"] == 410
            )
        ]
        supplied["quotes_json"] = encode(quotes)
        query["quote_snapshot_sha256"] = digest(supplied["quotes_json"])
    supplied["query_json"] = encode(query)
    return supplied


def file_hashes(directory):
    """Only owned synthetic inputs; never read preserved runtime credentials."""
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.rglob("*") if path.is_file()
    }


def runtime_metadata():
    """Detect runtime creation/changes without opening any existing runtime file."""
    result = {}
    for relative in (".ral", "state.sqlite3", "workspace.sqlite3"):
        candidate = ROOT / relative
        if not candidate.exists() and not candidate.is_symlink():
            result[relative] = None
            continue
        paths = [candidate]
        if candidate.is_dir() and not candidate.is_symlink():
            paths.extend(candidate.rglob("*"))
        for path in paths:
            info = path.lstat()
            result[str(path.relative_to(ROOT))] = (
                info.st_mode, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            )
    return result


class ResearchMcpTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
        if not cls.binary.is_absolute() or not cls.binary.is_file():
            raise RuntimeError("Build target/release/alpha-lab or set ALPHALAB_TEST_BINARY to an existing absolute binary")
        if not SERVER.is_file():
            raise RuntimeError("The research MCP stdio server has not been installed in this checkout")

    @asynccontextmanager
    async def connected(self, binary=None):
        before_runtime = runtime_metadata()
        before_examples = {
            "pit-ic": file_hashes(EXAMPLES / "pit-ic"),
            "portfolio": file_hashes(EXAMPLES / "portfolio"),
        }
        with tempfile.TemporaryDirectory(prefix="alphalab-mcp-test-") as temporary:
            working = Path(temporary)
            (working / "state-must-not-open").write_bytes(b"SYNTHETIC MCP preservation sentinel")
            for tool in TOOLS:
                (working / (tool + "-query.json")).write_text(fixture(tool)["query_json"], encoding="utf-8")
            before_files = file_hashes(working)
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-I", "-B", str(SERVER), "--binary", str(binary or self.binary)],
                cwd=working,
                env={"PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE": "1"},
            )
            # The stdio client and its AnyIO cancellation scopes enter/exit in
            # the same test task. Server diagnostics are never protocol output.
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as diagnostics:
                async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
                    async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=60)) as session:
                        initialized = await session.initialize()
                        self.assertTrue(initialized.serverInfo.name)
                        self.assertTrue(initialized.protocolVersion)
                        yield session, working
            self.assertEqual(file_hashes(working), before_files, "MCP changed owned inputs or created a runtime")
            self.assertEqual(
                sorted(str(path.relative_to(working)) for path in working.iterdir()),
                sorted(before_files),
                "MCP left a directory or other artifact in its working directory",
            )
        self.assertEqual(runtime_metadata(), before_runtime, "MCP created or changed checkout runtime state")
        self.assertEqual(file_hashes(EXAMPLES / "pit-ic"), before_examples["pit-ic"])
        self.assertEqual(file_hashes(EXAMPLES / "portfolio"), before_examples["portfolio"])

    def direct_cli(self, tool, supplied, qlib_risk=False):
        with tempfile.TemporaryDirectory(prefix="alphalab-mcp-cli-reference-") as temporary:
            working = Path(temporary)
            state = working / "state-must-not-open"
            state.write_bytes(b"SYNTHETIC CLI reference preservation sentinel")
            command = [str(self.binary), "--state", str(state), tool.replace("_", "-")]
            if qlib_risk:
                command.append("--qlib-risk")
            rosters = [supplied["roster_json"]] if tool == "research_pit_ic" else supplied["rosters_json"]
            for i, text in enumerate(rosters):
                path = working / f"roster{i}.json"
                path.write_text(text, encoding="utf-8")
                path.chmod(0o600)
                command.extend(["--roster", str(path)])
            for name in (("scores", "prices") if tool == "research_pit_ic" else ("scores", "quotes")):
                path = working / (name + ".json")
                path.write_text(supplied[name + "_json"], encoding="utf-8")
                path.chmod(0o600)
                command.extend(["--" + name, str(path)])
            before = file_hashes(working)
            process = subprocess.run(
                command, input=supplied["query_json"].encode("utf-8"),
                cwd=working, capture_output=True, timeout=60, check=False,
                env={"PATH": os.environ.get("PATH", os.defpath)},
            )
            self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(file_hashes(working), before)
            self.assertEqual(len(list(working.iterdir())), len(before), "CLI created runtime state")
            return json.loads(process.stdout)

    def unwrap(self, result):
        self.assertFalse(result.isError, "MCP returned an error for accepted synthetic input")
        structured = result.structuredContent
        json_texts = []
        for content in result.content:
            if content.type == "text":
                try:
                    json_texts.append(json.loads(content.text))
                except (TypeError, json.JSONDecodeError):
                    pass
        if structured is not None:
            self.assertIsInstance(structured, dict)
            for text_value in json_texts:
                self.assertEqual(text_value, structured, "Text and structured MCP receipts differ")
            return structured
        self.assertEqual(len(json_texts), 1, "Expected one complete JSON text receipt")
        self.assertIsInstance(json_texts[0], dict)
        return json_texts[0]

    async def assert_rejected_and_alive(self, session, tool, arguments):
        try:
            result = await session.call_tool(tool, arguments)
        except McpError:
            pass  # Protocol parameter errors and explicit tool errors are both errors.
        else:
            self.assertTrue(result.isError, "Invalid input was not returned as an MCP error")
            self.assertTrue(result.content, "MCP error omitted its diagnostic")
        listed = await session.list_tools()
        self.assertEqual({item.name for item in listed.tools}, set(TOOLS))

    async def test_initialize_lists_only_the_two_research_tools(self):
        async with self.connected() as (session, _):
            listed = await session.list_tools()
            self.assertEqual({item.name for item in listed.tools}, set(TOOLS))
            for tool in listed.tools:
                self.assertEqual(tool.inputSchema["type"], "object")
                self.assertIn("input", tool.inputSchema.get("properties", {}))
                self.assertNotIn("input", tool.inputSchema.get("required", []))

    async def test_default_fixtures_match_complete_real_cli_receipts(self):
        async with self.connected() as (session, _):
            for tool in TOOLS:
                with self.subTest(tool=tool):
                    expected = await asyncio.to_thread(self.direct_cli, tool, fixture(tool))
                    actual = self.unwrap(await session.call_tool(tool))
                    self.assertEqual(actual, expected)
                    self.assertEqual(actual["status"], "computed")
                    self.assertNotIn("qlib_risk", actual)

    async def test_qlib_risk_on_post_fee_marks_including_initial_peak_and_liquidation(self):
        async with self.connected() as (session, _):
            source = fixture(TOOLS[1])
            expected = await asyncio.to_thread(self.direct_cli, TOOLS[1], source, True)
            actual = self.unwrap(await session.call_tool(TOOLS[1], {"qlib_risk": True}))
            self.assertEqual(actual, expected)
            risk = actual["qlib_risk"]
            nav = [2000, 1990, 1790, 1980, 2070]
            self.assertEqual(risk["nav_minor"], nav)
            self.assertEqual(risk["input_sha256"], digest(encode(nav)))
            self.assertEqual(risk["query_sha256"], digest(source["query_json"]))
            self.assertEqual(risk["interval_count"], 4)
            self.assertEqual(risk["status"], "computed")
            self.assertIsNone(risk["annualized_metrics"])
            self.assertIsNone(risk["out_of_sample_metrics"])
            self.assertIs(risk["research_validated"], False)
            self.assertIs(risk["deployment_permitted"], False)
            metrics = risk["metrics"]
            self.assertAlmostEqual(metrics["max_drawdown"], 0.105, places=12)
            self.assertAlmostEqual(metrics["geometric_mean_per_interval"], 1.035**0.25 - 1, places=12)
            returns = [math.log(b / a) for a, b in zip(nav, nav[1:])]
            self.assertAlmostEqual(metrics["sample_log_return_std"], statistics.stdev(returns), places=12)

    async def test_qlib_risk_blocked_replay_and_strict_flag(self):
        async with self.connected() as (session, _):
            for invalid in ("true", 1, None, {}, []):
                await self.assert_rejected_and_alive(session, TOOLS[1], {"qlib_risk": invalid})
            await self.assert_rejected_and_alive(session, TOOLS[0], {"qlib_risk": True})
            args = {"input": blocked_fixture(TOOLS[1]), "qlib_risk": True}
            blocked = self.unwrap(await session.call_tool(TOOLS[1], args))
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(blocked["qlib_risk"]["reason"], "portfolio_blocked")
            self.assertIsNone(blocked["qlib_risk"]["metrics"])
            self.assertNotIn("worker_sha256", blocked["qlib_risk"])

    async def test_risk_receipt_rejects_mismatched_engine_query_nav_and_permissions(self):
        original = await asyncio.to_thread(self.direct_cli, TOOLS[1], fixture(TOOLS[1]), True)
        with tempfile.TemporaryDirectory(prefix="alphalab-risk-receipt-") as directory:
            response = Path(directory) / "reply.json"
            executable = Path(directory) / "fixture"
            executable.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                                  f"print(Path({str(response)!r}).read_text())\n")
            executable.chmod(0o700)
            async with self.connected(binary=executable) as (session, _):
                flags = {"qlib_risk": True}
                for field, replacement in (
                    ("worker_sha256", "0" * 64), ("engine_commit", "0" * 40),
                    ("query_sha256", "0" * 64), ("input_sha256", "0" * 64),
                    ("nav_minor", [2000, 1990, 1790, 1980, 2069]), ("interval_count", 5),
                    ("deployment_permitted", True), ("out_of_sample_metrics", {}),
                    ("metrics", dict(original["qlib_risk"]["metrics"], max_drawdown=0.0)),
                ):
                    altered = copy.deepcopy(original)
                    altered["qlib_risk"][field] = replacement
                    response.write_text(encode(altered))
                    await self.assert_rejected_and_alive(session, TOOLS[1], flags)
                response.write_text(encode(original))
                await self.assert_rejected_and_alive(session, TOOLS[1], {})
                self.assertEqual(self.unwrap(await session.call_tool(TOOLS[1], flags)), original)

    async def test_explicit_complete_inputs_and_repeated_calls_are_identical(self):
        async with self.connected() as (session, _):
            for tool in TOOLS:
                with self.subTest(tool=tool):
                    supplied = fixture(tool)
                    expected = await asyncio.to_thread(self.direct_cli, tool, supplied)
                    first = self.unwrap(await session.call_tool(tool, {"input": supplied}))
                    second = self.unwrap(await session.call_tool(tool, {"input": supplied}))
                    self.assertEqual(first, expected)
                    self.assertEqual(second, first)

    async def test_valid_blocked_inputs_return_normal_receipts_equal_to_cli(self):
        async with self.connected() as (session, _):
            for tool in TOOLS:
                with self.subTest(tool=tool):
                    supplied = blocked_fixture(tool)
                    expected = await asyncio.to_thread(self.direct_cli, tool, supplied)
                    actual = self.unwrap(await session.call_tool(tool, {"input": supplied}))
                    self.assertEqual(actual, expected)
                    self.assertEqual(actual["status"], "blocked")
                    self.assertIsNone(actual["calculation" if tool == "research_pit_ic" else "result"])
                    self.assertTrue(actual["block"]["reason"])
            self.assertEqual(self.unwrap(await session.call_tool(TOOLS[0]))["status"], "computed")

    async def test_wrong_digests_and_unknown_query_fields_are_errors_then_recover(self):
        async with self.connected() as (session, _):
            for tool in TOOLS:
                for mutation in ("wrong_digest", "unknown_field"):
                    with self.subTest(tool=tool, mutation=mutation):
                        supplied = fixture(tool)
                        query = json.loads(supplied["query_json"])
                        if mutation == "wrong_digest":
                            query["score_snapshot_sha256"] = "0" * 64
                        else:
                            query["unapproved_field"] = True
                        supplied["query_json"] = encode(query)
                        await self.assert_rejected_and_alive(session, tool, {"input": supplied})
                expected = await asyncio.to_thread(self.direct_cli, tool, fixture(tool))
                self.assertEqual(self.unwrap(await session.call_tool(tool)), expected)

    async def test_unknown_arguments_paths_and_partial_inputs_cannot_replace_json(self):
        async with self.connected() as (session, working):
            for tool in TOOLS:
                supplied = fixture(tool)
                partial = copy.deepcopy(supplied)
                del partial["scores_json"]
                with_unknown = copy.deepcopy(supplied)
                with_unknown["scores_path"] = str(working / "not-a-source.json")
                path_as_json = copy.deepcopy(supplied)
                # This is an existing valid fixture file, not an arbitrary host
                # path. Interpreting it as a file reference must still fail.
                path_as_json["query_json"] = str(working / (tool + "-query.json"))
                cases = {
                    "unknown_argument": {"input": supplied, "working_directory": str(working)},
                    "unknown_input_field": {"input": with_unknown},
                    "empty_input": {"input": {}},
                    "partial_input": {"input": partial},
                    "path_instead_of_json": {"input": path_as_json},
                    "path_argument": {"query_path": str(working / (tool + "-query.json"))},
                }
                for name, arguments in cases.items():
                    with self.subTest(tool=tool, case=name):
                        await self.assert_rejected_and_alive(session, tool, arguments)
                self.assertEqual(self.unwrap(await session.call_tool(tool))["status"], "computed")

    async def test_oversized_valid_json_is_an_error_and_the_session_remains_usable(self):
        async with self.connected() as (session, _):
            for tool in TOOLS:
                supplied = fixture(tool)
                supplied["query_json"] += " " * (65_537 - len(supplied["query_json"].encode("utf-8")))
                with self.subTest(tool=tool, field="query_json"):
                    await self.assert_rejected_and_alive(session, tool, {"input": supplied})
                supplied = fixture(tool)
                supplied["scores_json"] += " " * (2_000_001 - len(supplied["scores_json"].encode("utf-8")))
                query = json.loads(supplied["query_json"])
                query["score_snapshot_sha256"] = digest(supplied["scores_json"])
                supplied["query_json"] = encode(query)
                with self.subTest(tool=tool, field="scores_json"):
                    await self.assert_rejected_and_alive(session, tool, {"input": supplied})
                self.assertEqual(self.unwrap(await session.call_tool(tool))["status"], "computed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
