"""Isolated HTTP/official MCP acceptance for independently checked grid outcomes.

Run with ALPHALAB_TEST_BINARY=/absolute/alpha-lab python3 -I -B this-file.
ALPHALAB_GRID_OUTCOMES_REPORT optionally saves sanitized observations. All state,
grants and trusted negative workers belong to disposable test directories. No
model, remote data, existing ledger or scientific adoption is exercised.
"""

import asyncio
from contextlib import asynccontextmanager
import hashlib
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryFile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GRID = (("w11", "factor_grid_11_v1", 1, 1),
        ("w22", "factor_grid_22_v1", 2, 2),
        ("w12", "factor_grid_12_v1", 1, 2))
QUESTION = "SYNTHETIC ONLY: count independently checked fixed grid candidates and all invocation costs."
METHOD = "independent_weighted_difference_pit_oracle"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


audit = load("_outcome_audit_fixture", ROOT / "tests/research_audit_http.py")
transport = load("_outcome_sdk_fixture", ROOT / "tests/test_research_run_tools.py")
BASE = audit.helper.BASE
ENDPOINT = BASE + "/factor-grid-outcomes"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class FactorGridOutcomesTests(unittest.IsolatedAsyncioTestCase):
    observations = {}

    @classmethod
    def setUpClass(cls):
        audit.ResearchAuditHttpTests.setUpClass()
        cls.binary = audit.ResearchAuditHttpTests.binary

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("ALPHALAB_GRID_OUTCOMES_REPORT")
        if target:
            document = {"scope": "isolated_synthetic_grid_outcomes_acceptance",
                        "binary": str(cls.binary), "binary_sha256": sha(cls.binary.read_bytes()),
                        "observed_cases": cls.observations,
                        "real_model_calls": 0, "scientific_validation": False}
            Path(target).write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")

    def setUp(self):
        self.fixture = audit.ResearchAuditHttpTests("runTest")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)
        self.transcript = []

    @asynccontextmanager
    async def client(self, *, reviewer=False, workerless=False):
        settings = {"PATH": str(self.h.root / "no-mcp-workers") if workerless else os.environ.get("PATH", os.defpath)}
        origin = f"http://{self.h.host}:{self.h.port}"
        if reviewer:
            settings.update(RESEARCH_AUDIT_URL=origin, RESEARCH_AUDITOR_TOKEN=self.fixture.reviewer_token)
        else:
            settings.update(SYNTHETIC_RUN_URL=origin, SYNTHETIC_RUN_TOKEN=self.h.agent_token,
                            ALPHALAB_RESEARCH_GRID_TOOLS="1")
        with TemporaryFile() as diagnostics:
            async with transport.connected(settings, diagnostics, self.binary) as session:
                names = {tool.name for tool in (await session.list_tools()).tools}
                expected = {"research_pit_ic", "research_portfolio_replay"}
                expected |= ({"get_audit_evidence", "verify_research_attempt"} if reviewer else
                             {"submit_research", "get_run_status", "get_factor_grid", "get_factor_grid_outcomes"})
                self.assertEqual(names, expected)
                yield session

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        value = response.structuredContent
        self.assertIsInstance(value, dict)
        self.assertEqual([json.loads(item.text) for item in response.content if item.type == "text"], [value])
        encoded = response.model_dump_json()
        for secret in (self.h.token, self.h.agent_token, self.fixture.reviewer_token):
            self.assertNotIn(secret, encoded)
        return value

    @staticmethod
    def body(key, slot):
        fixture = next(fixture for candidate, fixture, _, _ in GRID if candidate == slot)
        return {"idempotency_key": f"{key}.{slot}", "question": QUESTION, "fixture": fixture, "budget_units": 1}

    async def submit(self, session, key, slot):
        body = self.body(key, slot)
        run = self.unwrap(await session.call_tool("submit_research", body))
        self.transcript.append({"ordinal": len(self.transcript) + 1, "slot": slot,
                                "idempotency_key": body["idempotency_key"], "run_id": run["run_id"]})
        return run

    async def finish(self, run, expected="succeeded"):
        self.h.approve(run, owner=audit.AUTHOR)
        return await asyncio.to_thread(self.h.terminal, run["run_id"], expected,
                                       owner=audit.AUTHOR, spent=1, attempts=1)

    def raw_outcome(self, key, *, owner=audit.AUTHOR):
        connection = http.client.HTTPConnection(self.h.host, self.h.port, timeout=10)
        try:
            connection.request("POST", ENDPOINT, canonical({"study_key": key}),
                               {"Authorization": "Bearer " + self.h.token,
                                "X-Alpha-User-Id": owner, "Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200, raw)
            for secret in (self.h.token, self.h.agent_token, self.fixture.reviewer_token):
                self.assertNotIn(secret.encode(), raw)
            return raw
        finally:
            connection.close()

    async def outcome(self, session, key):
        value = self.unwrap(await session.call_tool("get_factor_grid_outcomes", {"study_key": key}))
        self.assertEqual(value, json.loads(self.raw_outcome(key)))
        self.assertEqual(value["study_key"], key)
        self.assertEqual(value["scope"], "synthetic_factor_grid_outcomes")
        self.assertEqual(value["policy_version"], "grid-outcomes-v1")
        self.assertIs(value["synthetic_only"], True)
        self.assertIs(value["read_only"], True)
        for field in ("research_validated", "deployment_permitted", "review_signature_created"):
            self.assertIs(value[field], False)
        self.assertIsNone(value["counts"]["http_submissions"])
        self.assertEqual(value["counting"]["http_submissions"], "not_recorded")
        self.assertEqual(value["counting"]["cpu_scope"], "attempt_thread_plus_reaped_subprocesses")
        self.assertEqual(value["audit_evidence"], "configured_snapshot")
        self.assertEqual([row["slot"] for row in value["slots"]], [row[0] for row in GRID])
        self.assertEqual([row["slots"] for row in value["models"]], [["w11", "w22"], ["w12"]])
        self.assertIsNone(value["costs"]["real_full_cost_usd"])
        return value

    def assert_models(self, outcome):
        for row, (slot, fixture, left, right) in zip(outcome["slots"], GRID, strict=True):
            divisor = math.gcd(left, right)
            coefficients = {"left_weight": left // divisor, "right_weight": right // divisor}
            expected_hash = sha(canonical({"version": "positive-coefficient-ratio-v1",
                                          "plan_sha256": outcome["plan_sha256"], **coefficients}))
            self.assertEqual(row["fixture"], fixture)
            self.assertEqual(row["normalized_coefficients"], coefficients)
            self.assertEqual(row["model_sha256"], expected_hash)
        self.assertNotEqual(outcome["slots"][0]["factor_sha256"], outcome["slots"][1]["factor_sha256"])
        self.assertEqual(outcome["slots"][0]["model_sha256"], outcome["slots"][1]["model_sha256"])
        self.assertNotEqual(outcome["slots"][0]["model_sha256"], outcome["slots"][2]["model_sha256"])
        self.assertEqual(outcome["counts"]["distinct_candidate_models"], 2)
        self.assertEqual(outcome["counts"]["duplicate_registered_runs"], 1)

    def assert_costs(self, outcome, runs, *, exit_code=0):
        total = 0
        for row in outcome["slots"]:
            run = runs[row["slot"]]
            attempt = run["attempts"][0]
            usage = attempt["manifest"]["resource_usage"]
            self.assertEqual(usage["method"], "linux_rusage_thread_wait4")
            self.assertEqual(len(usage["subprocesses"]), 2 if run["status"] == "succeeded" else 1)
            expected_workers = [run["definition"]["recipe"]["manifest"]["transformation"]["generator_worker_sha256"],
                                run["definition"]["execution_admission"]["grid_plan"]["engine"]["worker_sha256"]]
            self.assertIsNone(usage["thread"]["reason"])
            measured = usage["thread"]["user_cpu_us"] + usage["thread"]["system_cpu_us"]
            for index, process in enumerate(usage["subprocesses"]):
                self.assertEqual(process["sequence"], index + 1)
                self.assertEqual(process["worker_sha256"], expected_workers[index])
                self.assertEqual(process["state"], "exited")
                self.assertEqual(process["exit_code"], exit_code)
                self.assertIsNone(process["reason"])
                measured += process["user_cpu_us"] + process["system_cpu_us"]
            self.assertEqual(usage["total_cpu_us"], measured)
            self.assertIsNone(usage["total_cpu_reason"])
            self.assertEqual(row["execution_cpu_us"], measured)
            self.assertIsNone(row["cpu_reason"])
            self.assertEqual(row["charged_attempts"], 1)
            self.assertEqual(row["work_units"], attempt["spent_units"])
            self.assertEqual(row["manifest_sha256"], attempt["manifest_sha256"])
            self.assertEqual(row["definition_sha256"], run["definition_sha256"])
            self.assertEqual(row["run_id"], run["run_id"])
            self.assertEqual(row["attempt"], 1)
            total += measured
        self.assertEqual(outcome["costs"], {"work_units": 3, "execution_cpu_us": total,
                                          "cpu_reason": None, "paid_api_usd": 0,
                                          "real_full_cost_usd": None})
        self.assertEqual(outcome["counts"]["charged_attempts"], 3)
        self.assertEqual(outcome["counts"]["terminal_runs"], 3)
        return total

    def assert_ratios(self, outcome, raw_matches, unique_matches, *, reason=None):
        c = outcome["costs"]
        expected = {"raw_matched_per_charged_attempt": (raw_matches, 3),
                    "unique_matched_per_candidate": (unique_matches, 2),
                    "work_units_per_unique_match": (3, unique_matches),
                    "execution_cpu_us_per_unique_match": (c["execution_cpu_us"], unique_matches),
                    "paid_api_usd_per_unique_match": (0, unique_matches)}
        self.assertEqual(set(outcome["ratios"]), set(expected))
        for name, (numerator, denominator) in expected.items():
            ratio = outcome["ratios"][name]
            self.assertEqual(ratio["numerator"], numerator)
            self.assertEqual(ratio["denominator"], denominator)
            wanted_reason = reason or ("zero_denominator" if denominator == 0 else None)
            self.assertEqual(ratio["reason"], wanted_reason)
            if wanted_reason:
                self.assertIsNone(ratio["value"])
            else:
                self.assertAlmostEqual(ratio["value"], numerator / denominator, delta=1e-12)

    async def verify(self, session, assigned, verdict):
        args = {"review_id": assigned["review_id"], **self.fixture.verify_body(assigned)}
        projected = self.unwrap(await session.call_tool("verify_research_attempt", args))
        self.assertEqual(projected["status"], "reviewed")
        self.assertEqual(projected["verdict"], verdict)
        status, full = self.fixture.call("GET", audit.REVIEWS + "/" + assigned["review_id"], role="reviewer")
        self.assertEqual(status, 200)
        self.fixture.assert_review(full)
        self.assertEqual(projected["verification_sha256"], full["verification_sha256"])
        self.assertNotEqual(full["author_principal"], full["reviewer_principal"])
        repeated = self.unwrap(await session.call_tool("verify_research_attempt", args))
        self.assertEqual(repeated, projected)
        return full

    def assert_review_bindings(self, outcome, reviews):
        for row in outcome["slots"]:
            if row["slot"] not in reviews:
                continue
            receipt = reviews[row["slot"]]
            review = row["review"]
            self.assertEqual(review["review_id"], receipt["review_id"])
            self.assertEqual(review["assignment_sha256"], receipt["assignment_sha256"])
            self.assertEqual(review["verification_sha256"], receipt["verification_sha256"])
            self.assertEqual(review["status"], receipt["verdict"])
            self.assertEqual(review["method"], receipt["verification"]["metrics"]["method"])
            self.assertEqual(receipt["manifest_sha256"], row["manifest_sha256"])
            self.assertEqual(receipt["definition_sha256"], row["definition_sha256"])
            self.assertEqual(receipt["run_id"], row["run_id"])
            self.assertEqual(receipt["attempt"], row["attempt"])

    def ledger_hashes(self):
        return {"research": sha((self.h.research / "runs.sqlite3").read_bytes()),
                "audit": sha((self.fixture.audit / "audit.sqlite3").read_bytes())}

    async def assert_restart(self, key, final, runs):
        before = self.ledger_hashes()
        raw = self.raw_outcome(key)
        snapshot = {slot: self.h.get(run["run_id"], owner=audit.AUTHOR) for slot, run in runs.items()}
        async with self.client() as session:
            self.assertEqual(await self.outcome(session, key), final)
        self.assertEqual(self.ledger_hashes(), before)
        self.h.path_override = None
        self.fixture.audit_read_only = True
        self.fixture.restart(without_python=True)
        self.assertEqual(self.raw_outcome(key), raw)
        async with self.client(workerless=True) as session:
            self.assertEqual(await self.outcome(session, key), final)
            self.assertEqual(await self.outcome(session, key), final)
        for slot, run in runs.items():
            self.assertEqual(self.h.get(run["run_id"], owner=audit.AUTHOR), snapshot[slot])
        self.assertEqual(self.ledger_hashes(), before)
        return {"before": before, "after": self.ledger_hashes(), "http_bytes_sha256": sha(raw),
                "byte_identical_after_workerless_restart": True}

    def record(self, name, *, key, final, runs, reviews, immutable, extra=None):
        document = {"study_key": key, "primary_cohort_submit_requests": len(self.transcript),
                    "request_transcript": self.transcript, "outcome": final,
                    "attempts": {slot: {"run_id": run["run_id"], "definition_sha256": run["definition_sha256"],
                                        "manifest_sha256": run["manifest_sha256"], "manifest": run["manifest"],
                                        "status": run["status"]} for slot, run in runs.items()},
                    "reviews": {slot: {field: review[field] for field in
                                        ("review_id", "run_id", "attempt", "definition_sha256", "manifest_sha256",
                                         "assignment_sha256", "verification_sha256", "verdict")}
                                for slot, review in reviews.items()}, "immutability": immutable, **(extra or {})}
        for secret in (self.h.token, self.h.agent_token, self.fixture.reviewer_token):
            self.assertNotIn(secret, json.dumps(document))
        self.observations[name] = document

    async def test_success_reviews_deduplicate_models_but_charge_every_attempt(self):
        self.fixture.start()
        key = "outcome-success"
        runs, reviews, stages = {}, {}, {}
        async with self.client() as author, self.client(reviewer=True) as reviewer:
            self.assertTrue((await author.call_tool("get_factor_grid_outcomes", {"study_key": key})).isError)
            for bad in ({"study_key": key, "owner": audit.OTHER}, {"study_key": "../forbidden"}, {"study_key": 3}):
                self.assertTrue((await author.call_tool("get_factor_grid_outcomes", bad)).isError)
            runs["w11"] = await self.submit(author, key, "w11")
            duplicate = await self.submit(author, key, "w11")
            self.assertEqual(duplicate, runs["w11"])
            for slot in ("w22", "w12"):
                runs[slot] = await self.submit(author, key, slot)
            self.assertEqual(len(self.transcript), 4)
            self.assertEqual(len({entry["run_id"] for entry in self.transcript}), 3)
            stages["before_approval"] = await self.outcome(author, key)
            self.assertEqual(stages["before_approval"]["status"], "incomplete")
            self.assertEqual(stages["before_approval"]["costs"]["execution_cpu_us"], 0)
            self.assertTrue(all(item["reason"] == "grid_incomplete" for item in stages["before_approval"]["ratios"].values()))
            for slot, _, _, _ in GRID:
                runs[slot] = await self.finish(runs[slot])
            stages["no_reviews"] = await self.outcome(author, key)
            self.assert_costs(stages["no_reviews"], runs)
            self.assert_ratios(stages["no_reviews"], 0, 0, reason="reviews_incomplete")
            self.assertTrue(all(row["review"]["status"] == "not_assigned" for row in stages["no_reviews"]["slots"]))
            assignments = {slot: self.fixture.assign(run) for slot, run in runs.items()}
            stages["assigned"] = await self.outcome(author, key)
            self.assertTrue(all(row["review"]["status"] == "assigned" for row in stages["assigned"]["slots"]))
            first = assignments["w11"]
            self.assertEqual(self.fixture.call("POST", audit.REVIEWS + "/" + first["review_id"] + "/verify",
                                              self.fixture.verify_body(first))[0], 403)
            for index, (slot, _, _, _) in enumerate(GRID):
                reviews[slot] = await self.verify(reviewer, assignments[slot], "matched")
                self.assertEqual(reviews[slot]["verification"]["metrics"]["method"], METHOD)
                current = await self.outcome(author, key)
                stages[f"verified_{index + 1}"] = current
                self.assertEqual(current["counts"]["raw_matched_attempts"], index + 1)
                self.assertEqual(current["counts"]["unique_matched_models"], (0, 1, 2)[index])
                self.assert_ratios(current, index + 1, (0, 1, 2)[index],
                                   reason="reviews_incomplete" if index < 2 else None)
            final = current
            self.assertEqual(final["status"], "complete")
            self.assertEqual(final["counts"]["registered_runs"], 3)
            self.assert_models(final)
            self.assert_costs(final, runs)
            self.assert_review_bindings(final, reviews)
            scores = {}
            for slot in ("w11", "w22"):
                docs = runs[slot]["definition"]["inputs"]["documents"]
                scores[slot] = [row["value"] for row in json.loads(next(d["content"] for d in docs if d["slot"] == "scores"))["records"]]
            self.assertEqual(scores["w22"], [2 * value for value in scores["w11"]])
            self.assertEqual(final["ratios"]["work_units_per_unique_match"]["value"], 1.5)
            # Other-owner registrations are a separate transcript, never inflated into the primary four requests.
            foreign = self.h.submit(self.body(key, "w11"), owner=audit.OTHER)
            foreign_outcome = json.loads(self.raw_outcome(key, owner=audit.OTHER))
            self.assertEqual(foreign_outcome["slots"][0]["run_id"], foreign["run_id"])
            self.assertNotEqual(foreign_outcome["study_instance_sha256"], final["study_instance_sha256"])
            self.assertTrue(all(run["run_id"] not in json.dumps(foreign_outcome) for run in runs.values()))
            self.assertNotIn(foreign["run_id"], json.dumps(await self.outcome(author, key)))
            for run in runs.values():
                self.assertEqual(self.h.call("GET", BASE + "/" + run["run_id"], owner=audit.OTHER)[0], 404)
                before = self.h.get(run["run_id"], owner=audit.AUTHOR)
                self.h.approve(before, owner=audit.AUTHOR)
                self.assertEqual(self.h.get(run["run_id"], owner=audit.AUTHOR), before)
        immutable = await self.assert_restart(key, final, runs)
        self.record("success", key=key, final=final, runs=runs, reviews=reviews, immutable=immutable,
                    extra={"stages": stages, "positive_scaling_scores": scores,
                           "separate_foreign_cohort_submissions": 1})

    def install_worker(self, kind):
        directory = self.h.root / "trusted-test-worker"
        directory.mkdir()
        script = directory / "python3"
        if kind == "exit7":
            script.write_text("#!/bin/sh\nexit 7\n")
        else:
            # Actual pinned computation is performed first; only this explicit
            # trusted negative transport alters one reported numeric value.
            script.write_text(f"#!{sys.executable}\n" +
                              "import json,subprocess,sys\n" +
                              f"p=subprocess.run([{sys.executable!r},*sys.argv[1:]],input=sys.stdin.buffer.read(),capture_output=True,timeout=20)\n" +
                              "if p.returncode: sys.exit(p.returncode)\n" +
                              "value=json.loads(p.stdout)\n" +
                              "if value.get('engine') == 'qlib.calc_ic' and 'periods' in value:\n" +
                              " value['periods'][0]['pearson_ic']=0.0\n" +
                              " sys.stdout.write(json.dumps(value,separators=(',',':')))\n" +
                              "else: sys.stdout.buffer.write(p.stdout)\n")
        script.chmod(0o700)
        self.h.path_override = str(directory)

    async def negative_cohort(self, kind, expected, verdict):
        self.install_worker(kind)
        self.fixture.start()
        key = "outcome-" + kind
        runs, reviews = {}, {}
        async with self.client() as author, self.client(reviewer=True) as reviewer:
            for slot, _, _, _ in GRID:
                run = await self.submit(author, key, slot)
                runs[slot] = await self.finish(run, expected)
            no_review = await self.outcome(author, key)
            if expected == "failed":
                self.assertEqual(no_review["status"], "complete")
                for run in runs.values():
                    self.assertIsNone(run["result"])
                    self.assertEqual(run["manifest"]["error"], "worker_failed")
            else:
                self.assertEqual(no_review["status"], "incomplete")
                for run in runs.values():
                    self.assertEqual(run["result"]["calculation"]["periods"][0]["pearson_ic"], 0.0)
            for slot, run in runs.items():
                reviews[slot] = await self.verify(reviewer, self.fixture.assign(run), verdict)
            final = await self.outcome(author, key)
            self.assertEqual(final["status"], "complete")
            self.assert_models(final)
            self.assert_costs(final, runs, exit_code=7 if expected == "failed" else 0)
            self.assertEqual(final["counts"]["succeeded_runs"], 0 if expected == "failed" else 3)
            self.assertEqual(final["counts"]["raw_matched_attempts"], 0)
            self.assertEqual(final["counts"]["unique_matched_models"], 0)
            self.assertTrue(all(model["status"] == "not_matched" for model in final["models"]))
            self.assert_ratios(final, 0, 0)
            self.assert_review_bindings(final, reviews)
            if expected == "succeeded":
                legacy = await author.call_tool("get_factor_grid", {"study_key": key})
                self.assertTrue(legacy.isError, "legacy numerical grid must still reject inconsistent numeric results")
            self.assertEqual(self.h.call("POST", ENDPOINT, {"study_key": key}, owner=audit.OTHER)[0], 404)
        immutable = await self.assert_restart(key, final, runs)
        self.record(kind, key=key, final=final, runs=runs, reviews=reviews, immutable=immutable,
                    extra={"before_reviews": no_review, "negative_control": kind,
                           "database_or_audit_rewriting": False})

    async def test_failed_attempts_keep_costs_and_zero_unique_denominators(self):
        await self.negative_cohort("exit7", "failed", "blocked")

    async def test_real_independent_mismatches_do_not_qualify_author_results(self):
        await self.negative_cohort("wrong_numeric", "succeeded", "mismatch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
