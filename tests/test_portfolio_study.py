"""Paired synthetic holdout verification through the real Rust/Qlib replay."""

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
SCRIPT = ROOT / "integrations/portfolio_study/compare.py"
FIXTURES = ROOT / "examples/research/portfolio-study"
API = runpy.run_path(str(SCRIPT), run_name="synthetic_portfolio_study_api")
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab")).resolve()


def prepare_variant(path, change, *, repin=True):
    plan = json.loads((FIXTURES / "plan.synthetic.json").read_bytes())
    observations = json.loads((FIXTURES / "observations.synthetic.json").read_bytes())
    change(plan, observations)
    raw_observations = API["encode"](observations)
    if repin:
        plan["observations_sha256"] = hashlib.sha256(raw_observations).hexdigest()
    raw_plan = API["encode"](plan)
    (path / "observations.synthetic.json").write_bytes(raw_observations)
    (path / "plan.synthetic.json").write_bytes(raw_plan)
    return hashlib.sha256(raw_plan).hexdigest()


class PortfolioStudyTests(unittest.TestCase):
    def compare_variant(self, change, *, repin=True, retain_declared_plan=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            pin = prepare_variant(path, change, repin=repin)
            if retain_declared_plan:
                pin = API["PLAN_SHA256"]
            return API["compare"](BINARY, path, pin)

    def test_bundled_holdout_cost_reversal_through_actual_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.run(
                [sys.executable, "-I", "-B", str(SCRIPT), "--binary", str(BINARY)],
                cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=65,
            )
        self.assertEqual(process.returncode, 0, process.stderr)
        receipt = json.loads(process.stdout)
        self.assertEqual(receipt["status"], "computed")
        self.assertFalse(receipt["research_validated"])
        self.assertFalse(receipt["deployment_permitted"])
        self.assertFalse(receipt["net_improved"])
        self.assertTrue(receipt["after_cost_reversal"])
        self.assertEqual(receipt["split_evidence"], {
            "clock_source": "declared_synthetic_clocks",
            "historical_preregistration_verified": False,
            "independently_sealed_holdout_verified": False,
        })
        self.assertEqual(receipt["usage"], {
            "replay_attempts": 2, "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0,
        })
        study = receipt["study"]
        self.assertTrue(study["development"]["excluded_from_replay"])
        self.assertLess(study["development"]["until_utc_s"], study["holdout"]["from_utc_s"])
        self.assertLess(study["rules_frozen_utc_s"], study["holdout"]["from_utc_s"])
        arms = receipt["comparison"]["arms"]
        baseline, candidate = arms["baseline"], arms["candidate"]
        baseline_query, candidate_query = (dict(arm["replay"]["bindings"]) for arm in (baseline, candidate))
        self.assertEqual(baseline_query.pop("score_field"), "baseline")
        self.assertEqual(candidate_query.pop("score_field"), "baseline_plus_fixed_overlay")
        self.assertEqual(baseline_query, candidate_query)
        self.assertEqual(
            [period["decision_utc_s"] for period in baseline_query["periods"]],
            [1100, 1200, 1300],
        )
        for arm, gross, fees, net, drawdown, turnover, terminal in (
            (baseline, 60, 20, 40, 0.015, 3100, 2040),
            (candidate, 70, 40, 30, 0.025, 5790, 2030),
        ):
            self.assertEqual(
                [arm["metrics"][field] for field in ("gross_pnl_minor", "fees_minor", "net_pnl_minor")],
                [gross, fees, net],
            )
            self.assertEqual(arm["metrics"]["gross_traded_notional_minor"], turnover)
            self.assertAlmostEqual(arm["metrics"]["max_drawdown"], drawdown)
            ledger = arm["replay"]["result"]["ledger"]
            self.assertTrue(arm["replay"]["result"]["ledger_verified"])
            self.assertEqual(ledger[-1], {"cash": terminal, "positions": {}})
        self.assertEqual(baseline["replay"]["result"]["periods"][1]["targets"], ["STUDY_SYNTHETIC_A", "STUDY_SYNTHETIC_B"])
        self.assertEqual(candidate["replay"]["result"]["periods"][1]["targets"], ["STUDY_SYNTHETIC_A", "STUDY_SYNTHETIC_C"])
        contribution = receipt["comparison"]["contribution"]
        self.assertEqual(contribution["orientation"], "candidate_minus_baseline")
        self.assertEqual(contribution["gross_pnl_minor"], 10)
        self.assertEqual(contribution["fees_minor"], 20)
        self.assertEqual(contribution["net_pnl_minor"], -10)
        self.assertAlmostEqual(contribution["net_return"], -0.005)
        self.assertAlmostEqual(contribution["max_drawdown"], 0.01)
        self.assertIsNone(receipt["comparison"]["uncertainty"])
        self.assertFalse(receipt["comparison"]["runtime_dependency_hashes_verified"])

    def test_plan_and_source_drift_are_refused(self):
        blocked = self.compare_variant(
            lambda plan, _: plan.update(rules_frozen_utc_s=949), retain_declared_plan=True,
        )
        self.assert_preflight_block(blocked, "plan_sha256_mismatch")
        blocked = self.compare_variant(
            lambda _, data: data["holdout_quotes"][0].update(ask_minor=102), repin=False,
        )
        self.assert_preflight_block(blocked, "observations_sha256_mismatch")

    def test_overlap_budget_and_incomplete_or_late_sources_fail_without_replay(self):
        def late_signal(_, data):
            data["holdout_scores"][0]["overlay"]["received_at_utc_s"] = 1101

        def late_quote(_, data):
            data["holdout_quotes"][0]["published_at_utc_s"] = 1121

        for reason, change in (
            ("split_or_freeze_overlap", lambda plan, _: plan.update(rules_frozen_utc_s=1000)),
            ("invalid_budget", lambda plan, _: plan["budget"].update(max_replay_invocations=1)),
            ("incomplete_holdout_score_grid", lambda _, data: data["holdout_scores"].pop()),
            ("incomplete_holdout_quote_grid", lambda _, data: data["holdout_quotes"][0].update(period_end_utc_s=1121)),
            ("score_observation_unavailable", late_signal),
            ("quote_observation_unavailable", late_quote),
            ("roster_observation_unavailable", lambda _, data: data["holdout_rosters"][0].update(received_at_utc_s=1101)),
        ):
            with self.subTest(reason=reason):
                self.assert_preflight_block(self.compare_variant(change), reason)

    def test_rust_blocked_candidate_withholds_paired_metrics(self):
        def capacity_gap(_, data):
            for row in data["holdout_quotes"]:
                if row["instrument"] == "STUDY_SYNTHETIC_C" and row["period_end_utc_s"] == 1220:
                    row["ask_lots"] = 0

        result = self.compare_variant(capacity_gap)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block"], {"stage": "replay", "reason": "paired_replay_incomplete"})
        self.assertEqual(result["usage"]["replay_attempts"], 2)
        self.assertIsNone(result["comparison"])
        self.assertIsNone(result["net_improved"])
        self.assertIsNone(result["after_cost_reversal"])
        baseline, candidate = result["attempts"]
        self.assertEqual(baseline["status"], "computed")
        self.assertEqual(candidate["status"], "blocked")
        self.assertEqual(candidate["block"]["reason"], "insufficient_liquidity")
        self.assertNotIn("metrics", baseline)
        self.assertNotIn("metrics", candidate)

    def test_snapshot_excludes_development_and_uses_conservative_component_clocks(self):
        _, query, _, scores, _ = API["prepare"](FIXTURES, API["PLAN_SHA256"])
        records = json.loads(scores)["records"]
        self.assertEqual({row["key"]["period_end_utc_s"] for row in records}, {1050, 1150, 1250})
        self.assertEqual(query["score_snapshot_sha256"], hashlib.sha256(scores).hexdigest())
        groups = {}
        for row in records:
            key = row["key"]
            groups.setdefault((key["instrument"], key["period_end_utc_s"]), {})[key["field"]] = row
        for group in groups.values():
            baseline, overlay = group["baseline"], group["candidate_overlay"]
            derived = group["baseline_plus_fixed_overlay"]
            self.assertEqual(derived["value"], baseline["value"] + overlay["value"])
            for field in ("published_at_utc_s", "received_at_utc_s"):
                self.assertEqual(derived[field], max(baseline[field], overlay[field]))

    def assert_preflight_block(self, result, reason):
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block"], {"stage": "preflight", "reason": reason})
        self.assertEqual(result["usage"]["replay_attempts"], 0)
        self.assertIsNone(result["comparison"])
        self.assertIsNone(result["net_improved"])
        self.assertIsNone(result["after_cost_reversal"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
