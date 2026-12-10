"""Offline synthetic generation and real existing Rust/Qlib integration checks."""
import copy
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "integrations/factor_recipe/cli.py"
spec = importlib.util.spec_from_file_location("factor_recipe", SCRIPT)
recipe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe)


def originals():
    base = ROOT / "examples/research/pit-ic"
    return [recipe.read(ROOT / "examples/research/factor-recipe/raw-signals.synthetic.json"),
            recipe.read(base / "roster.synthetic.json"), recipe.read(base / "prices.synthetic.json"),
            recipe.read(base / "query.synthetic.json")]


class FactorRecipeTests(unittest.TestCase):
    def prepared(self, values=None, parameters=None):
        return recipe.prepare(*(values or originals()), parameters or {"left_weight": 1, "right_weight": 1})

    def test_new_formula_scores_clocks_and_delisted_member_are_explicit(self):
        result = self.prepared()
        self.assertEqual([r["value"] for r in result["scores"]["records"]], [1, 2, 4])
        self.assertEqual(result["scores"]["records"][-1]["key"]["instrument"], "SYNTHETIC_C_DELISTED_AFTER_300")
        self.assertTrue(all(r["published_at_utc_s"] == 205 and r["received_at_utc_s"] == 220 for r in result["scores"]["records"]))
        self.assertEqual(result["query"]["score_snapshot_sha256"], recipe.sha(result["scores_bytes"]))
        self.assertEqual(result["recipe"]["ast"]["op"], "subtract")
        self.assertEqual(result["recipe"]["version"], "weighted-raw-difference-v1")

    def test_parameter_and_data_changes_are_distinguishable(self):
        base = self.prepared()
        parameters = self.prepared(parameters={"left_weight": 2, "right_weight": 1})
        self.assertNotEqual(base["recipe"]["factor_sha256"], parameters["recipe"]["factor_sha256"])
        self.assertEqual(base["recipe"]["ast_sha256"], parameters["recipe"]["ast_sha256"])
        self.assertNotEqual(base["recipe"]["parameters_sha256"], parameters["recipe"]["parameters_sha256"])
        inputs = originals()
        raw = recipe.decode(inputs[0]); raw["records"][0]["value"] += 1
        inputs[0] = recipe.canonical(raw)
        changed = self.prepared(inputs)
        self.assertEqual(base["recipe"], changed["recipe"])
        self.assertNotEqual(base["scores_bytes"], changed["scores_bytes"])
        self.assertNotEqual(recipe.sha(originals()[0]), recipe.sha(inputs[0]))

    def test_unknown_and_late_clocks_block_the_entire_panel(self):
        for clock in ("published_at_utc_s", "received_at_utc_s"):
            for value in (None, 301, 99, True):
                with self.subTest(clock=clock, value=value):
                    inputs = originals(); raw = recipe.decode(inputs[0]); raw["records"][0][clock] = value
                    inputs[0] = recipe.canonical(raw)
                    with self.assertRaisesRegex(recipe.Blocked, "raw_clock_unavailable"):
                        self.prepared(inputs)

    def test_missing_member_field_duplicate_and_revision_do_not_silently_drop(self):
        for mutation in ("missing_field", "missing_member", "duplicate", "revision", "extra_member", "withdrawn"):
            inputs = originals(); raw = recipe.decode(inputs[0])
            if mutation == "missing_field": raw["records"].pop()
            if mutation == "missing_member": raw["records"] = raw["records"][:-2]
            if mutation == "duplicate": raw["records"].append(copy.deepcopy(raw["records"][0]))
            if mutation == "revision": raw["records"][0]["revision"] = 2
            if mutation == "extra_member": raw["records"][0]["key"]["instrument"] = "SYNTHETIC_OUTSIDER"
            if mutation == "withdrawn": raw["records"][0].update(state="withdrawn", value=None)
            inputs[0] = recipe.canonical(raw)
            with self.subTest(mutation=mutation), self.assertRaises(recipe.Blocked): self.prepared(inputs)

    def test_parameters_and_json_do_not_accept_code_or_unknown_fields(self):
        for params in ({"left_weight": "__import__('os')", "right_weight": 1}, {"left_weight": True, "right_weight": 1}, {"left_weight": 0, "right_weight": 0}, {"left_weight": 11, "right_weight": 1}, {"left_weight": 1, "right_weight": 1, "expression": "x"}):
            with self.assertRaisesRegex(recipe.Blocked, "invalid_parameters"): recipe.recipe(params)
        with self.assertRaisesRegex(recipe.Blocked, "duplicate_json_key"): recipe.decode(b'{"x":1,"x":2}')
        with self.assertRaisesRegex(recipe.Blocked, "nonfinite_json"): recipe.decode(b'{"x":NaN}')
        inputs = originals(); raw = recipe.decode(inputs[0]); raw["execute"] = "untrusted"; inputs[0] = recipe.canonical(raw)
        with self.assertRaisesRegex(recipe.Blocked, "invalid_raw_schema"): self.prepared(inputs)

    def test_blocked_raw_is_retained_without_calling_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); raw = recipe.decode(originals()[0]); raw["records"][0]["received_at_utc_s"] = 301
            supplied = root / "late.json"; supplied.write_bytes(recipe.canonical(raw))
            with patch.object(recipe, "engine", side_effect=AssertionError("engine must not start")):
                result = recipe.run(root / "out", raw_path=supplied)
            self.assertEqual(result["manifest"]["status"], "blocked")
            self.assertEqual(result["manifest"]["error"], "raw_clock_unavailable")
            self.assertIsNone(result["manifest"]["execution"])
            self.assertEqual((root / "out/raw-signals.json").read_bytes(), supplied.read_bytes())
            self.assertFalse((root / "out/scores.json").exists())
            command = [sys.executable, "-I", "-B", str(SCRIPT), "run",
                       "--output", str(root / "cli"), "--raw", str(supplied)]
            blocked = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(blocked.returncode, 2)
            self.assertEqual(json.loads(blocked.stdout)["manifest"]["status"], "blocked")

    def test_real_engine_and_readonly_independent_recheck(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "real"
            invoked = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "run", "--output", str(output)], capture_output=True, timeout=40)
            self.assertEqual(invoked.returncode, 0, invoked.stderr.decode())
            result = json.loads(invoked.stdout); manifest = result["manifest"]
            self.assertEqual(manifest["status"], "computed", manifest.get("error"))
            self.assertEqual(manifest["independent_verification"]["scores"], [1, 2, 4])
            self.assertAlmostEqual(manifest["independent_verification"]["metrics"]["pearson_ic"], 19/math.sqrt(364), places=12)
            self.assertEqual(manifest["independent_verification"]["metrics"]["rank_ic"], 1)
            self.assertEqual(manifest["execution"]["output_sha256"], recipe.sha((output / "receipt.json").read_bytes()))
            before = {p.name: p.read_bytes() for p in output.iterdir()}
            with patch.object(recipe, "engine", side_effect=AssertionError("verification must not execute")):
                checked = recipe.verify(output)
            self.assertEqual(checked["status"], "matched")
            self.assertFalse(checked["research_validated"]); self.assertFalse(checked["deployment_permitted"])
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, before)
            # A second CLI recheck exercises parsing/serialization independently of import.
            check = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "verify", str(output)], capture_output=True, timeout=10)
            self.assertEqual(check.returncode, 0, check.stderr.decode())
            self.assertEqual(json.loads(check.stdout), checked)

    def test_question_rename_keeps_factor_and_data_fingerprints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a = recipe.run(root / "a", question="First synthetic question")["manifest"]
            b = recipe.run(root / "b", question="完全不同的名称")["manifest"]
            self.assertEqual(a["status"], "computed"); self.assertEqual(b["status"], "computed")
            self.assertEqual(a["recipe"], b["recipe"]); self.assertEqual(a["data"], b["data"])
            self.assertEqual(a["artifacts"]["scores.json"], b["artifacts"]["scores.json"])
            self.assertNotEqual(a["question_sha256"], b["question_sha256"])
            with self.assertRaises(FileExistsError): recipe.run(root / "a")

    def test_tampered_scores_and_metrics_fail_even_if_local_hashes_are_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            envelope = recipe.run(output)
            self.assertEqual(envelope["manifest"]["status"], "computed")
            original = {p.name: p.read_bytes() for p in output.iterdir()}
            for target in ("scores.json", "receipt.json"):
                for name, raw in original.items(): (output / name).write_bytes(raw)
                envelope = json.loads(original["manifest.json"])
                value = json.loads(original[target])
                if target == "scores.json": value["records"][0]["value"] += 1
                else: value["calculation"]["periods"][0]["pearson_ic"] = -0.75
                raw = recipe.canonical(value); (output / target).write_bytes(raw)
                envelope["manifest"]["artifacts"][target] = recipe.sha(raw)
                if target == "receipt.json": envelope["manifest"]["execution"]["output_sha256"] = recipe.sha(raw)
                envelope["manifest_sha256"] = recipe.sha(recipe.canonical(envelope["manifest"]))
                (output / "manifest.json").write_bytes(recipe.canonical(envelope))
                with self.subTest(target=target), self.assertRaisesRegex(recipe.Blocked, "generated_artifact_mismatch|independent_metric_mismatch"):
                    recipe.verify(output)

    def test_read_rejects_symlinks_and_oversized_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); file = root / "raw"; file.write_bytes(b"{}")
            link = root / "link"; link.symlink_to(file)
            with self.assertRaises(OSError): recipe.read(link)
            file.write_bytes(b"x" * (recipe.LIMIT + 1))
            with self.assertRaisesRegex(recipe.Blocked, "unsafe_input_file"): recipe.read(file)

    def test_execution_and_worker_claims_are_checked_after_rehashing_envelope(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            envelope = recipe.run(output)
            self.assertEqual(envelope["manifest"]["status"], "computed")
            original = {p.name: p.read_bytes() for p in output.iterdir()}
            for field in ("input_sha256", "binary_sha256", "receipt_status", "worker_sha256"):
                for name, raw in original.items(): (output / name).write_bytes(raw)
                changed = copy.deepcopy(envelope)
                if field == "worker_sha256":
                    receipt = json.loads(original["receipt.json"])
                    receipt["calculation"]["worker_sha256"] = "0" * 64
                    raw = recipe.canonical(receipt)
                    (output / "receipt.json").write_bytes(raw)
                    changed["manifest"]["artifacts"]["receipt.json"] = recipe.sha(raw)
                    changed["manifest"]["execution"]["output_sha256"] = recipe.sha(raw)
                else:
                    changed["manifest"]["execution"][field] = "blocked" if field == "receipt_status" else "0" * 64
                changed["manifest_sha256"] = recipe.sha(recipe.canonical(changed["manifest"]))
                (output / "manifest.json").write_bytes(recipe.canonical(changed))
                with self.subTest(field=field), self.assertRaisesRegex(recipe.Blocked, "execution_hash_mismatch|binary_identity_mismatch|worker_identity_mismatch"):
                    recipe.verify(output)

    def test_engine_failure_is_preserved_separately_from_data_block(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "failed"
            with patch.object(recipe, "engine", side_effect=recipe.Blocked("existing_engine_failed")):
                failure = recipe.run(output)
            self.assertEqual(failure["manifest"]["status"], "failed")
            self.assertEqual(failure["manifest"]["error"], "existing_engine_failed")
            self.assertTrue((output / "manifest.json").exists())
            self.assertTrue((output / "scores.json").exists())

    def test_fixed_original_pins_are_checked_and_variants_are_labelled(self):
        raw, roster, prices, query = originals()
        supplied = dict(zip(("raw-signals.json", "roster.json", "prices.json", "base-query.json"), (raw, roster, prices, query)))
        self.assertEqual(recipe.source_trust(supplied, False)["raw"], "pinned_bundled_synthetic")
        changed = dict(supplied, **{"raw-signals.json": raw + b"\n"})
        with self.assertRaisesRegex(recipe.Blocked, "bundled_original_changed"): recipe.source_trust(changed, False)
        self.assertEqual(recipe.source_trust(changed, True)["raw"], "caller_supplied_synthetic_variant")
        changed["roster.json"] = roster + b"\n"
        with self.assertRaisesRegex(recipe.Blocked, "bundled_original_changed"): recipe.source_trust(changed, True)

    def test_constant_factor_metrics_remain_null_after_real_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = recipe.decode(originals()[0])
            for record in raw["records"]:
                record["value"] = 3
            source = root / "constant.json"
            source.write_bytes(recipe.canonical(raw))
            result = recipe.run(root / "run", raw_path=source)
            self.assertEqual(result["manifest"]["status"], "computed")
            self.assertEqual(result["manifest"]["independent_verification"]["metrics"],
                             {"pearson_ic": None, "rank_ic": None})
            self.assertEqual(recipe.verify(root / "run")["status"], "matched")
            self.assertEqual(result["manifest"]["source_trust"]["raw"],
                             "caller_supplied_synthetic_variant")
            with self.assertRaisesRegex(recipe.Blocked, "invalid_parameters"):
                recipe.run(root / "invalid", parameters={})
            self.assertFalse((root / "invalid").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
