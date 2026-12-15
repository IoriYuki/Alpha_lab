"""Independent acceptance of Qlib proposals, post-fee limits, and the opt-in MCP tool."""
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_research_run_tools as transport

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
TOOL = "research_portfolio_optimize"
ENABLE = "ALPHALAB_PORTFOLIO_OPTIMIZER_TOOLS"
ENV = {ENABLE: "1", "PATH": os.environ["PATH"]}
REASONS = {"gmv": None, "mvo": None, "tight_turnover": "executed_turnover",
           "tight_concentration": "post_fee_concentration", "fee_shortfall": "insufficient_cash",
           "zero_capacity": "insufficient_liquidity", "late_quote": "incomplete_panel",
           "infeasible": "turnover_infeasible"}


def cli(*args, path=None, success=True):
    with TemporaryDirectory(prefix="optimizer-cli-") as work:
        state = Path(work) / "unused-state"
        p = subprocess.run([BINARY, "--state", state, "research-portfolio-optimize", *args],
                           cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=35, env={"PATH": os.environ["PATH"] if path is None else path})
        if list(Path(work).iterdir()):
            raise AssertionError("stateless optimization created files")
        if success:
            p.check_returncode()
            return json.loads(p.stdout)
        if p.returncode == 0 or p.stdout:
            raise AssertionError("invalid invocation returned a receipt")


