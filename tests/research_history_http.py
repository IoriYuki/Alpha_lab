#!/usr/bin/env python3
"""P1 isolated HTTP acceptance for terminal-attempt search and comparison.

Run: python3 -I -B tests/research_history_http.py
Optional ALPHALAB_PRIOR_RUN_BINARY=/absolute/prior-alpha-lab also exercises
actual prior-release persistence and comparison after an executable upgrade.
Uses the existing owner-scoped service, fresh loopback state and fixed synthetic
recipes. No Site, model, production data, external network or adoption is tested.
"""
import hashlib
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import sqlite3
import unittest

ROOT = Path(__file__).resolve().parents[1]
OWNER = "history-http-owner"
OTHER = "history-http-other-owner"
_spec = importlib.util.spec_from_file_location("_history_run_fixture", ROOT / "tests/research_runs_http.py")
helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helper)
SEARCH = helper.BASE + "/search"
COMPARE = helper.BASE + "/compare"


class ResearchHistoryHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        helper.ResearchRunsHttpTests.setUpClass()

    def setUp(self):
        self.h = helper.ResearchRunsHttpTests("test_pit_result_approval_owner_and_idempotency")
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def start(self, *, without_python=False):
        self.h.start(agent_owner=OWNER, without_python=without_python)

    def call(self, path, body, *, owner=OWNER, agent=False, method="POST"):
        return self.h.call(method, path, body,
                           owner=None if agent else owner,
                           token=self.h.agent_token if agent else "workspace")

    def request(self, path, body, **kwargs):
        code, value = self.call(path, body, **kwargs)
        self.assertEqual(code, 200, value)
        self.assertIs(value["research_validated"], False)
        self.assertIs(value["deployment_permitted"], False)
        return value

    def error(self, status, path, body, *, code=None, **kwargs):
        actual, value = self.call(path, body, **kwargs)
        self.assertEqual(actual, status, value)
        if code:
            self.assertIn(code, json.dumps(value))
        return value

    def raw(self, path, body):
        connection = http.client.HTTPConnection(self.h.host, self.h.port, timeout=10)
        try:
            connection.request("POST", path, body=body.encode("utf-8"),
                               headers={"Authorization":"Bearer " + self.h.agent_token,
                                        "Content-Type":"application/json"})
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            self.assertFalse(self.h.token in raw or self.h.agent_token in raw, "fixture capability leaked")
            return response.status, json.loads(raw)
        finally:
            connection.close()

    def completed(self, fixture, key, question, *, owner=OWNER, budget=1, expected="succeeded"):
        body = {"fixture":fixture, "idempotency_key":key, "question":question, "budget_units":budget}
        run = self.h.submit(body, owner=owner)
        self.h.approve(run, owner=owner)
        return self.h.terminal(run["run_id"], expected, owner=owner)

    @staticmethod
    def selection(run, attempt=None):
        return {"run_id":run["run_id"], "attempt":attempt or run["attempt_number"]}

    def compare(self, left, right, *, left_attempt=None, right_attempt=None, **kwargs):
        return self.request(COMPARE, {"left":self.selection(left, left_attempt),
                                      "right":self.selection(right, right_attempt)}, **kwargs)

    def assert_not_ranked(self, value):
        for field in ("ranking", "benchmark_comparison", "annualized_metrics", "out_of_sample_metrics"):
            self.assertIsNone(value[field])
        self.assertFalse({"winner", "rank", "delta"} & set(value))
        for metric in value["metrics"]:
            self.assertFalse({"winner", "rank", "delta"} & set(metric))

    def assert_not_comparable(self, value):
        self.assertEqual(value["status"], "not_comparable")
        self.assert_not_ranked(value)
        self.assertTrue(value["differences"])
        self.assertTrue(all(not metric["comparable"] for metric in value["metrics"]))

    def search(self, body, **kwargs):
        result = self.request(SEARCH, body, **kwargs)
        self.assertEqual(result["scope"], "synthetic_research_history")
        self.assertEqual(result["attempt_scope"], "terminal_attempts_only")
        self.assertIs(result["semantic_search"], False)
        self.assertLessEqual(result["scanned_candidates"], result["scan_limit"])
        self.assertEqual(result["scan_limit"], 512)
        self.assertLessEqual(len(result["matches"]), body.get("limit", 10))
        for item in result["matches"]:
            self.assertIn(item["status"], helper.TERMINAL)
            self.assertIsInstance(item["outcome_hint"]["message"], str)
            self.assertEqual(item["paid_api_cost_usd"], 0)
            self.assertIn(item["work_units"], (0, 1))
        return result

    def test_literal_related_duplicate_questions_and_owner_isolation(self):
        self.start(without_python=True)
        duplicate = "重复问题 F1 100%_ liquidity capacity review"
        left = self.completed("pit_ic_late_v1", "duplicate-one", duplicate, expected="blocked")
        right = self.completed("pit_ic_late_v1", "duplicate-two", duplicate, expected="blocked")
        related = self.completed("pit_ic_late_v1", "related", "CAPACITY alpha LIQUIDITY experiment", expected="blocked")
        self.completed("pit_ic_late_v1", "one-overlap", "liquidity solitary observation", expected="blocked")
        self.completed("pit_ic_late_v1", "unrelated", "unrelated momentum 100XY", expected="blocked")
        foreign = self.completed("pit_ic_late_v1", "foreign", duplicate + " FOREIGN_PRIVATE", owner=OTHER, expected="blocked")
        pending = self.h.submit({"fixture":"pit_ic_late_v1", "idempotency_key":"pending",
                                 "question":duplicate, "budget_units":1}, owner=OWNER)
        before = self.ledger()
        result = self.search({"query":"重复问题"}, agent=True)
        self.assertEqual({item["run_id"] for item in result["matches"]}, {left["run_id"], right["run_id"]})
        self.assertNotIn(pending["run_id"], json.dumps(result))
        self.assertNotIn(foreign["run_id"], json.dumps(result))
        self.assertNotIn("FOREIGN_PRIVATE", json.dumps(result))
        for item in result["matches"]:
            self.assertEqual(item["question"], duplicate)
            self.assertEqual(item["reason"], ["literal_question_substring"])
            self.assertEqual(item["matched_terms"], [])
        literal = self.search({"query":"%_"})
        self.assertEqual({item["run_id"] for item in literal["matches"]}, {left["run_id"], right["run_id"]})
        related_result = self.search({"query":"CAPACITY liquidity absent", "match_mode":"related"}, agent=True)
        self.assertEqual({item["run_id"] for item in related_result["matches"]}, {left["run_id"], right["run_id"], related["run_id"]})
        for item in related_result["matches"]:
            self.assertEqual(item["matched_terms"], ["capacity", "liquidity"])
            self.assertEqual(item["reason"], ["shared_question_terms"])
            self.assertEqual(item["term_overlap"], {"matched":2,"query":3,"required":2})
        self.assertEqual(self.search({"query":"CAPACITY liquidity"})["matches"], [])
        # >= half the distinct terms: unrelated single overlap must not match.
        narrowed = self.search({"query":"liquidity capacity absent unknown", "match_mode":"related"})
        self.assertEqual({item["run_id"] for item in narrowed["matches"]}, {left["run_id"], right["run_id"], related["run_id"]})
        self.assertEqual(self.search({"query":"重复问题", "fixture":"pit_ic_v1"})["matches"], [])
        self.assertEqual(self.search({"query":"重复问题", "status":"failed"})["matches"], [])
        other = self.search({"query":"重复问题"}, owner=OTHER)
        self.assertEqual([item["run_id"] for item in other["matches"]], [foreign["run_id"]])
        self.assertEqual(self.ledger(), before)

    def test_old_failed_attempt_and_blocked_evidence_survive_successful_retry(self):
        self.start(without_python=True)
        failed = self.completed("pit_ic_v1", "retry", "Failure must remain searchable", budget=2, expected="failed")
        late = self.completed("pit_ic_late_v1", "late", "Late evidence must remain searchable", expected="blocked")
        prior = self.search({"query":"searchable", "status":"failed"})
        self.assertEqual(len(prior["matches"]), 1)
        old_match = prior["matches"][0]
        self.assertEqual(old_match["run_id"], failed["run_id"])
        self.assertEqual(old_match["attempt"], 1)
        self.assertEqual(old_match["outcome_hint"]["error_code"], "worker_failed")
        self.assertIsNone(old_match["result_status"])
        self.h.stop()
        self.start()
        code, response = self.h.call("POST", helper.BASE + "/" + failed["run_id"] + "/approve",
                                     {"definition_sha256":failed["definition_sha256"], "expected_attempt":1}, owner=OWNER)
        self.assertEqual(code, 200, response)
        succeeded = self.h.terminal(failed["run_id"], "succeeded", owner=OWNER, spent=2, attempts=2)
        self.assertEqual(succeeded["attempts"][0], failed["attempts"][0])
        before = self.ledger()
        self.assertEqual(self.search({"query":"searchable", "status":"failed"})["matches"], [old_match])
        all_attempts = self.search({"query":"searchable"}, agent=True)["matches"]
        self.assertEqual({(item["run_id"],item["attempt"],item["status"]) for item in all_attempts},
                         {(failed["run_id"],1,"failed"),(failed["run_id"],2,"succeeded"),(late["run_id"],1,"blocked")})
        blocked = self.search({"status":"blocked", "fixture":"pit_ic_late_v1"})["matches"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["outcome_hint"]["block_stage"], "score")
        self.assertEqual(blocked[0]["outcome_hint"]["block_reason"], "incomplete_panel")
        comparison = self.compare(succeeded, succeeded, left_attempt=1, right_attempt=2, agent=True)
        self.assert_not_comparable(comparison)
        self.assertEqual(comparison["left"]["attempt_status"], "failed")
        self.assertIsNone(comparison["left"]["result_sha256"])
        self.assertEqual(comparison["right"]["attempt_status"], "succeeded")
        self.assert_not_comparable(self.compare(late, succeeded))
        self.assertEqual(self.ledger(), before)
        self.assertEqual(self.h.get(succeeded["run_id"], owner=OWNER), succeeded)

    def test_cursor_pins_attempt_snapshot_and_binds_all_filters_and_owner(self):
        self.start(without_python=True)
        original = [self.completed("pit_ic_late_v1", "page-" + str(i), "Pagination sentinel", expected="blocked") for i in range(3)]
        self.completed("pit_ic_late_v1", "foreign-page", "Pagination sentinel", owner=OTHER, expected="blocked")
        filters = {"query":"Pagination", "fixture":"pit_ic_late_v1", "status":"blocked", "limit":1}
        first = self.search(filters, agent=True)
        self.assertTrue(first["truncated"])
        self.assertIsInstance(first["next_cursor"], str)
        self.assertEqual(first["matches"][0]["run_id"], original[-1]["run_id"])
        later = self.completed("pit_ic_late_v1", "page-later", "Pagination sentinel", expected="blocked")
        before = self.ledger()
        ids = [first["matches"][0]["run_id"]]
        cursor = first["next_cursor"]
        for _ in range(4):
            if cursor is None:
                break
            page = self.search({**filters,"cursor":cursor}, agent=True)
            ids.extend(item["run_id"] for item in page["matches"])
            cursor = page["next_cursor"]
        self.assertIsNone(cursor)
        self.assertEqual(ids, [run["run_id"] for run in reversed(original)])
        self.assertNotIn(later["run_id"], ids)
        cursor = first["next_cursor"]
        for override in ({"query":"sentinel"},{"fixture":"pit_ic_v1"},{"status":"failed"},{"limit":2},{"match_mode":"related"}):
            self.error(400, SEARCH, {**filters,"cursor":cursor,**override}, code="invalid_input")
        self.error(400, SEARCH, {**filters,"cursor":cursor}, owner=OTHER, code="invalid_input")
        self.error(400, SEARCH, {**filters,"cursor":cursor + "x"}, code="invalid_input")
        self.assertEqual(self.search(filters)["matches"][0]["run_id"], later["run_id"])
        self.assertEqual(self.ledger(), before)

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_RUN_BINARY"), "set ALPHALAB_PRIOR_RUN_BINARY to test a real prior release")
    def test_prior_executable_ledger_remains_byte_identical_until_new_submission(self):
        prior = Path(os.environ["ALPHALAB_PRIOR_RUN_BINARY"])
        self.assertTrue(prior.is_absolute() and prior.is_file(), "prior binary must be an existing absolute path")
        current = helper.ResearchRunsHttpTests.binary
        self.assertNotEqual(hashlib.sha256(prior.read_bytes()).hexdigest(), hashlib.sha256(current.read_bytes()).hexdigest(),
                            "upgrade regression requires distinct executable bytes")
        self.h.binary = prior
        self.start()
        left = self.completed("pit_ic_v1", "prior-left", "Prior release question one")
        right = self.completed("pit_ic_v1", "prior-right", "Prior release question two")
        original = [self.h.get(run["run_id"], owner=OWNER) for run in (left, right)]
        self.h.stop()
        database = self.h.research / "runs.sqlite3"
        before_bytes = hashlib.sha256(database.read_bytes()).hexdigest()
        before_rows = self.ledger()
        self.h.binary = current
        self.start()
        matches = self.search({"query":"Prior release"}, agent=True)["matches"]
        self.assertEqual({item["run_id"] for item in matches}, {left["run_id"], right["run_id"]})
        compared = self.compare(left, right, agent=True)
        self.assertEqual(compared["status"], "comparable", compared["differences"])
        self.assert_not_ranked(compared)
        metrics = {item["name"]:item for item in compared["metrics"]}
        self.assertAlmostEqual(metrics["pearson_ic"]["left"], math.sqrt(12 / 13), delta=1e-12)
        self.assertAlmostEqual(metrics["pearson_ic"]["right"], math.sqrt(12 / 13), delta=1e-12)
        self.assertEqual([self.h.get(run["run_id"], owner=OWNER) for run in (left, right)], original)
        self.assertEqual(self.ledger(), before_rows)
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before_bytes)
        self.h.stop()
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before_bytes,
                         "opening and querying with the upgraded service changed original database bytes")
        self.start()
        new_run = self.completed("pit_ic_v1", "current-release", "New executable, same recipe")
        new_before = self.ledger()
        cross_version = self.compare(left, new_run, agent=True)
        self.assert_not_comparable(cross_version)
        code = next(d for d in cross_version["dimensions"] if d["id"] == "code")
        self.assertEqual(code["relation"], "different")
        self.assertEqual(code["reason"], "code_mismatch")
        self.assertEqual(code["left"], left["definition"]["code"]["sha256"])
        self.assertEqual(code["right"], new_run["definition"]["code"]["sha256"])
        self.assertNotEqual(code["left"], code["right"])
        self.assertIn("code", {d["id"] for d in cross_version["differences"]})
        self.assertEqual(self.ledger(), new_before)

    def test_same_scope_metrics_are_parallel_stored_values_without_ranking(self):
        self.start()
        examples = (
            ("pit_ic_v1", {"member_count":3,"observation_count":3,"sample_size":3,
                           "pearson_ic":math.sqrt(12 / 13),"rank_ic":1.0}),
            ("portfolio_v1", {"ending_cash_minor":2070,"total_fees_minor":30,
                              "gross_pnl_minor":100,"net_pnl_minor":70,
                              "gross_return":0.05,"net_return":0.035,"max_drawdown":0.105}),
        )
        for fixture, expected in examples:
            with self.subTest(fixture=fixture):
                left = self.completed(fixture, fixture + "-left", "First independent recorded question")
                right = self.completed(fixture, fixture + "-right", "A different purpose question for the same fixed recipe")
                original = [self.h.get(run["run_id"], owner=OWNER) for run in (left, right)]
                before = self.ledger()
                result = self.compare(left, right, agent=True)
                self.assertEqual(result["status"], "comparable", result["differences"])
                self.assert_not_ranked(result)
                metrics = {metric["name"]:metric for metric in result["metrics"]}
                self.assertEqual(set(metrics), set(expected))
                for name, value in expected.items():
                    self.assertIs(metrics[name]["comparable"], True)
                    self.assertIsNone(metrics[name]["reason"])
                    self.assertAlmostEqual(metrics[name]["left"], value, delta=1e-12)
                    self.assertAlmostEqual(metrics[name]["right"], value, delta=1e-12)
                    if name in ("pearson_ic", "rank_ic"):
                        self.assertEqual(metrics[name]["unit"], "unitless_correlation")
                    elif name.endswith("_minor"):
                        self.assertEqual(metrics[name]["unit"], "synthetic_minor_units")
                    elif fixture == "portfolio_v1":
                        self.assertEqual(metrics[name]["unit"], "unannualized_fraction")
                    else:
                        self.assertEqual(metrics[name]["unit"], "observations")
                for side, run in (("left", left), ("right", right)):
                    self.assertEqual(result[side]["run_id"], run["run_id"])
                    self.assertEqual(result[side]["attempt"], 1)
                    self.assertEqual(result[side]["attempt_status"], "succeeded")
                    self.assertEqual(result[side]["definition_sha256"], run["definition_sha256"])
                    self.assertEqual(result[side]["manifest_sha256"], run["manifest_sha256"])
                    self.assertEqual(result[side]["result_sha256"], run["manifest"]["result_sha256"])
                self.assertEqual(self.compare(left, right, agent=True), result)
                self.assertEqual(self.ledger(), before)
                self.assertEqual([self.h.get(run["run_id"], owner=OWNER) for run in (left, right)], original)

    def test_cost_budget_and_recipe_scope_differences_are_not_ranked(self):
        self.start()
        pit = self.completed("pit_ic_v1", "scope-pit", "Same synthetic question", budget=1)
        budget = self.completed("pit_ic_v1", "scope-budget", "Same synthetic question", budget=2)
        portfolio = self.completed("portfolio_v1", "scope-portfolio", "Same synthetic question", budget=1)
        before = self.ledger()
        budget_comparison = self.compare(pit, budget)
        self.assert_not_comparable(budget_comparison)
        by_id = {dimension["id"]:dimension for dimension in budget_comparison["dimensions"]}
        self.assertEqual(by_id["budget"]["relation"], "different")
        self.assertNotEqual(by_id["budget"]["left"], by_id["budget"]["right"])
        self.assertIn("budget", {difference["id"] for difference in budget_comparison["differences"]})
        scope_comparison = self.compare(pit, portfolio)
        self.assert_not_comparable(scope_comparison)
        by_id = {dimension["id"]:dimension for dimension in scope_comparison["dimensions"]}
        for name in ("recipe", "time_window"):
            self.assertEqual(by_id[name]["relation"], "different", by_id[name])
            self.assertNotEqual(by_id[name]["left"], by_id[name]["right"])
            self.assertTrue(by_id[name]["reason"])
            self.assertIn(name, {difference["id"] for difference in scope_comparison["differences"]})
        # IC explicitly has no trading-cost model. Distinct model scope must
        # never be turned into a fabricated zero-cost performance baseline.
        self.assertEqual(by_id["costs"]["relation"], "different")
        self.assertEqual(by_id["costs"]["reason"], "cost_basis_mismatch")
        self.assertEqual(by_id["costs"]["left"], "not_applicable_to_ic")
        self.assertEqual(json.loads(by_id["costs"]["right"]),
                         {"buy_fee_bps":10,"initial_cash_minor":2000,"lot_size":10,"lots":1,
                          "minimum_fee_minor":5,"sell_fee_bps":20,"top_k":2})
        self.assertIn("costs", {difference["id"] for difference in scope_comparison["differences"]})
        self.assertEqual(self.ledger(), before)

    def test_foreign_attempts_and_invalid_requests_do_not_mutate_the_ledger(self):
        self.start()
        own = self.completed("pit_ic_v1", "input-own", "input-boundary-own")
        foreign = self.completed("pit_ic_v1", "input-foreign", "input-boundary-foreign", owner=OTHER)
        own_selection, foreign_selection = self.selection(own), self.selection(foreign)
        before = self.ledger()
        for left, right in ((own_selection, foreign_selection), (foreign_selection, own_selection)):
            self.error(404, COMPARE, {"left":left, "right":right}, agent=True, code="not_found")
        self.error(404, COMPARE, {"left":own_selection, "right":{"run_id":"0" * 32,"attempt":1}}, code="not_found")
        self.error(404, COMPARE, {"left":own_selection, "right":{**own_selection,"attempt":2}}, code="not_found")
        self.error(415, COMPARE, None, code="json_required")
        invalid_compare = [[], {}, {"left":own_selection},
                           {"left":own_selection,"right":own_selection,"winner":"left"},
                           {"left":{**own_selection,"owner":OTHER},"right":own_selection}]
        for attempt in (0, 31, 1.5, True, "1", None):
            invalid_compare.append({"left":{**own_selection,"attempt":attempt},"right":own_selection})
        for run_id in ("../state", "A" * 32, "a" * 31, None):
            invalid_compare.append({"left":{**own_selection,"run_id":run_id},"right":own_selection})
        for body in invalid_compare:
            with self.subTest(compare=body):
                self.error(400, COMPARE, body)
        for body in ({}, [], {"query":None}, {"query":"input", "limit":0},
                     {"query":"input", "limit":21}, {"query":"input", "limit":True},
                     {"query":"input", "limit":1.5}, {"query":"input", "owner":OTHER},
                     {"fixture":"not_a_fixed_recipe"}, {"status":"running"},
                     {"query":"input", "match_mode":"semantic"},
                     {"query":"!!!", "match_mode":"related"}):
            with self.subTest(search=body):
                self.error(400, SEARCH, body)
        for path, raw in ((COMPARE, 'null'),
                          (SEARCH, '{"query":"input","query":"foreign"}'),
                          (COMPARE, '{"left":' + json.dumps(own_selection) + ',"left":' + json.dumps(foreign_selection)
                           + ',"right":' + json.dumps(own_selection) + '}'),
                          (COMPARE, '{"left":{"run_id":"' + own["run_id"] + '","attempt":1,"attempt":2},"right":'
                           + json.dumps(own_selection) + '}')):
            self.assertEqual(self.raw(path, raw)[0], 400)
        self.error(405, SEARCH, {"query":"input"}, method="GET")
        self.error(405, COMPARE, {"left":own_selection,"right":own_selection}, method="GET")
        for path, body in ((SEARCH, {"query":"input"}), (COMPARE, {"left":own_selection,"right":own_selection})):
            for owner, token, code in ((None, None, 401), (OWNER, "wrong-capability", 401),
                                       (OWNER, self.h.agent_token, 403)):
                self.assertEqual(self.h.call("POST", path, body, owner=owner, token=token)[0], code)
        self.request(SEARCH, {"query":"input-boundary-own"}, agent=True)
        self.assertEqual(self.ledger(), before)

    def ledger(self):
        """Snapshot original table rows through a read-only connection to our fixture.

        This checks logical ledger immutability, not transient SQLite WAL/SHM bytes.
        No attempt may be queued or running while comparing this snapshot.
        """
        database = self.h.research / "runs.sqlite3"
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            connection.execute("BEGIN")
            rows = {name:connection.execute('SELECT * FROM "' + name + '" ORDER BY rowid').fetchall()
                    for name in ("runs", "run_approvals", "run_attempts", "events", "research_format")}
        raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


if __name__ == "__main__":
    unittest.main(verbosity=2)
