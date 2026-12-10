"""Exercise closed MCP order audit projection against modified CLI responses."""

import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("order_audit_transport", ROOT / "tests/test_research_run_tools.py")
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
TOOL = "inspect_portfolio_orders"
READ = "ALPHALAB_RESEARCH_READ_TOOLS"
ORDER = "ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"
BASE = {"research_pit_ic", "research_portfolio_replay"}
READ_TOOLS = {"check_data_admission", "list_datasets"}
SECRET = "synthetic-private-mcp-fixture-value"


class OrderAuditWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_is_closed_and_requires_both_explicit_flags(self):
        for read, order in ((None, None), (None, "1"), ("1", None), ("1", "true"), ("1", "1")):
            env = {flag: value for flag, value in ((READ, read), (ORDER, order)) if value is not None}
            with self.subTest(read=read, audit=order), TemporaryFile() as log:
                async with transport.connected(env, log) as session:
                    tools = {item.name: item for item in (await session.list_tools()).tools}
                    expected = BASE | (READ_TOOLS if read == "1" else set())
                    if read == order == "1":
                        expected.add(TOOL)
                    self.assertEqual(set(tools), expected)
                    if TOOL not in tools:
                        continue
                    tool = tools[TOOL]
                    self.assertIs(tool.annotations.readOnlyHint, True)
                    self.assertIs(tool.annotations.openWorldHint, False)
                    self.assertFalse(tool.inputSchema["additionalProperties"])
                    self.assertEqual(tool.inputSchema["properties"], {})
                    for arguments in ({"plan_only": True}, {"input": None}, {"study_key": "other"}):
                        response = await session.call_tool(TOOL, arguments)
                        self.assertTrue(response.isError)
                        self.assertIn("takes no arguments", response.content[0].text)

    async def test_rejects_forged_denominator_intents_amounts_and_proofs(self):
        binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
        with TemporaryDirectory(prefix="order-audit-wire-") as directory:
            work = Path(directory)
            original = subprocess.run(
                [str(binary), "research-order-audit"], cwd=work, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=40, env={"PATH": os.environ.get("PATH", os.defpath)}, check=True,
            )
            self.assertEqual(list(work.iterdir()), [])
            good = json.loads(original.stdout)
            self.assertEqual(good["status"], "audited")
            variants = []
            for change in ("protocol", "source", "case", "intent", "count", "ratio", "known_rate",
                           "evidence", "missing_evidence", "unreached_evidence", "price_cash", "proof",
                           "unknown_amount", "privileged", "extra"):
                value = copy.deepcopy(good)
                case = value["cases"][0]
                if change == "protocol":
                    value["protocol_sha256"] = "0" * 64
                elif change == "source":
                    value["source_sha256"]["settlement"] = "0" * 64
                elif change == "case":
                    case["id"] = "other"
                elif change == "intent":
                    case["orders"][0]["tick_utc_s"] += 1
                elif change == "count":
                    value["summary"]["status_counts"]["unreached"] -= 1
                elif change == "ratio":
                    value["summary"]["confirmed_fill_fraction"] = {"numerator": 6, "denominator": 9}
                elif change == "known_rate":
                    value["summary"]["fully_known_fill_rate"] = value["summary"]["confirmed_fill_fraction"]
                elif change == "evidence":
                    case["orders"][0]["evidence_sha256"] = "0" * 64
                elif change == "missing_evidence":
                    case["orders"][0]["evidence_sha256"] = None
                elif change == "unreached_evidence":
                    value["cases"][1]["orders"][4]["evidence_sha256"] = "0" * 64
                elif change == "price_cash":
                    case["orders"][0]["price_minor"] += 1
                    case["orders"][0]["cash_after_minor"] -= case["orders"][0]["quantity"]
                elif change == "proof":
                    case["ledger_proof"]["input_sha256"] = "0" * 64
                elif change == "unknown_amount":
                    value["cases"][2]["orders"][3]["price_minor"] = 1
                elif change == "privileged":
                    value["real_market_validated"] = True
                else:
                    case["orders"][0]["credential"] = SECRET
                variants.append(value)
            fixture_file = work / "response.json"
            fake = work / "audit-fixture"
            fake.write_text(
                f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
                "if sys.argv[1:] != ['research-order-audit']:\n    raise SystemExit(2)\n"
                f"payload = Path({str(fixture_file)!r}).read_bytes()\n"
                f"if payload == b'failed':\n    print({SECRET!r}, file=sys.stderr)\n    raise SystemExit(7)\n"
                "sys.stdout.buffer.write(payload)\n",
                encoding="utf-8",
            )
            fake.chmod(0o700)
            with TemporaryFile() as log:
                async with transport.connected({READ: "1", ORDER: "1"}, log, fake) as session:
                    fixture_file.write_text(json.dumps(good), encoding="utf-8")
                    response = await session.call_tool(TOOL, {})
                    self.assertFalse(response.isError, response.content)
                    self.assertEqual(response.structuredContent, good)
                    for value in variants:
                        fixture_file.write_text(json.dumps(value), encoding="utf-8")
                        response = await session.call_tool(TOOL, {})
                        self.assertTrue(response.isError)
                        self.assertIsNone(response.structuredContent)
                        self.assertNotIn(SECRET, response.model_dump_json())
                    fixture_file.write_bytes(b"failed")
                    failed = await session.call_tool(TOOL, {})
                    self.assertTrue(failed.isError)
                    self.assertIsNone(failed.structuredContent)
                    self.assertNotIn(SECRET, failed.model_dump_json())


if __name__ == "__main__":
    unittest.main(verbosity=2)
