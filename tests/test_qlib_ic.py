"""Offline tests for the fixed Qlib function and synthetic JSON adapter."""

import ast
import copy
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "third_party/qlib/qlib/contrib/eva/alpha.py"
EXTRACTED = ROOT / "workers/qlib_ic/calc_ic.py"
ADAPTER = ROOT / "workers/qlib_ic/adapter.py"
UPSTREAM_BLOB_SHA = "2c2f9ea7e182dcd89ecd3c99a3b9635131397a59"
COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
SCRIPT = EXTRACTED.read_text() + "\n" + ADAPTER.read_text()
NAMESPACE = {"__name__": "qlib_ic_offline_test"}
exec(compile(SCRIPT, "fixed_qlib_ic_worker", "exec"), NAMESPACE)
evaluate = NAMESPACE["evaluate"]
parse_request = NAMESPACE["parse_request"]
AdapterError = NAMESPACE["AdapterError"]


def request(scores=(1, 2, 3), returns=(0.01, 0.02, 0.03), decision=100):
    return {
        "schema_version": 1,
        "mode": "synthetic_qlib_ic",
        "observations": [
            {
                "decision_utc_s": decision,
                "instrument": f"S{index}",
                "score": score,
                "score_available_utc_s": decision,
                "forward_return": label,
                "label_end_utc_s": decision + 10,
            }
            for index, (score, label) in enumerate(zip(scores, returns))
        ],
    }


def encoded(value):
    return json.dumps(value, separators=(",", ":")).encode()


def function_text(source):
    node = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "calc_ic"
    )
    return "".join(source.splitlines(keepends=True)[node.lineno - 1:node.end_lineno])


