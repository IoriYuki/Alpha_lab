"""Independent public-CLI acceptance for fixed synthetic signal controls.

Only disposable directories and the selected release executable are used. The
trace covers the CLI and its descendants; observations are engineering evidence,
not proof of a hostile-code sandbox or scientific/financial adoption.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", ROOT / "target/release/alpha-lab"))
FIXTURES = ROOT / "examples/research/signal-controls"
PROTOCOL_SHA256 = "7df0292211136b6968336546f0c2a38a055279bb504b2fa942d7e93fd7c08f03"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def tree_snapshot(directory):
    return {str(path.relative_to(directory)): None if path.is_dir() else sha(path.read_bytes())
            for path in sorted(directory.rglob("*"))}


class SignalControlsTests(unittest.TestCase):
    observations = {}

    @classmethod
    def setUpClass(cls):
        if not BINARY.is_absolute() or not BINARY.is_file():
            raise RuntimeError("Select an existing absolute ALPHALAB_TEST_BINARY")
        cls.tracer = shutil.which("strace")
        if not cls.tracer:
            raise RuntimeError("This network-observation acceptance requires strace")

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("ALPHALAB_SIGNAL_CONTROLS_REPORT")
        if target:
            Path(target).write_text(json.dumps({
                "scope": "isolated_synthetic_signal_controls_acceptance",
                "binary": str(BINARY), "binary_sha256": sha(BINARY.read_bytes()),
                "cases": cls.observations,
                "scientific_validation": False,
            }, ensure_ascii=False, indent=2) + "\n")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="alphalab-signal-controls-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.work = self.root / "cwd"
        self.work.mkdir()
        (self.work / "preserved-state").mkdir()
        (self.work / "preserved-state" / "sentinel").write_bytes(b"Synthetic test sentinel. Never a runtime database.\n")
        self.invocations = 0
        self.input_snapshot = tree_snapshot(FIXTURES)

    def invoke(self, *arguments, path=None, raw=b"", timeout=60):
        before = tree_snapshot(self.work)
        self.invocations += 1
        trace = self.root / f"trace-{self.invocations}.log"
        command = [self.tracer, "-f", "-qq", "-s", "256", "-e", "trace=network", "-o", str(trace),
                   str(BINARY), "research-signal-controls", *arguments]
        result = subprocess.run(command, cwd=self.work, env={"PATH": path if path is not None else os.environ.get("PATH", os.defpath)},
                                input=raw, capture_output=True, timeout=timeout, check=False)
        self.assertEqual(tree_snapshot(self.work), before, "The read-only CLI changed its isolated working tree")
        self.assertEqual(tree_snapshot(FIXTURES), self.input_snapshot, "A frozen source input changed")
        observed = trace.read_text()
        self.assertNotRegex(observed, r"\bAF_INET6?\b", "CLI or descendant attempted Internet-family socket activity")
        self.assertNotRegex(observed, r"\b(sendto|sendmsg|sendmmsg)\(", "CLI or descendant attempted network transmission")
        local_connects = [line for line in observed.splitlines() if re.search(r"\bconnect\(", line)]
        for line in local_connects:
            # CPython/libc may consult the absent local name-service cache while
            # importing dependencies. This is not an Internet connection or a
            # successful transfer; retain it explicitly rather than hiding it.
            self.assertRegex(line, r'connect\(\d+, \{sa_family=AF_UNIX, sun_path="/var/run/nscd/socket"\}, 110\) = -1 ENOENT')
        return result, {"working_tree_unchanged": True, "network_trace_sha256": sha(trace.read_bytes()),
                        "network_trace": observed, "internet_family_syscalls": 0,
                        "network_transmission_syscalls": 0, "failed_local_nscd_connections": len(local_connects)}

    def fixture_path(self, *, exit_seven=False):
        directory = self.root / ("exit-seven" if exit_seven else "no-python")
        directory.mkdir(exist_ok=True)
        if exit_seven:
            executable = directory / "python3"
            marker = directory / "invocations"
            executable.write_text("#!/bin/sh\nprintf 'started\\n' >> '" + str(marker) + "'\nexit 7\n")
            executable.chmod(0o700)
        return str(directory)

    def decode(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(result.stderr, b"")
        self.assertLess(len(result.stdout), 1_048_576)
        return json.loads(result.stdout)

    def assert_plan(self, plan):
        self.assertEqual(plan["scope"], "synthetic_signal_control_plan")
        self.assertEqual(plan["executable_sha256"], sha(BINARY.read_bytes()))
        self.assertEqual(plan["protocol_sha256"], PROTOCOL_SHA256)
        raw = (FIXTURES / "protocol.json").read_bytes()
        self.assertEqual(sha(raw), PROTOCOL_SHA256)
        self.assertEqual(plan["protocol"], json.loads(raw))
        self.assertEqual(plan["protocol"]["arms"], ["baseline", "current"])
        self.assertEqual(plan["protocol"]["budget"], {
            "max_attempts_per_arm": 3, "attempts_per_case_per_arm": 1, "retries": 0,
            "max_workers_per_attempt": 1, "cpu_seconds_per_worker": 5,
            "wall_seconds_per_worker": 15, "model_calls": 0, "paid_api_usd": 0,
        })
        cases = plan["protocol"]["cases"]
        self.assertEqual([case["id"] for case in cases], ["panel-1", "panel-2", "panel-3"])
        for case in cases:
            self.assertEqual(case["input_sha256"], sha((FIXTURES / case["file"]).read_bytes()))
        self.assertEqual(set(plan["worker_sha256"]), {"baseline", "current"})
        for digest in plan["worker_sha256"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertIs(plan["synthetic_only"], True)
        self.assertIs(plan["research_validated"], False)
        self.assertIs(plan["deployment_permitted"], False)

    def assert_input_truth(self):
        """Check numeric/timing construction independently of the truth labels."""
        panels = [json.loads((FIXTURES / f"panel-{index}.synthetic.json").read_bytes())["observations"]
                  for index in (1, 2, 3)]
        positive, null, late = panels
        self.assertEqual(len(positive), 6)
        for start in (0, 3):
            rows = positive[start:start + 3]
            self.assertEqual([row["score"] for row in rows], [-1, 0, 1])
            self.assertEqual([row["forward_return"] for row in rows], [-0.01, 0, 0.01])
            self.assertTrue(all(row["score_available_utc_s"] < row["decision_utc_s"] < row["label_end_utc_s"]
                                for row in rows))
            null_rows = null[start:start + 3]
            self.assertEqual([row["score"] for row in null_rows], [-1, 0, 1])
            returns = [row["forward_return"] for row in null_rows]
            self.assertEqual(returns[0], returns[2])
            self.assertNotEqual(returns[0], returns[1])
            self.assertEqual(returns, [0.01, -0.02, 0.01])
            # Average ranks of the tied endpoint returns are [2.5, 1, 2.5].
            # Their centered product with score ranks [-1, 0, 1] sums to zero.
            self.assertEqual(sum(a * b for a, b in zip((-1, 0, 1), (0.5, -1, 0.5))), 0)
            for before, after in zip(rows, null_rows, strict=True):
                self.assertEqual({k: v for k, v in before.items() if k != "forward_return"},
                                 {k: v for k, v in after.items() if k != "forward_return"})
        changes = [(index, key, row[key], late[index][key])
                   for index, row in enumerate(positive) for key in row if row[key] != late[index][key]]
        self.assertEqual(len(changes), 1)
        index, key, _, value = changes[0]
        self.assertEqual(key, "score_available_utc_s")
        self.assertEqual(value, late[index]["decision_utc_s"] + 1)
        return {"positive_scores": [-1, 0, 1], "positive_returns": [-0.01, 0, 0.01],
                "null_returns": [0.01, -0.02, 0.01], "late_changed_fields": 1, "lateness_seconds": 1}

    def assert_usage(self, usage, worker_sha, *, exit_code=None, launch_failed=False):
        self.assertEqual(usage["schema_version"], 1)
        self.assertEqual(usage["method"], "linux_rusage_thread_wait4")
        self.assertIs(type(usage["wall_ns"]), int)
        self.assertGreaterEqual(usage["wall_ns"], 0)
        self.assertEqual(len(usage["subprocesses"]), 1)
        worker = usage["subprocesses"][0]
        self.assertEqual(worker["sequence"], 1)
        self.assertEqual(worker["worker_sha256"], worker_sha)
        if launch_failed:
            self.assertIn(worker["state"], ("launch_failed", "not_started"))
            self.assertIsNone(worker["exit_code"])
        else:
            self.assertEqual(worker["state"], "exited")
            self.assertEqual(worker["exit_code"], exit_code)
            self.assertIsNone(worker["reason"])
            for field in ("wall_ns", "user_cpu_us", "system_cpu_us"):
                self.assertIs(type(worker[field]), int)
                self.assertGreaterEqual(worker[field], 0)
            self.assertIsNone(usage["thread"]["reason"])
            measured = sum(usage["thread"][name] + worker[name] for name in ("user_cpu_us", "system_cpu_us"))
            self.assertEqual(usage["total_cpu_us"], measured)
            self.assertIsNone(usage["total_cpu_reason"])

    def assert_comparison(self, value):
        self.assertEqual(value["schema_version"], 1)
        self.assertEqual(value["scope"], "synthetic_signal_control_comparison")
        self.assert_plan(value["plan"])
        self.assertEqual(set(value["arms"]), {"baseline", "current"})
        self.assertIs(value["synthetic_only"], True)
        for field in ("research_validated", "deployment_permitted", "full_rdagent_workflow_executed"):
            self.assertIs(value[field], False)
        self.assertIsNone(value["market_out_of_sample"])
        for arm, report in value["arms"].items():
            attempts = report["attempts"]
            self.assertEqual(len(attempts), 3)
            self.assertEqual([row["case_id"] for row in attempts], ["panel-1", "panel-2", "panel-3"])
            for row, case in zip(attempts, value["plan"]["protocol"]["cases"], strict=True):
                self.assertEqual(row["input_sha256"], case["input_sha256"])
                self.assertEqual(row["worker_sha256"], value["plan"]["worker_sha256"][arm])
                if row["receipt"] is not None:
                    receipt = row["receipt"]
                    self.assertEqual(receipt["input_sha256"], row["input_sha256"])
                    self.assertEqual(receipt["worker_sha256"], row["worker_sha256"])
                    self.assertEqual(receipt["arm"], arm)
                    self.assertEqual(receipt["scope"], "synthetic_signal_control_arm")
                    self.assertEqual(receipt["engine_commit"], value["plan"]["protocol"]["upstream"][arm + "_qlib_commit"])
                    self.assertEqual(receipt["runtime"], value["plan"]["runtime"])
                    self.assertIs(receipt["synthetic_only"], True)
                    for field in ("research_validated", "deployment_permitted", "full_rdagent_workflow_executed"):
                        self.assertIs(receipt[field], False)

    def assert_rates(self, report, *, unknown=False):
        for domain, negatives in (("signal", 1), ("leakage", 2)):
            confusion = report[domain]
            self.assertEqual(confusion["false_positive"], 0)
            self.assertEqual(confusion["false_negative"], 0)
            self.assertEqual(confusion["true_positive"], 0 if unknown else 1)
            self.assertEqual(confusion["true_negative"], 0 if unknown else negatives)
            self.assertEqual(confusion["unknown"], 1 + negatives if unknown else 0)
            for field, denominator in (("false_positive_rate", negatives), ("false_negative_rate", 1)):
                self.assertEqual(confusion[field], {"numerator": 0, "denominator": denominator,
                                                    "unknown": denominator if unknown else 0,
                                                    "value": None if unknown else 0.0})

    def test_plan_only_pins_sources_without_starting_any_worker(self):
        absent = self.fixture_path()
        result, trace = self.invoke("--plan-only", path=absent)
        plan = self.decode(result)
        self.assert_plan(plan)
        fail_path = self.fixture_path(exit_seven=True)
        repeated, repeated_trace = self.invoke("--plan-only", path=fail_path)
        self.assertEqual(self.decode(repeated), plan)
        self.assertFalse((Path(fail_path) / "invocations").exists())
        self.assertEqual(result.stdout, repeated.stdout)
        self.observations["plan_only"] = {"plan": plan, "trace": trace,
                                           "repeated_trace": repeated_trace, "worker_invocations": 0}

    def test_actual_paired_controls_match_numeric_truth_and_clock_rejection(self):
        truth = self.assert_input_truth()
        result, trace = self.invoke()
        value = self.decode(result)
        self.assert_comparison(value)
        self.assertEqual(value["status"], "complete")
        self.assertIs(value["expectations_met"], True)
        for arm, report in value["arms"].items():
            self.assertEqual([attempt["outcome"] for attempt in report["attempts"]],
                             ["signal", "no_signal", "rejected"])
            self.assert_rates(report)
            for index, attempt in enumerate(report["attempts"]):
                self.assert_usage(attempt["usage"], value["plan"]["worker_sha256"][arm], exit_code=0)
                receipt = attempt["receipt"]
                if index < 2:
                    self.assertEqual(receipt["status"], "computed")
                    self.assertIs(receipt["calculator_invoked"], True)
                    self.assertIsNone(receipt["rejection"])
                    self.assertIsNone(attempt["reason"])
                    self.assertEqual(len(receipt["periods"]), 2)
                    source = json.loads((FIXTURES / f"panel-{index + 1}.synthetic.json").read_bytes())["observations"]
                    for period, start in zip(receipt["periods"], (0, 3), strict=True):
                        self.assertEqual(period["sample_size"], 3)
                        self.assertEqual(period["decision_utc_s"], source[start]["decision_utc_s"])
                        self.assertEqual(period["label_end_utc_s"], source[start]["label_end_utc_s"])
                        self.assertAlmostEqual(period["rank_ic"], 1.0 if index == 0 else 0.0, delta=1e-12)
                        self.assertAlmostEqual(period["pearson_ic"], 1.0 if index == 0 else 0.0, delta=1e-12)
                else:
                    self.assertEqual(receipt["status"], "rejected")
                    self.assertEqual(receipt["reason"], "invalid_asof_order")
                    self.assertEqual(attempt["reason"], "invalid_asof_order")
                    self.assertIs(receipt["calculator_invoked"], False)
                    self.assertEqual(receipt["periods"], [])
                    self.assertEqual(receipt["rejection"], {
                        "stage": "shared_parse_request", "exception": "AdapterError",
                        "reason": "invalid_asof_order", "adapter_sha256": receipt["adapter_sha256"],
                    })
        self.observations["paired_controls"] = {"comparison": value, "independent_truth": truth, "trace": trace}

    def check_unavailable(self, *, exit_seven):
        path = self.fixture_path(exit_seven=exit_seven)
        result, trace = self.invoke(path=path)
        value = self.decode(result)
        self.assert_comparison(value)
        self.assertEqual(value["status"], "incomplete")
        self.assertIsNone(value["expectations_met"])
        for arm, report in value["arms"].items():
            self.assert_rates(report, unknown=True)
            for attempt in report["attempts"]:
                self.assertEqual(attempt["outcome"], "unknown")
                self.assertEqual(attempt["reason"], "execution_or_receipt_unavailable")
                self.assertIsNone(attempt["receipt"])
                self.assert_usage(attempt["usage"], value["plan"]["worker_sha256"][arm],
                                  exit_code=7 if exit_seven else None, launch_failed=not exit_seven)
        if exit_seven:
            self.assertEqual((Path(path) / "invocations").read_text().splitlines(), ["started"] * 6)
        self.observations["exit_seven" if exit_seven else "missing_python"] = {"comparison": value, "trace": trace}

    def test_missing_python_preserves_unknown_and_fixed_denominators(self):
        self.check_unavailable(exit_seven=False)

    def test_worker_exit_seven_retains_measurements_without_retry(self):
        self.check_unavailable(exit_seven=True)

    def test_cli_rejects_external_data_paths_urls_and_commands(self):
        path = self.fixture_path(exit_seven=True)
        rejected = []
        for arguments in (("--input", "/tmp/not-an-authorized-input.json"),
                          ("--protocol", "https://example.invalid/control.json"),
                          ("--binary", "/bin/true"), ("unregistered-panel",)):
            with self.subTest(arguments=arguments):
                result, trace = self.invoke(*arguments, path=path)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertFalse((Path(path) / "invocations").exists())
                rejected.append({"arguments": list(arguments), "exit_code": result.returncode, "trace": trace})
        self.observations["external_input_rejected"] = rejected


if __name__ == "__main__":
    unittest.main(verbosity=2)
