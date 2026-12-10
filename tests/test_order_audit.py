"""Independent CLI/official MCP acceptance for a fixed order denominator.

The oracle reads the frozen portfolio documents and performs its own integer
cash/fee arithmetic. It does not import the Rust or MCP audit implementation.
All execution and any test capability live in disposable directories.
"""

from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab"))
SOURCE = ROOT / "examples/research/portfolio"
PROTOCOL = ROOT / "examples/research/order-audit/protocol.synthetic.json"
SERVER = ROOT / "integrations/research_mcp/server.py"
SLOTS = ("query", "scores", "quotes", "roster1", "roster2", "roster3", "settlement")
PROTOCOL_SHA = "2b92c774249e6ed289cd78b48146a6caab5702720885394af858e046e4efdc58"
STATUSES = ("filled", "rejected", "unknown", "unreached", "unassessed")
CASES = ("reference", "zero_capacity", "missing_ask")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def snapshot(directory):
    return {str(path.relative_to(directory)): None if path.is_dir() else sha(path.read_bytes())
            for path in sorted(directory.rglob("*"))}


def frozen_sources():
    return {slot: (SOURCE / f"{slot}.synthetic.json").read_bytes() for slot in SLOTS}


def visible(records, instrument, field, period, cutoff):
    """This fixture has exactly one revision, checked independently here."""
    matches = [record for record in records if record["key"] == {
        "instrument": instrument, "field": field, "period_end_utc_s": period}]
    if not matches:
        return None
    assert len(matches) == 1 and matches[0]["revision"] == 1
    value = matches[0]
    assert value["state"] == "value"
    assert value["published_at_utc_s"] <= cutoff and value["received_at_utc_s"] <= cutoff
    return value["value"]


def independent_schedule(raw):
    query = json.loads(raw["query"])
    scores = json.loads(raw["scores"])["records"]
    calendar = json.loads(raw["settlement"])
    assert query["score_snapshot_sha256"] == sha(raw["scores"])
    assert query["quote_snapshot_sha256"] == sha(raw["quotes"])
    assert calendar["universe_id"] == query["universe_id"]
    held, acquired, schedule = set(), {}, []
    trading_days = [day for day in calendar["days"] if day["sessions"]]

    def market_day(tick):
        matches = [(index, day) for index, day in enumerate(trading_days)
                   if day["from_utc_s"] <= tick < day["until_utc_s"]]
        assert len(matches) == 1
        index, day = matches[0]
        assert any(session["open_utc_s"] <= tick < session["close_utc_s"] for session in day["sessions"])
        return index

    def order(instrument, side, period, tick):
        current_day = market_day(tick)
        rules = [rule for rule in calendar["rules"]
                 if rule["effective_from_utc_s"] <= tick < rule["effective_until_utc_s"]]
        assert len(rules) == 1
        if side == "buy":
            acquired[instrument] = current_day
        else:
            assert current_day - acquired[instrument] >= rules[0]["sell_lag_trading_days"]
        schedule.append({"ordinal": len(schedule) + 1, "period": period, "tick_utc_s": tick,
                         "instrument": instrument, "side": side})

    for number, period in enumerate(query["periods"], 1):
        roster_raw = raw[f"roster{number}"]
        assert period["roster_sha256"] == sha(roster_raw)
        roster = json.loads(roster_raw)
        decision = period["decision_utc_s"]
        assert roster["effective_from_utc_s"] <= decision < roster["effective_until_utc_s"]
        assert roster["published_at_utc_s"] <= decision and roster["received_at_utc_s"] <= decision
        ranked = sorted(roster["members"], key=lambda instrument: (
            -visible(scores, instrument, query["score_field"], period["score_period_end_utc_s"], decision), instrument))
        targets = set(ranked[:query["top_k"]])
        for instrument in sorted(held - targets):
            order(instrument, "sell", number, period["execution_utc_s"])
        for instrument in sorted(targets - held):
            order(instrument, "buy", number, period["execution_utc_s"])
        held = targets
    for instrument in sorted(held):
        order(instrument, "sell", None, query["liquidation_utc_s"])
    return schedule


