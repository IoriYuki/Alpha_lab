"""Verification of the real fixed parameter grid and its missing-data semantics."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "integrations/factor_recipe/sensitivity.py"
spec = spec_from_file_location("factor_sensitivity", SCRIPT)
sensitivity = module_from_spec(spec)
spec.loader.exec_module(sensitivity)
recipe = sensitivity.recipe


def custom_input(directory, change):
    source = recipe.FIXTURES / "factor-recipe/raw-signals.synthetic.json"
    document = recipe.decode(recipe.read(source))
    change(document["records"])
    path = directory / "input.json"
    path.write_bytes(recipe.canonical(document))
    return path


class FactorSensitivityTests(unittest.TestCase):
    def test_cli_uses_fixed_grid_real_workers_and_independent_receipts(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "study"
            command = [sys.executable, "-I", "-B", str(SCRIPT), "--output", str(output)]
            process = subprocess.run(command, check=False, capture_output=True, timeout=45)
            self.assertEqual(process.returncode, 0, process.stderr.decode())
            report = json.loads(process.stdout)
            self.assertEqual(report, recipe.decode(recipe.read(output / "report.json")))
            plan_raw = recipe.read(output / "plan.json")
            plan = recipe.decode(plan_raw)
            self.assertEqual(recipe.sha(plan_raw), report["plan_sha256"])
            self.assertEqual([list(item["parameters"].values()) for item in plan["grid"]],
                             [[1, 1], [2, 2], [1, 2]])
            self.assertEqual(report["usage"], {"recipe_attempts": 3, "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0})
            self.assertEqual(report["distinct_cross_sections"], 1)
            self.assertIsNone(report["candidate_selection"])
            self.assertIsNone(report["multiplicity_adjustment"])
            self.assertFalse(report["research_validated"])
            for item in report["attempts"]:
                self.assertEqual(item["status"], "verified")
                envelope = recipe.decode(recipe.read(output / item["manifest"]["path"]))
                self.assertEqual(item["manifest"]["sha256"], envelope["manifest_sha256"])
                self.assertEqual(item, recipe.decode(recipe.read(output / f"{item['id']}.json")))
                self.assertEqual(item["runtime"], report["shared_worker_runtime"])
                self.assertEqual(item["verification"]["engine_identity"]["binary_sha256"], plan["engine"]["binary_sha256"])
            first, second, third = report["exposure_correlations"]
            self.assertEqual((first["pearson"], first["rank"]), (1.0, 1.0))
            self.assertAlmostEqual(second["pearson"], 0.1889822365046136)
            self.assertEqual(third["rank"], 0.0)
            self.assertAlmostEqual(report["metric_ranges"]["pearson_ic"]["span"], 0.7185204967732078)
            self.assertEqual(report["metric_ranges"]["rank_ic"]["span"], 1.0)
            replay = subprocess.run(command, check=False, capture_output=True, timeout=5)
            self.assertEqual(replay.returncode, 2)
            self.assertEqual(report, recipe.decode(recipe.read(output / "report.json")))

    def test_missing_row_retains_attempts_and_never_invokes_worker(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = custom_input(root, lambda records: records.pop())
            with patch.object(recipe, "engine", side_effect=AssertionError("worker should not run")):
                report = sensitivity.study(root / "missing", source)
            self.assertEqual(report["status"], "incomplete")
            for item in report["attempts"]:
                self.assertEqual(item["status"], "blocked")
                self.assertEqual(item["reason"], "incomplete_raw_coverage")
                self.assertTrue((root / "missing" / item["manifest"]["path"]).is_file())
                self.assertIsNone(item["metrics"]["rank_ic"]["value"])
            for pair in report["exposure_correlations"]:
                self.assertIsNone(pair["pearson"])
                self.assertEqual(pair["reason"], "attempt_unavailable")
            self.assertIsNone(report["metric_ranges"]["pearson_ic"]["span"])

    def test_constant_exposure_and_ic_remain_undefined(self):
        def equalize(records):
            first = {r["key"]["instrument"]: r["value"] for r in records if r["key"]["field"] == "raw_a"}
            for row in records:
                row["value"] = first[row["key"]["instrument"]]

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = custom_input(root, equalize)
            report = sensitivity.study(root / "constant", source)
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual([item["status"] for item in report["attempts"]], ["verified"] * 3)
            for item in report["attempts"][:2]:
                self.assertIsNone(item["metrics"]["pearson_ic"]["value"])
                self.assertTrue(item["metrics"]["pearson_ic"]["reason"])
            for pair in report["exposure_correlations"]:
                self.assertIsNone(pair["rank"])
                self.assertEqual(pair["reason"], "constant_exposure")
            self.assertIsNone(report["metric_ranges"]["rank_ic"]["max"])

    def test_single_worker_failure_retains_other_pairs_without_retry(self):
        real_engine = recipe.engine

        def run_engine(query, directory):
            self.assertTrue((directory.parent / "plan.json").is_file())
            if directory.name == "attempt-2":
                raise recipe.Blocked("injected_test_worker_failure")
            return real_engine(query, directory)

        with TemporaryDirectory() as directory:
            root = Path(directory) / "partial"
            with patch.object(recipe, "engine", side_effect=run_engine) as engine:
                report = sensitivity.study(root)
            self.assertEqual(engine.call_count, 3)
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual([item["status"] for item in report["attempts"]], ["verified", "failed", "verified"])
            failed = report["attempts"][1]
            self.assertEqual(failed["reason"], "injected_test_worker_failure")
            self.assertTrue((root / failed["manifest"]["path"]).is_file())
            self.assertIsNone(report["exposure_correlations"][0]["pearson"])
            self.assertIsNotNone(report["exposure_correlations"][1]["pearson"])
            self.assertIsNone(report["metric_ranges"]["pearson_ic"]["span"])
            self.assertEqual(report["metric_ranges"]["pearson_ic"]["missing_attempts"], ["attempt-2"])


if __name__ == "__main__":
    unittest.main()
