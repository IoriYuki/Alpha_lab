"""Offline checks of pinned Qlib Position reuse on synthetic executed fills."""

import ast
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "third_party/qlib/qlib/backtest/position.py"
EXTRACTED = ROOT / "workers/qlib_cost/position.py"
ADAPTER = ROOT / "workers/qlib_cost/adapter.py"
COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
BLOB_SHA = "e6f46279f3bf524fc3de64e6ec1f18bd657f1aac"
SOURCE_SHA256 = "b91246317db2eb6fefccc307441850ce919d93d3d69961120211b076d8485c26"
SCRIPT = EXTRACTED.read_text() + "\n" + ADAPTER.read_text()
NAMESPACE = {"__name__": "qlib_cost_offline_test"}
exec(compile(SCRIPT, "fixed_qlib_cost_worker", "exec"), NAMESPACE)
run_ledger = NAMESPACE["run_ledger"]
Position = NAMESPACE["Position"]


def fill(instrument="SYN_A", side="buy", quantity=10, price=1000, fee=10):
    return dict(instrument=instrument, side=side, quantity=quantity, price=price, fee=fee)


def class_source(source, name):
    node = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == name)
    return "".join(source.splitlines(keepends=True)[node.lineno - 1:node.end_lineno])


class QlibCostTests(unittest.TestCase):
    def test_pinned_source_hashes_and_full_classes_are_verbatim(self):
        source = UPSTREAM.read_bytes()
        blob = b"blob " + str(len(source)).encode() + b"\0" + source
        self.assertEqual(hashlib.sha1(blob).hexdigest(), BLOB_SHA)
        self.assertEqual(hashlib.sha256(source).hexdigest(), SOURCE_SHA256)
        for name in ("BasePosition", "Position"):
            self.assertEqual(class_source(EXTRACTED.read_text(), name), class_source(source.decode(), name))
        self.assertIn("MIT License", (ROOT / "third_party/qlib/LICENSE").read_text())
        self.assertIn(COMMIT, (ROOT / "third_party/qlib/COST_PROVENANCE.md").read_text())

    def test_buy_add_partial_sell_and_full_sell_include_each_fee(self):
        fills = [
            fill(),
            fill(quantity=5, price=1200, fee=6),
            fill(side="sell", quantity=4, price=1500, fee=8),
            fill(side="sell", quantity=11, price=1300, fee=11),
        ]
        self.assertEqual(run_ledger(100000, fills), [
            {"cash": 89990, "positions": {"SYN_A": 10}},
            {"cash": 83984, "positions": {"SYN_A": 15}},
            {"cash": 89976, "positions": {"SYN_A": 11}},
            {"cash": 104265, "positions": {}},
        ])

    def test_upstream_update_order_buy_and_sell_methods_actually_execute(self):
        with patch.object(Position, "update_order", autospec=True, side_effect=Position.update_order) as update:
            with patch.object(Position, "_buy_stock", autospec=True, side_effect=Position._buy_stock) as buy:
                with patch.object(Position, "_sell_stock", autospec=True, side_effect=Position._sell_stock) as sell:
                    result = run_ledger(100000, [fill(), fill(side="sell", price=1100, fee=11)])
        self.assertEqual(update.call_count, 2)
        self.assertEqual(buy.call_count, 1)
        self.assertEqual(sell.call_count, 1)
        self.assertEqual(result[-1], {"cash": 100979, "positions": {}})

    def test_reserved_and_prefixed_instruments_round_trip_without_collision(self):
        instruments = ["cash", "now_account_value", "cash_delay", "ALPHALAB::cash", "SYN_A"]
        fills = [fill(instrument=i, quantity=1, price=100, fee=1) for i in instruments]
        result = run_ledger(1000, fills)
        self.assertEqual(result[-1], {"cash": 495, "positions": dict.fromkeys(instruments, 1)})
        fills += [fill(instrument=i, side="sell", quantity=1, price=100, fee=1) for i in instruments]
        self.assertEqual(run_ledger(1000, fills)[-1], {"cash": 990, "positions": {}})

    def test_integer_money_is_not_coerced_to_float(self):
        initial = 2 ** 53 - 1
        results = run_ledger(initial, [
            fill(quantity=2, price=10000, fee=1),
            fill(side="sell", quantity=2, price=9999, fee=2),
        ])
        self.assertEqual(results[0]["cash"], initial - 20001)
        self.assertEqual(results[1]["cash"], initial - 5)
        self.assertTrue(all(type(row["cash"]) is int for row in results))

    def test_input_and_prior_snapshots_are_not_mutated(self):
        fills = [fill(), fill(quantity=5), fill(side="sell", quantity=15)]
        original = copy.deepcopy(fills)
        result = run_ledger(100000, fills)
        self.assertEqual(fills, original)
        self.assertEqual(result[0]["positions"], {"SYN_A": 10})
        self.assertEqual(result[1]["positions"], {"SYN_A": 15})
        self.assertEqual(result[2]["positions"], {})
        self.assertIsNot(result[0]["positions"], result[1]["positions"])
        self.assertEqual(run_ledger(100000, []), [])

    def test_default_immediate_cash_settlement_is_upstream_behavior(self):
        result = run_ledger(10000, [fill(quantity=2, price=1000, fee=0), fill(side="sell", quantity=2, price=1000, fee=0)])
        self.assertEqual(result[-1], {"cash": 10000, "positions": {}})
        self.assertEqual(Position(cash=10000, position_dict={})._settle_type, Position.ST_NO)

    def test_upstream_near_full_sale_tolerance_is_not_silently_changed(self):
        # Characterization, not endorsement: upstream np.isclose treats this as a
        # full sale and removes the remaining share. The bounded Rust workflow
        # only supplies exact full liquidations and must not generalize this path.
        result = run_ledger(1000000, [
            fill(quantity=100001, price=1, fee=0),
            fill(side="sell", quantity=100000, price=1, fee=0),
        ])
        self.assertEqual(result[-1], {"cash": 999999, "positions": {}})

    def test_market_data_provider_is_explicitly_disabled(self):
        position = Position(cash=0, position_dict={"SYN_A": {"amount": 1}})
        with self.assertRaisesRegex(RuntimeError, "market_data_disabled"):
            position.fill_stock_value("2024-01-01", "day")

    def test_invalid_direction_or_oversell_raises_without_returning_a_partial_ledger(self):
        with self.assertRaisesRegex(ValueError, "invalid_side"):
            run_ledger(1000, [fill(side="BUY")])
        with self.assertRaises(ValueError):
            run_ledger(10000, [fill(quantity=1), fill(side="sell", quantity=2)])

    def test_fixed_script_accepts_a_leading_license_docstring_and_json_glue(self):
        script = '"""MIT notice retained in the embedding application."""\n' + SCRIPT + "\nimport json, sys\nrequest = json.load(sys.stdin)\nprint(json.dumps(run_ledger(request['initial_cash'], request['fills']), allow_nan=False))\n"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", script],
                input=json.dumps({"initial_cash": 100000, "fills": [fill()]}),
                text=True,
                capture_output=True,
                cwd=directory,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [{"cash": 89990, "positions": {"SYN_A": 10}}])
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