def independent_case(raw, case):
    query = json.loads(raw["query"])
    quotes = json.loads(raw["quotes"])
    if case == "zero_capacity":
        selected = [row for row in quotes["records"] if row["key"] == {
            "instrument": "SYNTHETIC_C", "field": "ask_lots", "period_end_utc_s": 510}]
        assert len(selected) == 1 and selected[0]["value"] == 1
        selected[0]["value"] = 0
    elif case == "missing_ask":
        old_count = len(quotes["records"])
        quotes["records"] = [row for row in quotes["records"] if row["key"] != {
            "instrument": "SYNTHETIC_C", "field": "ask_minor", "period_end_utc_s": 510}]
        assert len(quotes["records"]) == old_count - 1
    else:
        assert case == "reference"
    quote_bytes = raw["quotes"] if case == "reference" else canonical(quotes)
    query["quote_snapshot_sha256"] = sha(quote_bytes)
    query["settlement_sha256"] = sha(raw["settlement"])
    quantity = query["lot_size"] * query["lots"]
    cash, stopped, rows = query["initial_cash_minor"], False, []
    for scheduled in independent_schedule(raw):
        row = {**scheduled, "status": "unreached", "reason": "earlier_order_blocked",
               "quantity": None, "price_minor": None, "fee_minor": None, "cash_after_minor": None}
        if not stopped:
            buy = scheduled["side"] == "buy"
            prefix = "ask" if buy else "bid"
            instrument, tick = scheduled["instrument"], scheduled["tick_utc_s"]
            price = visible(quotes["records"], instrument, prefix + "_minor", tick, tick)
            capacity = visible(quotes["records"], instrument, prefix + "_lots", tick, tick)
            if price is None or capacity is None:
                row.update(status="unknown", reason="incomplete_panel")
                stopped = True
            elif capacity < query["lots"]:
                row.update(status="rejected", reason="insufficient_liquidity")
                stopped = True
            else:
                assert type(price) is int and price > 0
                notional = quantity * price
                fee_bps = query["buy_fee_bps"] if buy else query["sell_fee_bps"]
                fee = max(query["minimum_fee_minor"], (notional * fee_bps + 5000) // 10000)
                cash += -(notional + fee) if buy else notional - fee
                assert cash >= 0
                row.update(status="filled", reason=None, quantity=quantity, price_minor=price,
                           fee_minor=fee, cash_after_minor=cash)
        rows.append(row)
    return {"query_bytes": canonical(query), "quote_bytes": quote_bytes, "orders": rows}


class OrderAuditTests(unittest.IsolatedAsyncioTestCase):
    observations = {}

    @classmethod
    def setUpClass(cls):
        if not BINARY.is_absolute() or not BINARY.is_file():
            raise RuntimeError("Select a frozen absolute ALPHALAB_TEST_BINARY")

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("ALPHALAB_ORDER_AUDIT_REPORT")
        if target:
            Path(target).write_text(json.dumps({"scope": "isolated_order_audit_acceptance",
                "binary": str(BINARY), "binary_sha256": sha(BINARY.read_bytes()),
                "cases": cls.observations, "scientific_validation": False,
                "real_model_calls": 0}, ensure_ascii=False, indent=2) + "\n")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="alphalab-order-audit-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.work = self.root / "cwd"
        self.work.mkdir()
        self.state = self.work / "state-must-not-open"
        self.state.write_bytes(b"Not a runtime database; fixed audit must not open state.\n")
        self.raw = frozen_sources()
        self.protocol_raw = PROTOCOL.read_bytes()
        self.path_override = None

    def environment(self, workerless):
        path = str(self.root / "absent-python") if workerless else os.environ.get("PATH", os.defpath)
        return {"PATH": self.path_override if self.path_override is not None else path}

    def cli(self, *arguments, workerless=False):
        before = snapshot(self.work)
        result = subprocess.run([str(BINARY), "--state", str(self.state), "research-order-audit", *arguments],
                                input=b"", capture_output=True, timeout=60, cwd=self.work,
                                env=self.environment(workerless), check=False)
        self.assertEqual(snapshot(self.work), before)
        self.assertEqual(frozen_sources(), self.raw)
        self.assertEqual(PROTOCOL.read_bytes(), self.protocol_raw)
        return result

    @asynccontextmanager
    async def client(self, *, workerless=False, enabled=True, read_enabled=True):
        settings = self.environment(workerless)
        if enabled:
            settings["ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"] = "1"
        if read_enabled:
            settings["ALPHALAB_RESEARCH_READ_TOOLS"] = "1"
        before = snapshot(self.work)
        parameters = StdioServerParameters(command=sys.executable,
            args=["-I", "-B", str(SERVER), "--binary", str(BINARY)], env=settings, cwd=self.work)
        with tempfile.TemporaryFile() as log:
            async with stdio_client(parameters, errlog=log) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session:
                    await session.initialize()
                    yield session
        self.assertEqual(snapshot(self.work), before)

    def decoded(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        self.assertIsInstance(response.structuredContent, dict)
        self.assertEqual([json.loads(block.text) for block in response.content if block.type == "text"], [response.structuredContent])
        return response.structuredContent

    def assert_protocol(self):
        self.assertEqual(sha(self.protocol_raw), PROTOCOL_SHA)
        protocol = json.loads(self.protocol_raw)
        self.assertEqual(protocol["source_sha256"], {slot: sha(raw) for slot, raw in self.raw.items()})
        self.assertEqual(protocol["orders"], independent_schedule(self.raw))
        self.assertEqual([case["id"] for case in protocol["cases"]], list(CASES))
        for case in protocol["cases"]:
            expected = independent_case(self.raw, case["id"])
            self.assertEqual(case["query_sha256"], sha(expected["query_bytes"]))
            self.assertEqual(case["quotes_sha256"], sha(expected["quote_bytes"]))
        self.assertEqual([row["cash_after_minor"] for row in independent_case(self.raw, "reference")["orders"]],
                         [995, 490, 1385, 580, 1225, 2070])
        return protocol

    def assert_summary(self, value, counts, denominator):
        self.assertEqual(sum(counts.values()), denominator)
        self.assertEqual(value["status_counts"], counts)
        fraction = {"numerator": counts["filled"], "denominator": denominator}
        self.assertEqual(value["confirmed_fill_fraction"], None if counts["unassessed"] == denominator else fraction)
        self.assertEqual(value["fully_known_fill_rate"],
                         None if counts["unknown"] or counts["unreached"] or counts["unassessed"] else fraction)

    def expected_worker_sha(self):
        raw = (b'"""\n' + (ROOT / "third_party/qlib/LICENSE").read_bytes() + b'"""\n'
               + (ROOT / "workers/qlib_cost/position.py").read_bytes() + b'\n'
               + (ROOT / "workers/qlib_cost/adapter.py").read_bytes() + b'\n'
               + b"import json, sys\njob = json.load(sys.stdin)\n"
               + b"print(json.dumps(run_ledger(job['initial_cash'], job['fills']), allow_nan=False))\n")
        return sha(raw)

    def assert_receipt(self, receipt, *, unassessed=False, unavailable_cases=()):
        protocol = self.assert_protocol()
        unavailable_cases = set(CASES) if unassessed else set(unavailable_cases)
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["scope"], "synthetic_order_constraint_audit")
        self.assertEqual(receipt["policy_version"], "fixed-order-denominator-v1")
        self.assertEqual(receipt["provenance"], "RECONSTRUCTED_FROM_CHAT")
        self.assertEqual(receipt["protocol_sha256"], PROTOCOL_SHA)
        self.assertEqual(receipt["source_sha256"], protocol["source_sha256"])
        self.assertEqual(receipt["status"], "partial" if unavailable_cases else "audited")
        self.assertIs(receipt["synthetic_only"], True)
        for field in ("real_market_validated", "research_validated", "deployment_permitted"):
            self.assertIs(receipt[field], False)
        self.assertEqual([case["id"] for case in receipt["cases"]], list(CASES))
        aggregate = dict.fromkeys(STATUSES, 0)
        for case in receipt["cases"]:
            unavailable = case["id"] in unavailable_cases
            expected = independent_case(self.raw, case["id"])
            self.assertEqual(case["query_sha256"], sha(expected["query_bytes"]))
            self.assertEqual(case["quotes_sha256"], sha(expected["quote_bytes"]))
            self.assertEqual(len(case["orders"]), 6)
            self.assertEqual(case["replay_status"], "unassessed" if unavailable else
                             "computed" if case["id"] == "reference" else "blocked")
            counts = dict.fromkeys(STATUSES, 0)
            for actual, row in zip(case["orders"], expected["orders"], strict=True):
                if unavailable:
                    row = {**row, "status": "unassessed", "reason": "replay_unavailable",
                           "quantity": None, "price_minor": None, "fee_minor": None, "cash_after_minor": None}
                self.assertEqual({key: actual[key] for key in row}, row)
                self.assertEqual(set(actual), set(row) | {"evidence_sha256"})
                if actual["status"] in ("unassessed", "unreached"):
                    self.assertIsNone(actual["evidence_sha256"])
                else:
                    self.assertRegex(actual["evidence_sha256"], r"^[0-9a-f]{64}$")
                counts[actual["status"]] += 1
                aggregate[actual["status"]] += 1
            self.assert_summary(case, counts, 6)
            if unavailable:
                self.assertIsNone(case["ledger_proof"])
            else:
                fills = [{"instrument": row["instrument"], "side": row["side"], "quantity": row["quantity"],
                          "price": row["price_minor"], "fee": row["fee_minor"]}
                         for row in expected["orders"] if row["status"] == "filled"]
                worker_input = {"initial_cash": json.loads(self.raw["query"])["initial_cash_minor"], "fills": fills}
                self.assertEqual(case["ledger_proof"], {"status": "verified", "fill_count": len(fills),
                    "engine": "qlib.backtest.position.Position.update_order",
                    "engine_commit": protocol["engine_commit"], "input_sha256": sha(canonical(worker_input)),
                    "worker_sha256": self.expected_worker_sha()})
            for field in ("net_return", "gross_return", "ending_cash_minor", "total_fees_minor", "performance"):
                self.assertNotIn(field, case)
        self.assert_summary(receipt["summary"], aggregate, 18)
        if unavailable_cases == set(CASES):
            expected_counts = {"filled": 0, "rejected": 0, "unknown": 0, "unreached": 0, "unassessed": 18}
        elif unavailable_cases == {"reference"}:
            expected_counts = {"filled": 6, "rejected": 1, "unknown": 1, "unreached": 4, "unassessed": 6}
        else:
            self.assertEqual(unavailable_cases, set())
            expected_counts = {"filled": 12, "rejected": 1, "unknown": 1, "unreached": 4, "unassessed": 0}
        self.assertEqual(aggregate, expected_counts)

    def portfolio_cli(self, *, case="reference", settlement=True, workerless=False):
        directory = self.root / ("reference-" + case + ("-settled" if settlement else "-legacy"))
        directory.mkdir()
        expected = independent_case(self.raw, case)
        query = expected["query_bytes"] if settlement else self.raw["query"]
        quote_path = directory / "quotes.json"
        quote_path.write_bytes(expected["quote_bytes"])
        args = [str(BINARY), "--state", str(self.state), "research-portfolio-replay"]
        for slot in ("roster1", "roster2", "roster3"):
            args += ["--roster", str(SOURCE / (slot + ".synthetic.json"))]
        args += ["--scores", str(SOURCE / "scores.synthetic.json"), "--quotes", str(quote_path)]
        if settlement:
            args += ["--settlement", str(SOURCE / "settlement.synthetic.json")]
        before = snapshot(self.work)
        completed = subprocess.run(args, input=query, capture_output=True, timeout=25, cwd=self.work,
                                   env=self.environment(workerless), check=False)
        self.assertEqual(snapshot(self.work), before)
        return self.decoded(completed)

    async def test_cli_and_mcp_match_independent_orders_and_reconciled_prefixes(self):
        original = self.decoded(self.cli())
        self.assert_receipt(original)
        async with self.client() as session:
            actual = self.unwrap(await session.call_tool("inspect_portfolio_orders", {}))
            self.assert_receipt(actual)
            self.assertEqual(actual, original)
        # Public replay compatibility and canonical evidence binding are checked
        # separately from the independent numerical/denominator oracle above.
        settled = self.portfolio_cli()
        self.assertEqual(settled["status"], "computed")
        executions = settled["result"]["executions"]
        self.assertEqual(len(executions), 6)
        for case in original["cases"]:
            for row in case["orders"]:
                if row["status"] == "filled":
                    self.assertEqual(row["evidence_sha256"], sha(canonical(executions[row["ordinal"] - 1])))
            if case["id"] != "reference":
                rejected = self.portfolio_cli(case=case["id"], workerless=True)
                self.assertEqual(rejected["status"], "blocked")
                self.assertIsNone(rejected["result"])
                self.assertEqual(case["orders"][3]["evidence_sha256"], sha(canonical(rejected["block"])))
        legacy = self.portfolio_cli(settlement=False)
        self.assertEqual(legacy["status"], "computed")
        self.assertNotIn("settlement", legacy)
        self.assertEqual(legacy["policy_version"], "synthetic-fixed-lots-top-k-v1")
        self.assertEqual(legacy["result"]["ending_cash_minor"], 2070)
        self.assertEqual(legacy["result"]["total_fees_minor"], 30)
        self.assertEqual(legacy["result"]["net_pnl_minor"], 70)
        self.assertEqual(legacy["result"]["gross_pnl_minor"], 100)
        self.assertEqual(legacy["result"]["ledger"], settled["result"]["ledger"])
        self.assertEqual(frozen_sources(), self.raw)
        self.observations["normal_cli_mcp"] = {"receipt": original, "mcp_equal_to_cli": True,
            "independent_order_cash_after": [995, 490, 1385, 580, 1225, 2070],
            "original_cli_policy": legacy["policy_version"], "original_cli_ledger": legacy["result"]["ledger"],
            "successful_reconciliation_receipts": 8,
            "receipt_count_scope": "three per new CLI and MCP, one settled reference, one legacy compatibility replay; not an OS process counter",
            "state_unchanged": True}

    async def test_missing_python_keeps_all_eighteen_intents_unassessed(self):
        receipt = self.decoded(self.cli(workerless=True))
        self.assert_receipt(receipt, unassessed=True)
        async with self.client(workerless=True) as session:
            actual = self.unwrap(await session.call_tool("inspect_portfolio_orders", {}))
            self.assertEqual(actual, receipt)
            self.assert_receipt(actual, unassessed=True)
        self.observations["missing_python"] = {"receipt": receipt, "actual_numerical_worker_invocations": 0,
                                               "state_unchanged": True}

    async def test_one_unavailable_worker_does_not_erase_other_paths_or_denominators(self):
        directory = self.root / "trusted-first-worker-failure"
        directory.mkdir()
        marker = directory / "calls"
        wrapper = directory / "python3"
        wrapper.write_text(f"#!{sys.executable}\nimport os,pathlib,sys\n" +
                           f"marker=pathlib.Path({str(marker)!r})\n" +
                           "count=int(marker.read_text()) if marker.exists() else 0\n" +
                           "marker.write_text(str(count+1))\n" +
                           "if count == 0: raise SystemExit(7)\n" +
                           f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n")
        wrapper.chmod(0o700)
        self.path_override = str(directory)
        try:
            receipt = self.decoded(self.cli())
        finally:
            self.path_override = None
        self.assertEqual(marker.read_text(), "3")
        self.assert_receipt(receipt, unavailable_cases={"reference"})
        self.assertEqual(receipt["summary"]["confirmed_fill_fraction"], {"numerator": 6, "denominator": 18})
        self.assertIsNone(receipt["summary"]["fully_known_fill_rate"])
        self.observations["one_worker_unavailable"] = {"receipt": receipt, "worker_launches": 3,
            "injected_exit_seven": 1, "actual_qlib_worker_executions": 2, "state_unchanged": True}

    async def test_plan_is_frozen_and_requires_no_python_or_state(self):
        self.assert_protocol()
        result = self.cli("--plan-only", workerless=True)
        plan = self.decoded(result)
        self.assertEqual(plan["scope"], "synthetic_order_constraint_plan")
        self.assertEqual(plan["protocol_sha256"], PROTOCOL_SHA)
        self.assertEqual(plan["protocol"], json.loads(self.protocol_raw))
        self.assertEqual(self.cli("--plan-only", workerless=True).stdout, result.stdout)
        self.observations["plan_only"] = {"plan": plan, "actual_numerical_worker_invocations": 0,
                                          "state_unchanged": True}

    async def test_mcp_requires_both_flags_and_rejects_caller_data_or_commands(self):
        base = {"research_pit_ic", "research_portfolio_replay"}
        for enabled, read_enabled in ((False, False), (True, False), (False, True), (True, True)):
            async with self.client(workerless=True, enabled=enabled, read_enabled=read_enabled) as session:
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                expected = base | ({"check_data_admission", "list_datasets"} if read_enabled else set())
                if enabled and read_enabled:
                    expected.add("inspect_portfolio_orders")
                self.assertEqual(set(tools), expected)
                if "inspect_portfolio_orders" not in tools:
                    continue
                tool = tools["inspect_portfolio_orders"]
                self.assertIs(tool.annotations.readOnlyHint, True)
                self.assertIs(tool.annotations.destructiveHint, False)
                self.assertIs(tool.annotations.openWorldHint, False)
                self.assertEqual(tool.inputSchema.get("properties", {}), {})
                self.assertIs(tool.inputSchema["additionalProperties"], False)
                for body in ({"path": "/etc/passwd"}, {"url": "https://example.invalid"}, {"query_json": "{}"},
                             {"case": "reference"}, {"binary": "/bin/true"}, {"plan_only": True},
                             {"owner": "forged-owner"}, {"token": "synthetic-not-a-grant"}):
                    response = await session.call_tool("inspect_portfolio_orders", body)
                    self.assertTrue(response.isError)
                    self.assertIsNone(response.structuredContent)
        for args in (("--query", "/etc/passwd"), ("--case", "reference"), ("--binary", "/bin/true")):
            result = self.cli(*args, workerless=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
        self.observations["closed_interface"] = {"inventory_configurations": 4, "rejected_mcp_inputs": 8,
                                                 "rejected_cli_inputs": 3, "state_unchanged": True}


if __name__ == "__main__":
    unittest.main(verbosity=2)