class QlibIcTests(unittest.TestCase):
    def assert_invalid(self, value):
        with self.assertRaises(AdapterError):
            evaluate(encoded(value))

    def test_upstream_git_blob_and_exact_extracted_function(self):
        source = UPSTREAM.read_bytes()
        blob = b"blob " + str(len(source)).encode() + b"\0" + source
        self.assertEqual(hashlib.sha1(blob).hexdigest(), UPSTREAM_BLOB_SHA)
        original_function = function_text(source.decode("utf-8"))
        self.assertEqual(function_text(EXTRACTED.read_text()), original_function)
        self.assertEqual(EXTRACTED.read_text(), "import pandas as pd\n\n\n" + original_function)
        self.assertIn("MIT License", (ROOT / "third_party/qlib/LICENSE").read_text())
        self.assertEqual(NAMESPACE["ENGINE_COMMIT"], COMMIT)

    def test_linear_and_inverse_groups_are_separate_and_sorted(self):
        first = request()
        second = request(returns=(0.03, 0.02, 0.01), decision=200)
        first["observations"] = list(reversed(second["observations"] + first["observations"]))
        result = evaluate(encoded(first))
        self.assertEqual([p["decision_utc_s"] for p in result["periods"]], [100, 200])
        self.assertEqual(result["observation_count"], 6)
        for period, sign in zip(result["periods"], (1, -1)):
            self.assertAlmostEqual(period["pearson_ic"], sign)
            self.assertAlmostEqual(period["rank_ic"], sign)
            self.assertEqual(period["sample_size"], 3)
            self.assertEqual(period["label_end_utc_s"], period["decision_utc_s"] + 10)
            self.assertIsNone(period["pearson_reason"])
            self.assertIsNone(period["rank_reason"])

    def test_rank_ties_use_upstream_spearman_average_ranks(self):
        period = evaluate(encoded(request((1, 1, 3), (1, 2, 3))))["periods"][0]
        self.assertAlmostEqual(period["pearson_ic"], math.sqrt(3) / 2)
        self.assertAlmostEqual(period["rank_ic"], math.sqrt(3) / 2)

    def test_insufficient_and_constant_groups_return_null_with_reason(self):
        cases = [
            (request((1,), (1,)), "insufficient_samples"),
            (request((1, 1), (1, 2)), "constant_score"),
            (request((1, 2), (1, 1)), "constant_return"),
        ]
        for payload, reason in cases:
            with self.subTest(reason=reason):
                period = evaluate(encoded(payload))["periods"][0]
                for metric in ("pearson_ic", "rank_ic"):
                    self.assertIsNone(period[metric])
                self.assertEqual(period["pearson_reason"], reason)
                self.assertEqual(period["rank_reason"], reason)

    def test_mixed_defined_and_undefined_groups_keep_sample_counts(self):
        payload = request()
        payload["observations"] += request((1,), (2,), decision=200)["observations"]
        result = evaluate(encoded(payload))
        self.assertAlmostEqual(result["periods"][0]["rank_ic"], 1)
        self.assertIsNone(result["periods"][1]["rank_ic"])
        self.assertEqual(sum(p["sample_size"] for p in result["periods"]), result["observation_count"])

    def test_duplicate_json_keys_rejected_at_every_level(self):
        raw = encoded(request())
        for altered in (
            raw.replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1'),
            raw.replace(b'"score":1', b'"score":1,"score":1', 1),
        ):
            with self.assertRaisesRegex(AdapterError, "duplicate_key"):
                evaluate(altered)

    def test_duplicate_period_instrument_rejected(self):
        payload = request()
        payload["observations"].append(copy.deepcopy(payload["observations"][0]))
        self.assert_invalid(payload)
        payload["observations"][-1]["score"] = 99
        self.assert_invalid(payload)

    def test_timestamps_are_integer_bounded_and_asof_ordered(self):
        for key in ("decision_utc_s", "score_available_utc_s", "label_end_utc_s"):
            for value in (-1, True, 100.0, "100", 253_402_300_800):
                payload = request()
                payload["observations"][0][key] = value
                self.assert_invalid(payload)
        for key, value in (("score_available_utc_s", 101), ("label_end_utc_s", 100)):
            payload = request()
            payload["observations"][0][key] = value
            self.assert_invalid(payload)
        self.assertEqual(len(parse_request(encoded(request()))), 3)  # Equality at score cutoff is allowed.

    def test_same_period_requires_same_label_end(self):
        payload = request()
        payload["observations"][1]["label_end_utc_s"] += 1
        with self.assertRaisesRegex(AdapterError, "inconsistent_label_end"):
            evaluate(encoded(payload))

    def test_schema_mode_fields_and_instrument_validation(self):
        for key, value in (("schema_version", True), ("schema_version", 1.0), ("schema_version", 2), ("mode", "real")):
            payload = request()
            payload[key] = value
            self.assert_invalid(payload)
        for extra in (True, False):
            payload = request()
            if extra:
                payload["command"] = "never executed"
            else:
                del payload["mode"]
            self.assert_invalid(payload)
            payload = request()
            if extra:
                payload["observations"][0]["unknown"] = 1
            else:
                del payload["observations"][0]["score"]
            self.assert_invalid(payload)
        for value in ("", " ", "A B", "A\0B", "x" * 129, None, 1):
            payload = request()
            payload["observations"][0]["instrument"] = value
            self.assert_invalid(payload)

    def test_nonfinite_and_nonnumeric_observations_rejected(self):
        for key in ("score", "forward_return"):
            for value in (None, True, "1", float("nan"), float("inf"), float("-inf"), 10 ** 1000):
                payload = request()
                payload["observations"][0][key] = value
                self.assert_invalid(payload)
        raw = encoded(request()).replace(b'"score":1', b'"score":1e999', 1)
        with self.assertRaises(AdapterError):
            evaluate(raw)

    def test_byte_row_and_json_limits(self):
        for raw in (b" " * 65_537, b"", b"{} {}", b"[]", b"\xff"):
            with self.assertRaises(AdapterError):
                evaluate(raw)
        payload = request()
        payload["observations"] = []
        self.assert_invalid(payload)
        # Compact short integer fields keep the row-boundary fixture below the byte cap.
        row = {"decision_utc_s": 0, "instrument": "S", "score": 1, "score_available_utc_s": 0, "forward_return": 1, "label_end_utc_s": 1}
        payload["observations"] = [dict(row, instrument=str(i)) for i in range(512)]
        raw = encoded(payload)
        self.assertLessEqual(len(raw), 65_536)
        self.assertEqual(evaluate(raw)["observation_count"], 512)
        payload["observations"].append(dict(row, instrument="extra"))
        self.assert_invalid(payload)

    def test_runtime_provenance_and_no_research_authority(self):
        result = evaluate(encoded(request()))
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["engine"], "qlib.calc_ic")
        self.assertEqual(result["engine_commit"], COMMIT)
        self.assertTrue(result["synthetic_only"])
        self.assertFalse(result["research_validated"])
        self.assertFalse(result["deployment_permitted"])
        self.assertEqual(set(result["runtime"]), {"python", "pandas", "numpy", "scipy"})
        self.assertTrue(all(isinstance(value, str) and value for value in result["runtime"].values()))
        json.dumps(result, allow_nan=False)

    def test_extreme_finite_inputs_never_serialize_nan(self):
        result = evaluate(encoded(request((-1e308, 0, 1e308), (-1e308, 0, 1e308))))
        json.dumps(result, allow_nan=False)
        period = result["periods"][0]
        self.assertIsNone(period["pearson_ic"])
        self.assertEqual(period["pearson_reason"], "numerical_range")
        self.assertAlmostEqual(period["rank_ic"], 1)

    def test_cli_withholds_overflow_underflow_and_subnormal_pearson(self):
        # Unmodified NumPy/Qlib may return finite zero for the first case despite
        # perfectly ordered inputs. Exercise the actual isolated worker interface.
        for scale in (1e155, 1e-155, 1e-200):
            for field in ("score", "forward_return"):
                with self.subTest(scale=scale, field=field):
                    payload = request((1, 2, 3), (1, 2, 3))
                    for row, value in zip(payload["observations"], (-scale, 0, scale)):
                        row[field] = value
                    process = subprocess.run(
                        [sys.executable, "-I", "-B", "-c", SCRIPT],
                        input=encoded(payload), capture_output=True, timeout=15, check=False,
                    )
                    self.assertEqual(process.returncode, 0, process.stderr.decode())
                    period = json.loads(process.stdout)["periods"][0]
                    self.assertIsNone(period["pearson_ic"])
                    self.assertEqual(period["pearson_reason"], "numerical_range")
                    self.assertAlmostEqual(period["rank_ic"], 1)
                    self.assertIsNone(period["rank_reason"])

    def test_isolated_concatenated_cli_success_and_rejection(self):
        for raw, expected in ((encoded(request()), 0), (b'{"mode":"real"}', 2), (b" " * 65_537, 2)):
            process = subprocess.run(
                [sys.executable, "-I", "-B", "-c", SCRIPT],
                input=raw, capture_output=True, timeout=15, check=False,
            )
            self.assertEqual(process.returncode, expected, process.stderr.decode())
            if expected == 0:
                self.assertEqual(json.loads(process.stdout), evaluate(raw))
            else:
                self.assertEqual(process.stdout, b"")
                self.assertEqual(json.loads(process.stderr)["error"], "invalid_input")


if __name__ == "__main__":
    unittest.main()
