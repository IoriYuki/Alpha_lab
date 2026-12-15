"""Offline checks for the pinned synthetic Qlib optimizer worker."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OPT = ROOT / "third_party/qlib/qlib/contrib/strategy/optimizer/optimizer.py"
BASE = ROOT / "third_party/qlib/qlib/contrib/strategy/optimizer/base.py"
ADAPTER = ROOT / "workers/qlib_optimizer/adapter.py"
PLAN = json.loads((ROOT / "examples/research/portfolio-optimizer/protocol.synthetic.json").read_bytes())
BLOBS = {BASE: "715fd498140ff975424355188804f3c7147b41d9", OPT: "a5fb7631275b3badb95626f6815d30a71d999d4d"}


def pinned(path):
    raw = path.read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    if blob != BLOBS[path]:
        raise ValueError("unexpected Qlib source")
    return raw.decode()


source = pinned(OPT).replace("from .base import BaseOptimizer", pinned(BASE), 1) + "\n" + ADAPTER.read_text()
NS = {"__name__": "qlib_optimizer_offline_test"}
exec(compile(source, "fixed_qlib_optimizer_worker", "exec"), NS)
solve = NS["solve"]
JOB = {"method": "gmv", "model": PLAN["model"], "nav_minor": 1990,
       "positions_minor": [1000, 500, 0], "scores": [3, 2, 1], "turnover_limit_bps": 9000}


class OptimizerTests(unittest.TestCase):
    def test_pinned_source_is_verbatim(self):
        self.assertEqual(PLAN["engine_commit"], "8a165037314818e6d6b93dc165841e5582063a74")
        with patch.object(Path, "read_bytes", return_value=b"drift"):
            with self.assertRaises(ValueError):
                pinned(OPT)
        self.assertIn("MIT License", (ROOT / "third_party/qlib/LICENSE").read_text())

    def test_synthetic_gmv_and_mvo_match_reference(self):
        # Analytic interior optimum of min lambda*w'Sw - r'w under sum(w)=1.
        # Verify the extra bounds are slack before using this independent oracle.
        for method in ("gmv", "mvo"):
            diagonal = JOB["model"]["covariance_diagonal"]
            r = JOB["scores"] if method == "mvo" else [0] * 3
            penalty = JOB["model"]["mvo_lambda"] if method == "mvo" else 1
            nu = (sum(x / v for x, v in zip(r, diagonal)) - 2 * penalty) / sum(1 / v for v in diagonal)
            target = [(x - nu) / (2 * penalty * v) for x, v in zip(r, diagonal)]
            self.assertTrue(all(0 < w < 1 for w in target))
            self.assertAlmostEqual(sum(target), 1.0)
            turnover = sum(abs(w - p / JOB["nav_minor"]) for w, p in zip(target, JOB["positions_minor"]))
            self.assertLess(turnover, JOB["turnover_limit_bps"] / 10_000)
            for actual, expected in zip(solve(dict(JOB, method=method)), target, strict=True):
                self.assertAlmostEqual(actual, expected, places=6)

    def test_solver_failure_or_warning_fails_closed_once(self):
        with patch.object(NS["so"], "minimize", side_effect=RuntimeError("scipy failure")) as call:
            with self.assertRaises(RuntimeError):
                solve(JOB)
            self.assertEqual(call.call_count, 1)
        failed = SimpleNamespace(success=False, status=9, x=NS["np"].array([.3, .4, .3]))
        with patch.object(NS["so"], "minimize", return_value=failed) as call:
            self.assertIsNone(solve(JOB))
            self.assertEqual(call.call_count, 1)

    def test_invalid_method_rejected_before_solver(self):
        with patch.object(NS["so"], "minimize") as call:
            with self.assertRaises(ValueError):
                solve(dict(JOB, method="rp"))
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
