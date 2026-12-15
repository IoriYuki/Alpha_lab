"""Offline checks for the optional OpenBB and NautilusTrader cash-entry workflow."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_research_run_tools as transport

ROOT = transport.ROOT
sys.path.insert(0, str(ROOT / "integrations/research_mcp"))
import portfolio_depth
import portfolio_optimizer

BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
TOOL = "research_portfolio_depth"
ENABLE = "ALPHALAB_PORTFOLIO_DEPTH_TOOLS"
ENV = {ENABLE: "1", "PATH": os.environ["PATH"]}
ENGINE = (BINARY.parent / "market-depth/bin/python").is_file()


def cli(*args, binary=BINARY, path=None, success=True):
    with TemporaryDirectory() as work:
        p = subprocess.run([binary, "research-portfolio-depth", *args], cwd=work, capture_output=True,
                           env={"PATH": ENV["PATH"] if path is None else path}, timeout=30)
        if list(Path(work).iterdir()):
            raise AssertionError("depth replay wrote to the request directory")
        if success:
            p.check_returncode()
            return json.loads(p.stdout)
        if p.returncode == 0 or p.stdout:
            raise AssertionError("unexpected depth result")


def project(raw):
    request = raw["request"]
    return portfolio_depth.project_receipt(raw, lambda path, limit: (ROOT / path).read_bytes(),
                                           portfolio_optimizer, request["case"], request["scenario"],
                                           request["capital_minor"])


class PortfolioDepth(unittest.IsolatedAsyncioTestCase):
    def test_closed_inputs_and_preflight_need_no_worker(self):
        plan = cli("--plan-only", path="/nonexistent")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["plan"]["objectives"], ["gmv", "mvo"])
        for args in [(), ("--plan-only", "--scenario", "reference"), ("--case", "random"),
                     ("--case", "gmv", "--capital-minor", "0"),
                     ("--case", "gmv", "--scenario", "custom")]:
            cli(*args, success=False)
        for scenario, reason in (("expired", "use_outside_licensed_window"),
                                 ("late_quote", "incomplete_panel"), ("missing_clock", "incomplete_panel")):
            proof = cli("--case", "gmv", "--scenario", scenario, path="/nonexistent")
            self.assertEqual(project(proof)["reason"], reason)
            self.assertTrue(all(proof[k] is None for k in ("basis", "book", "ledger", "result")))

    async def test_opt_in_only_and_strict_arguments(self):
        with TemporaryFile() as log:
            async with transport.connected({ENABLE: "true"}, log, BINARY) as session:
                self.assertEqual({t.name for t in (await session.list_tools()).tools}, transport.LEGACY_TOOLS)
            async with transport.connected(ENV, log, BINARY) as session:
                tools = {t.name: t for t in (await session.list_tools()).tools}
                self.assertEqual(set(tools), transport.LEGACY_TOOLS | {TOOL})
                self.assertTrue(tools[TOOL].annotations.readOnlyHint)
                for args in ({}, {"case": "custom"}, {"case": "gmv", "scenario": None},
                             {"case": "gmv", "capital_minor": True}, {"case": "mvo", "capital_minor": 0},
                             {"case": "gmv", "prices": []}, {"case": "mvo", "capital_minor": 1_000_000_001}):
                    reply = await session.call_tool(TOOL, args)
                    self.assertTrue(reply.isError, args)
                    self.assertIsNone(reply.structuredContent)
                held = await session.call_tool(TOOL, {"case": "gmv", "scenario": "expired"})
                self.assertEqual(held.structuredContent["reason"], "use_outside_licensed_window")

    def test_missing_environment_never_falls_back_to_plain_estimate(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "alpha-lab"
            shutil.copy(BINARY, binary)
            cli("--case", "gmv", binary=binary, success=False)

    @unittest.skipUnless(ENGINE, "install the optional market-depth environment")
    def test_per_level_fees_ledger_and_unfunded_remainder(self):
        success = cli("--case", "gmv", "--capital-minor", "4810")
        self.assertEqual(success["basis"]["capital_preview"]["estimate"]["cash_minor"], 495)
        self.assertEqual(success["result"], dict(cash_minor=480, marked_positions_minor=[1000, 1500, 1800],
                         nav_minor=4780, notional_minor=4310, fees_minor=20, slippage_minor=10))
        self.assertEqual(success["ledger"]["fill_count"], 4)
        self.assertEqual(success["book"]["versus_preview"],
                         dict(unfilled_at_marks_minor=0, cash_change_minor=-15, fee_change_minor=5))
        self.assertEqual(project(success)["result"], success["result"])
        held = cli("--case", "gmv", "--capital-minor", "4320")
        self.assertIsNone(project(held)["result"])
        order = held["book"]["orders"][2]
        self.assertEqual((order["filled_lots"], order["cancelled_lots"], order["reason"]),
                         (2, 1, "insufficient_cash"))
        self.assertEqual(len(order["matched"]), 2)
        self.assertEqual(len(order["executed"]), 1)
        self.assertEqual(held["ledger"]["fill_count"], 3)
        self.assertEqual(held["book"]["post_fee"]["cash_minor"], 605)
        self.assertEqual(held["book"]["versus_preview"]["unfilled_at_marks_minor"], 600)
        for path, value in ((("ledger", "fill_count"), 4), (("book", "orders", 2, "cancelled_lots"), 0),
                            (("book", "orders", 2, "executed", 0, "fee_minor"), 0),
                            (("admission", "panels", 0), "0"*64), (("result",), held["book"]["post_fee"]),
                            (("deployment_permitted",), True), (("worker_sha256",), "0"*64)):
            changed = copy.deepcopy(held)
            parent = changed
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]] = value
            with self.assertRaises(ValueError, msg=path):
                project(changed)

    @unittest.skipUnless(ENGINE, "install the optional market-depth environment")
    async def test_same_target_different_depth_and_limit(self):
        with TemporaryFile() as log:
            async with transport.connected(ENV, log, BINARY) as session:
                for scenario, booked, reason in (("reference", 7, "executed_turnover"),
                                                 ("thin", 5, "insufficient_liquidity"),
                                                 ("price_limit", 4, "price_limit")):
                    args = {"case": "gmv"} if scenario == "reference" else {"case": "gmv", "scenario": scenario}
                    reply = await session.call_tool(TOOL, args)
                    self.assertFalse(reply.isError)
                    receipt = reply.structuredContent
                    self.assertNotIn("basis", receipt)
                    self.assertEqual(receipt["capital_preview"]["proposed_lots"], [2, 7, 6])
                    self.assertEqual(receipt["reason"], reason)
                    self.assertIsNone(receipt["result"])
                    self.assertEqual(receipt["ledger"]["status"], "verified")
                    delta = receipt["book"]["versus_preview"]
                    self.assertEqual(delta["unfilled_at_marks_minor"], 500 * (7 - booked))
                    self.assertEqual(delta["cash_change_minor"], delta["unfilled_at_marks_minor"]
                                     - receipt["book"]["post_fee"]["slippage_minor"] - delta["fee_change_minor"])
                    b = receipt["book"]["orders"][1]
                    self.assertEqual((b["filled_lots"], b["cancelled_lots"]), (booked, 7 - booked))
                    self.assertEqual(sum(f["quantity"] for f in b["executed"]), 10 * booked)


if __name__ == "__main__":
    unittest.main()