class PortfolioOptimizationTests(unittest.IsolatedAsyncioTestCase):
    def test_plan_needs_no_worker_and_execution_accepts_only_registered_cases(self):
        plan = cli("--plan-only", path="/nonexistent")
        raw = (ROOT / "examples/research/portfolio-optimizer/protocol.synthetic.json").read_bytes()
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["protocol_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(plan["plan"], json.loads(raw))
        self.assertEqual([c["id"] for c in plan["plan"]["cases"]], list(REASONS))
        for args in [(), ("--case", "unregistered"), ("--plan-only", "--case", "mvo"),
                     ("--case", "gmv", "--price", "0")]:
            cli(*args, success=False)
        cli("--case", "gmv", path="/nonexistent", success=False)

    async def test_direct_and_mcp_scenarios_reconcile_to_cash_and_actual_fills(self):
        receipts = {}
        with TemporaryFile() as log:
            async with transport.connected(ENV, log, BINARY) as session:
                tools = {t.name: t for t in (await session.list_tools()).tools}
                self.assertEqual(set(tools), transport.LEGACY_TOOLS | {TOOL})
                self.assertIs(tools[TOOL].annotations.readOnlyHint, True)
                self.assertIs(tools[TOOL].annotations.openWorldHint, False)
                self.assertEqual(tools[TOOL].inputSchema["properties"]["case"]["enum"], list(REASONS))
                for name, reason in REASONS.items():
                    r = await asyncio.to_thread(cli, "--case", name)
                    receipts[name] = r
                    reply = await session.call_tool(TOOL, {"case": name})
                    self.assertFalse(reply.isError, name)
                    self.assertEqual(reply.structuredContent, r)
                    self.assertEqual(json.loads(reply.content[0].text), r)
                    self.assertEqual(r["status"], "blocked" if reason else "computed")
                    self.assertEqual(r["reason"], reason)
                    self.assertEqual(r["result"], None if reason else r["post_fee"])
                    self.assertIs(r["synthetic_only"], True)
                    for key in ("order_submission_permitted", "deployment_permitted", "research_validated"):
                        self.assertIs(r[key], False)
                    self.assertIsNone(r["out_of_sample_metrics"])
                    self.check_fills(r)

        self.assertEqual(receipts["gmv"]["proposal"]["whole_lots"], [0, 1, 1])
        self.assertEqual(receipts["gmv"]["result"]["cash_minor"], 880)
        self.assertEqual(receipts["gmv"]["result"]["nav_minor"], 1980)
        self.assertEqual(receipts["mvo"]["proposal"]["whole_lots"], [1, 1, 0])
        self.assertEqual(receipts["mvo"]["result"]["rebalance_fees_minor"], 0)
        self.assertEqual(receipts["mvo"]["result"]["nav_minor"], 1990)
        # Future execution prices/capacity/availability cannot alter a decision.
        for name in ("tight_concentration", "fee_shortfall", "zero_capacity", "late_quote"):
            self.assertEqual(receipts[name]["inputs"]["solver_input_sha256"],
                             receipts["gmv"]["inputs"]["solver_input_sha256"])
            self.assertEqual(receipts[name]["proposal"], receipts["gmv"]["proposal"])
        tight = receipts["tight_turnover"]
        self.assertLess(tight["proposal"]["stock_weight_change"], .75)
        self.assertAlmostEqual(tight["post_fee"]["gross_turnover"], 1600 / 1990)
        self.assertGreater(tight["post_fee"]["gross_turnover"], .75)
        concentrated = receipts["tight_concentration"]["post_fee"]
        self.assertLess(730 / 1990, .3675)
        self.assertGreater(max(concentrated["weights"]), .3675)
        self.assertEqual(receipts["late_quote"]["failure"]["cells"][0]["reason"], "no_visible_revision")
        for name in ("fee_shortfall", "zero_capacity", "late_quote"):
            self.assertIsNone(receipts[name]["post_fee"])
            self.assertEqual(receipts[name]["ledger"]["fill_count"], 3)
        self.assertIsNone(receipts["infeasible"]["proposal"])
        self.assertNotIn("runtime", receipts["infeasible"])

    def check_fills(self, r):
        self.assertEqual(r["ledger"]["status"], "verified")
        self.assertEqual(r["ledger"]["fill_count"], len(r["simulated_fills"]))
        cash, fees, shares = 2000, 0, {}
        for order in r["simulated_fills"]:
            name, price = order["instrument"], order["price_minor"]
            self.assertEqual((order["quantity"], order["filled_lots"]), (10, 1))
            self.assertGreaterEqual(order["available_lots"], 1)
            direction = 1 if order["side"] == "buy" else -1
            self.assertEqual(order["notional_minor"], 10 * price)
            self.assertEqual(order["fee_minor"], 5)
            cash -= direction * 10 * price + 5
            fees += 5
            shares[name] = shares.get(name, 0) + direction * 10
            self.assertIn(shares[name], (0, 10))
            self.assertEqual(order["cash_after_minor"], cash)
            self.assertGreaterEqual(cash, 0)
            if direction < 0:
                self.assertGreaterEqual(order["execution_utc_s"], order["sellability"]["first_sellable_at_utc_s"])
        if r["post_fee"] is not None:
            post = r["post_fee"]
            amounts = [shares.get(name, 0) * p for name, p in zip(r["inputs"]["instruments"], post["marks_minor"])]
            self.assertEqual(post["positions_minor"], amounts)
            self.assertEqual((cash, fees, cash + sum(amounts)),
                             (post["cash_minor"], post["cumulative_fees_minor"], post["nav_minor"]))

    async def test_disabled_by_default_and_invalid_requests_rejected(self):
        for environment in ({}, {ENABLE: "true"}, {ENABLE: "1"}):
            with TemporaryFile() as log:
                async with transport.connected(environment, log, BINARY) as session:
                    visible = {t.name for t in (await session.list_tools()).tools}
                    self.assertEqual(TOOL in visible, environment.get(ENABLE) == "1")
                    if TOOL in visible:
                        for bad in ({}, {"case": True}, {"case": "../gmv"}, {"case": None},
                                    {"case": "gmv", "weights": [1, 0, 0]}, {"case": "gmv", "limit": 10000},
                                    {"case": "gmv", "capital_minor": True}, {"case": "gmv", "capital_minor": 0},
                                    {"case": "gmv", "capital_minor": 1_000_000_001},
                                    {"case": "late_quote", "capital_minor": 10000}):
                            result = await session.call_tool(TOOL, bad)
                            self.assertTrue(result.isError)
                            self.assertIsNone(result.structuredContent)

    async def test_cash_only_preview_keeps_replay_separate_and_reconciles_fees(self):
        with TemporaryFile() as log:
            async with transport.connected(ENV, log, BINARY) as session:
                for case, capital, lots in (("gmv", 10000, [2, 7, 6]), ("mvo", 10000, [5, 8, 1]),
                                            ("gmv", 900, None)):
                    result = await session.call_tool(TOOL, {"case": case, "capital_minor": capital})
                    self.assertFalse(result.isError)
                    preview = result.structuredContent["capital_preview"]
                    self.assertEqual(preview["proposed_lots"], lots)
                    self.assertFalse(preview["execution_checked"] or preview["order_submission_permitted"])
                    if lots is None:
                        self.assertIsNone(preview["estimate"])
                        self.assertEqual(preview["reason"], "no_initial_whole_lot")
                    else:
                        estimate = preview["estimate"]
                        self.assertEqual(sum(estimate["positions_minor"]) + sum(estimate["fees_minor"])
                                         + estimate["cash_minor"], capital)
                        self.assertEqual(estimate["quantities"], [10 * q for q in lots])

    async def test_unsupported_binary_never_falls_back_to_default_replay(self):
        with TemporaryDirectory() as work, TemporaryFile() as log:
            binary = Path(work) / "prior"
            binary.write_text(f"#!{sys.executable} -I\nimport sys\n"
                              "sys.exit(\"unrecognized subcommand 'research-portfolio-optimize'\")\n")
            binary.chmod(0o700)
            prior = os.environ.get("ALPHALAB_PRIOR_OPTIMIZER_BINARY")
            for executable in [binary] + ([Path(prior)] if prior else []):
                async with transport.connected(ENV, log, executable) as session:
                    result = await session.call_tool(TOOL, {"case": "gmv"})
                    self.assertTrue(result.isError)
                    self.assertIsNone(result.structuredContent)
                    self.assertIn("unavailable", result.content[0].text)

    async def test_tampered_or_wrong_case_receipt_is_never_released(self):
        expected = await asyncio.to_thread(cli, "--case", "tight_turnover")
        with TemporaryDirectory() as work, TemporaryFile() as log:
            source = Path(work) / "fixture.json"
            binary = Path(work) / "fixture"
            binary.write_text(f"#!{sys.executable} -I\nfrom pathlib import Path\nprint(Path({str(source)!r}).read_text())\n")
            binary.chmod(0o700)
            async with transport.connected(ENV, log, binary) as session:
                for path, replacement in (
                    (("worker_sha256",), "0" * 64), (("protocol_sha256",), "1" * 64),
                    (("runtime", "scipy"), "unverified"), (("runtime", "python"), "unverified"),
                    (("order_submission_permitted",), True), (("status",), "computed"),
                    (("inputs", "decision_utc_s"), 411), (("ledger", "fill_count"), 10),
                    (("proposal", "weights"), [.27, .36, .37]), (("proposal", "whole_lots"), [0, 1, 2]),
                    (("simulated_fills", 0, "cash_after_minor"), 1000), (("post_fee", "cash_minor"), 1000),
                    (("result",), expected["post_fee"]), (("unexpected",), "synthetic-private-field"),
                ):
                    changed = copy.deepcopy(expected)
                    parent = changed
                    for key in path[:-1]:
                        parent = parent[key]
                    parent[path[-1]] = replacement
                    source.write_text(json.dumps(changed))
                    rejected = await session.call_tool(TOOL, {"case": "tight_turnover"})
                    self.assertTrue(rejected.isError, path)
                    self.assertIsNone(rejected.structuredContent)
                    self.assertNotIn("synthetic-private-field", rejected.model_dump_json())
                source.write_text(json.dumps(expected))
                self.assertTrue((await session.call_tool(TOOL, {"case": "gmv"})).isError)
                self.assertEqual((await session.call_tool(TOOL, {"case": "tight_turnover"})).structuredContent,
                                 expected)


if __name__ == "__main__":
    unittest.main()
