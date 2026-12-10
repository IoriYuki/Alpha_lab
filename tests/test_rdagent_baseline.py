"""Offline provenance, RD-Agent roster agreement, and Qlib compatibility checks."""

import copy
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "integrations/rdagent_baseline/compare.py"
FIXTURE = ROOT / "examples/research/qlib/ic.synthetic.json"
API = runpy.run_path(str(CLI), run_name="rdagent_baseline_api")
ERROR = API["ComparisonError"]


class RdAgentBaselineTests(unittest.TestCase):
    def test_embedded_source_bundle_uses_the_same_pins_without_disk_fallback(self):
        paths = {file.retained_path for file in API["UPSTREAM_FILES"]} | {API["EXTRACTION"], API["ADAPTER"]}
        embedded = {path: (ROOT / path).read_bytes() for path in paths}
        unavailable_root = Path("/no-retained-component-files-here")
        self.assertEqual(
            API["verify_source"](unavailable_root, embedded=embedded).evidence(),
            API["verify_source"]().evidence(),
        )
        with self.assertRaisesRegex(ERROR, "invalid_embedded_source_bundle"):
            API["verify_source"](unavailable_root, embedded={})
        replaced = dict(embedded)
        replaced[API["RDAGENT_EVALUATOR"]] += b"\n"
        with self.assertRaisesRegex(ERROR, "upstream_source_mismatch"):
            API["verify_source"](unavailable_root, embedded=replaced)

    def invoke(self, raw, binary):
        with tempfile.TemporaryDirectory() as detached:
            return subprocess.run(
                [sys.executable, "-I", "-B", str(CLI), "--binary", str(binary)],
                cwd=detached,
                input=raw,
                capture_output=True,
                timeout=65,
                check=False,
            )

    def test_original_pins_and_byte_verified_projection(self):
        source = API["verify_source"]()
        evidence = source.evidence()
        self.assertEqual(evidence["rdagent_commit"], "484776c211e4fbbeef03e0ec00d6bbee7362a4f4")
        self.assertEqual(evidence["rdagent_qlib_pin"], "2fb9380b342556ddb50a4b24e4fe8655d548b2b8")
        self.assertEqual(evidence["current_qlib_commit"], "8a165037314818e6d6b93dc165841e5582063a74")
        self.assertTrue(evidence["shared_upstream_blob"])
        self.assertEqual(evidence["license"], "MIT")
        self.assertIn(b"class FactorIndexEvaluator(FactorEvaluator):", source.coverage_extraction)
        self.assertIn(b"gen_index_set, gt_index_set = set(gen_df.index), set(gt_df.index)", source.coverage_extraction)
        self.assertNotIn(b"APIBackend", source.coverage_extraction)
        self.assertNotIn(b"import rdagent", source.coverage_extraction)

    def test_changed_upstream_or_local_code_fails_provenance(self):
        upstream = {file.retained_path for file in API["UPSTREAM_FILES"]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in upstream | {API["EXTRACTION"], API["ADAPTER"]}:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((ROOT / relative).read_bytes())
            for relative, reason in (
                (API["DOCKERFILE"], "upstream_source_mismatch"),
                (API["RDAGENT_EVALUATOR"], "upstream_source_mismatch"),
                (API["LICENSE"], "upstream_source_mismatch"),
                (API["EXTRACTION"], "upstream_extraction_mismatch"),
                (API["ADAPTER"], "input_adapter_source_mismatch"),
            ):
                with self.subTest(path=relative):
                    path = root / relative
                    original = path.read_bytes()
                    path.write_bytes(original + b"\n")
                    with self.assertRaisesRegex(ERROR, reason):
                        API["verify_source"](root)
                    path.write_bytes(original)

    def test_rdagent_similarity_does_not_hide_missing_or_duplicate_indices(self):
        expected = API["EXPECTED_KEYS"]
        evaluate = API["evaluate_factor_coverage"]
        exact = evaluate(expected, tuple(reversed(expected)))
        self.assertEqual(exact["rdagent_index_jaccard"], 1.0)
        self.assertTrue(exact["exact_unique_roster_match"])

        missing = evaluate(expected, expected[:-1])
        self.assertAlmostEqual(missing["rdagent_index_jaccard"], 5 / 6)
        self.assertEqual(missing["missing_keys"], 1)
        self.assertFalse(missing["exact_unique_roster_match"])
        duplicate = evaluate(expected, expected + (expected[0],))
        self.assertEqual(duplicate["rdagent_index_jaccard"], 1.0)
        self.assertEqual(duplicate["candidate_duplicate_rows"], 1)
        self.assertFalse(duplicate["exact_unique_roster_match"])

        near_complete = [(100, f"SYN_{index}") for index in range(101)]
        advisory = evaluate(near_complete, near_complete[:-1])
        self.assertGreater(advisory["rdagent_index_jaccard"], 0.99)
        self.assertFalse(advisory["exact_unique_roster_match"])

    def test_cli_rejects_missing_and_duplicate_panel_rows_before_rust(self):
        panel = json.loads(FIXTURE.read_bytes())
        for rows, error in (
            (panel["observations"][:-1], "incompatible_factor_coverage"),
            (panel["observations"] + [panel["observations"][0]], "invalid_panel: duplicate_observation"),
        ):
            with self.subTest(error=error):
                result = self.invoke(json.dumps({**panel, "observations": rows}).encode(), sys.executable)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(result.stdout)
                self.assertEqual(json.loads(result.stderr)["error"], error)

    def test_incompatible_runtime_or_receipt_is_rejected(self):
        runtime = API["RUNTIME"]
        with self.assertRaisesRegex(ERROR, "runtime_version_mismatch"):
            API["check_runtime"]({**runtime, "pandas": "0.0.0"})
        source = API["verify_source"]()
        input_sha = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        current = {
            "engine": "qlib.calc_ic",
            "engine_commit": API["CURRENT_QLIB_COMMIT"],
            "runtime": runtime,
            "worker_sha256": source.current_worker_sha256,
            "input_sha256": input_sha,
            "synthetic_only": True,
            "research_validated": False,
            "deployment_permitted": False,
        }
        API["verify_current"](current, source, input_sha)
        for field, wrong in (
            ("engine_commit", API["BASELINE_QLIB_COMMIT"]),
            ("worker_sha256", "0" * 64),
            ("input_sha256", "0" * 64),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ERROR, "current_provenance_mismatch"):
                API["verify_current"]({**current, field: wrong}, source, input_sha)

    def test_period_metric_disagreement_is_visible(self):
        first = {"decision_utc_s": 100, "label_end_utc_s": 200, "sample_size": 3, "pearson_ic": 1, "rank_ic": 1}
        second = copy.deepcopy(first)
        second["pearson_ic"] = 0.8
        periods, matched = API["compare_periods"]([first], [second])
        self.assertFalse(matched)
        self.assertAlmostEqual(periods[0]["pearson_ic"]["absolute_difference"], 0.2)

    def test_real_rust_cli_and_upstream_comparison_match_from_detached_cwd(self):
        binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()
        raw = FIXTURE.read_bytes()
        result = self.invoke(raw, binary)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "matched")
        self.assertEqual(receipt["input_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt["coverage"]["rdagent_index_jaccard"], 1.0)
        self.assertTrue(receipt["coverage"]["exact_unique_roster_match"])
        self.assertEqual(receipt["coverage"]["candidate_rows"], 6)
        self.assertEqual(len(receipt["periods"]), 2)
        for period, pearson, rank in zip(receipt["periods"], (0.9607689228305228, -1.0), (1.0, -1.0)):
            self.assertAlmostEqual(period["pearson_ic"]["baseline"], pearson, delta=1e-12)
            self.assertAlmostEqual(period["rank_ic"]["baseline"], rank, delta=1e-12)
        self.assertEqual(receipt["costs"], {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0})
        self.assertEqual(receipt["controlled_baseline_study"], "NOT_RUN")
        self.assertFalse(receipt["research_validated"])
        self.assertFalse(receipt["deployment_permitted"])


if __name__ == "__main__":
    unittest.main()
