#!/usr/bin/env python3
"""Real loopback acceptance for source-scoped factor history over fresh ledgers.

Run: python3 -I -B tests/research_factor_history_http.py
Set ALPHALAB_PRIOR_RUN_BINARY to an absolute older release to test actual
cross-version reads. The default fixture never enables native model execution.
No Site, production ledger, external network, publication or adoption is used.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("_factor_history_fixture", ROOT / "tests/research_history_http.py")
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)
OWNER, OTHER = history.OWNER, history.OTHER
ENDPOINT = history.helper.BASE + "/factor-history"


def canonical_sha(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ResearchFactorHistoryHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()

    def setUp(self):
        # Compose the accepted fixture without inheriting/re-running its tests.
        self.fixture = history.ResearchHistoryHttpTests("test_literal_related_duplicate_questions_and_owner_isolation")
        self.fixture.setUp()
        self.h = self.fixture.h

    def tearDown(self):
        self.fixture.tearDown()

    def start(self, *, without_python=False):
        self.fixture.start(without_python=without_python)

    def completed(self, fixture, key, question, **kwargs):
        return self.fixture.completed(fixture, key, question, **kwargs)

    def error(self, status, body, *, code=None, **kwargs):
        return self.fixture.error(status, ENDPOINT, body, code=code, **kwargs)

    def ledger(self):
        return self.fixture.ledger()

    def query(self, anchor, *, match_on=None, status=None, limit=None, cursor=None, owner=OWNER, agent=True):
        body = {"anchor":anchor}
        for key, value in (("match_on",match_on),("status",status),("limit",limit),("cursor",cursor)):
            if value is not None:
                body[key] = value
        result = self.fixture.request(ENDPOINT, body, owner=owner, agent=agent)
        self.assertEqual(result["scope"], "synthetic_factor_history")
        self.assertEqual(result["anchor"], anchor)
        self.assertEqual(result["filters"], {"match_on":match_on or "factor_and_data","status":status,"limit":limit or 10})
        self.assertEqual(result["matching"], {"level":"source_qualified_score_input",
                                             "formula_status":"upstream_generation_unknown","automatic_reuse":False})
        self.assertIs(result["synthetic_only"], True)
        self.assertEqual(result["scan_limit"], 512)
        self.assertLessEqual(result["scanned_candidates"], 512)
        self.assertLessEqual(len(result["matches"]), limit or 10)
        self.assert_identity(result["identity"])
        for item in result["matches"]:
            self.assert_identity(item["factor_identity"])
            self.assertEqual(item["factor_identity"]["factor_sha256"], result["identity"]["factor_sha256"])
            same_data = item["factor_identity"]["data_version"]["sha256"] == result["identity"]["data_version"]["sha256"]
            self.assertIs(item["same_data_version"], same_data)
            self.assertEqual(item["reason"], ["same_source_qualified_factor",
                                             "same_data_version" if same_data else "different_data_version"]
                             + (["attempt_status"] if status else []))
            self.assertNotIn("matched_terms", item)
            self.assertNotIn("term_overlap", item)
            self.assertIn(item["status"], history.helper.TERMINAL)
        return result

    def assert_identity(self, identity):
        self.assertEqual(identity["factor_sha256"],
                         canonical_sha({"version":"source-qualified-input-field-v1","ast":identity["factor_ast"]}))
        documents = identity["data_version"]["documents"]
        self.assertEqual([document["slot"] for document in documents], sorted(document["slot"] for document in documents))
        self.assertNotIn("query", [document["slot"] for document in documents])
        self.assertEqual(identity["data_version"]["sha256"],
                         canonical_sha({"version":"verified-non-query-documents-v1","documents":documents}))

    @staticmethod
    def references(response):
        return {(item["run_id"],item["attempt"]) for item in response["matches"]}

    def test_fixture_and_unapproved_owned_run_anchors_need_no_execution(self):
        self.start(without_python=True)
        before = self.ledger()
        empty = self.query({"fixture":"pit_ic_v1"})
        self.assertEqual(empty["matches"], [])
        self.assertIsNone(empty["anchor_definition_sha256"])
        self.assertIsNone(empty["next_cursor"])
        self.assertEqual(self.ledger(), before)
        pending = self.h.submit({"fixture":"pit_ic_v1","idempotency_key":"unapproved",
                                 "question":"This draft has no executed attempt","budget_units":3}, owner=OWNER)
        before = self.ledger()
        anchored = self.query({"run_id":pending["run_id"]})
        self.assertEqual(anchored["identity"], empty["identity"])
        self.assertEqual(anchored["anchor_definition_sha256"], pending["definition_sha256"])
        self.assertEqual(anchored["matches"], [])
        self.assertEqual(self.h.get(pending["run_id"], owner=OWNER), pending)
        self.assertEqual(self.ledger(), before)

    def test_question_budget_and_late_data_are_separate_from_factor_source(self):
        self.start()
        left = self.completed("pit_ic_v1", "question-one", "Blue planets and silent geometry", budget=1)
        right = self.completed("pit_ic_v1", "question-two", "完全不同的目的与问题", budget=4)
        late = self.completed("pit_ic_late_v1", "late", "Unrelated third purpose", expected="blocked")
        portfolio = self.completed("portfolio_v1", "other-source", "Blue planets and silent geometry")
        foreign = self.completed("pit_ic_v1", "foreign", "FOREIGN_PRIVATE_FACTOR", owner=OTHER)
        pending = self.h.submit({"fixture":"pit_ic_v1","idempotency_key":"unapproved-anchor",
                                 "question":"Do not execute this anchor","budget_units":2}, owner=OWNER)
        original = [self.h.get(run["run_id"], owner=OWNER) for run in (left,right,late,portfolio,pending)]
        self.h.stop()
        self.start(without_python=True)
        before = self.ledger()
        strict = self.query({"fixture":"pit_ic_v1"})
        self.assertEqual(self.references(strict), {(left["run_id"],1),(right["run_id"],1)})
        self.assertTrue(all(item["same_data_version"] for item in strict["matches"]))
        broad = self.query({"fixture":"pit_ic_v1"}, match_on="factor")
        self.assertEqual(self.references(broad), {(left["run_id"],1),(right["run_id"],1),(late["run_id"],1)})
        by_run = {item["run_id"]:item for item in broad["matches"]}
        self.assertEqual(by_run[left["run_id"]]["factor_identity"], by_run[right["run_id"]]["factor_identity"])
        self.assertNotEqual(left["definition_sha256"], right["definition_sha256"])
        self.assertIs(by_run[late["run_id"]]["same_data_version"], False)
        self.assertNotEqual(by_run[late["run_id"]]["factor_identity"]["data_version"]["sha256"], broad["identity"]["data_version"]["sha256"])
        self.assertEqual(self.references(self.query({"fixture":"pit_ic_late_v1"})), {(late["run_id"],1)})
        portfolio_history = self.query({"fixture":"portfolio_v1"}, match_on="factor")
        self.assertEqual(self.references(portfolio_history), {(portfolio["run_id"],1)})
        self.assertNotEqual(portfolio_history["identity"]["factor_sha256"], broad["identity"]["factor_sha256"])
        # The accepted fixtures share score_field but use distinct score sources.
        pit_query = json.loads((ROOT / "examples/research/pit-ic/query.synthetic.json").read_text())
        portfolio_query = json.loads((ROOT / "examples/research/portfolio/query.synthetic.json").read_text())
        self.assertEqual(pit_query["score_field"], portfolio_query["score_field"])
        self.assertNotEqual(pit_query["score_source_id"], portfolio_query["score_source_id"])
        owned_anchor = self.query({"run_id":pending["run_id"]}, match_on="factor")
        self.assertEqual(owned_anchor["matches"], broad["matches"])
        self.assertNotIn(foreign["run_id"], json.dumps(broad))
        self.assertNotIn("FOREIGN_PRIVATE_FACTOR", json.dumps(broad))
        self.assertEqual(self.references(self.query({"fixture":"pit_ic_v1"},owner=OTHER,agent=False)), {(foreign["run_id"],1)})
        self.assertEqual(self.ledger(), before)
        self.assertEqual([self.h.get(run["run_id"],owner=OWNER) for run in (left,right,late,portfolio,pending)], original)

    def test_failed_attempt_remains_found_after_retry_changes_current_status(self):
        self.start(without_python=True)
        failed = self.completed("pit_ic_v1", "failed-retry", "Failure belongs to the factor, not a keyword", budget=2, expected="failed")
        prior = self.query({"fixture":"pit_ic_v1"},status="failed")
        self.assertEqual(self.references(prior), {(failed["run_id"],1)})
        old = prior["matches"][0]
        self.assertEqual(old["outcome_hint"]["error_code"], "worker_failed")
        self.h.stop()
        self.start()
        code, response = self.h.call("POST", history.helper.BASE + "/" + failed["run_id"] + "/approve",
                                     {"definition_sha256":failed["definition_sha256"],"expected_attempt":1},owner=OWNER)
        self.assertEqual(code,200,response)
        succeeded = self.h.terminal(failed["run_id"],"succeeded",owner=OWNER,spent=2,attempts=2)
        self.h.stop()
        self.start(without_python=True)
        before = self.ledger()
        self.assertEqual(self.query({"fixture":"pit_ic_v1"},status="failed")["matches"], [old])
        both = self.query({"run_id":succeeded["run_id"]})
        self.assertEqual(self.references(both), {(failed["run_id"],1),(failed["run_id"],2)})
        self.assertEqual({item["status"] for item in both["matches"]}, {"failed","succeeded"})
        self.assertEqual(self.h.get(failed["run_id"],owner=OWNER), succeeded)
        self.assertEqual(self.ledger(),before)

    def test_pagination_preserves_matches_and_pins_the_first_snapshot(self):
        self.start(without_python=True)
        originals = [self.completed("pit_ic_late_v1","page-"+str(index),str(index)+" unrelated question",expected="blocked") for index in range(3)]
        self.completed("pit_ic_late_v1","other-page","another owner",owner=OTHER,expected="blocked")
        anchor = {"fixture":"pit_ic_v1"}
        first = self.query(anchor,match_on="factor",limit=1)
        self.assertTrue(first["truncated"])
        self.assertIsInstance(first["next_cursor"],str)
        later = self.completed("pit_ic_late_v1","later","New attempt after page one",expected="blocked")
        before = self.ledger()
        ids = [item["run_id"] for item in first["matches"]]
        cursor = first["next_cursor"]
        for _ in range(4):
            if cursor is None:
                break
            page = self.query(anchor,match_on="factor",limit=1,cursor=cursor)
            ids.extend(item["run_id"] for item in page["matches"])
            cursor = page["next_cursor"]
        self.assertIsNone(cursor)
        self.assertEqual(ids,[run["run_id"] for run in reversed(originals)])
        self.assertNotIn(later["run_id"],ids)
        request = {"anchor":anchor,"match_on":"factor","limit":1,"cursor":first["next_cursor"]}
        for override in ({"match_on":"factor_and_data"},{"limit":2},{"status":"blocked"},
                         {"anchor":{"run_id":originals[0]["run_id"]}},{"cursor":first["next_cursor"]+"x"}):
            self.error(400,{**request,**override},code="invalid_input",agent=True)
        self.error(400,request,code="invalid_input",owner=OTHER)
        fresh = self.query(anchor,match_on="factor",limit=1)
        self.assertEqual(fresh["matches"][0]["run_id"],later["run_id"])
        self.assertEqual(self.ledger(),before)

    def test_foreign_anchors_and_strict_inputs_are_rejected_without_writes(self):
        self.start(without_python=True)
        own = self.h.submit({"fixture":"pit_ic_v1","idempotency_key":"own-anchor","question":"Own draft","budget_units":1},owner=OWNER)
        foreign = self.h.submit({"fixture":"pit_ic_v1","idempotency_key":"foreign-anchor","question":"Private draft","budget_units":1},owner=OTHER)
        before = self.ledger()
        self.error(404,{"anchor":{"run_id":foreign["run_id"]}},code="not_found",agent=True)
        self.error(404,{"anchor":{"run_id":"0"*32}},code="not_found",agent=True)
        invalid = [{},[],{"anchor":None},{"anchor":{}},{"anchor":[]},
                   {"anchor":{"fixture":"unknown"}},{"anchor":{"run_id":"../ledger"}},
                   {"anchor":{"run_id":own["run_id"],"fixture":"pit_ic_v1"}},
                   {"anchor":{"fixture":"pit_ic_v1","owner":OTHER}},
                   {"anchor":{"fixture":"pit_ic_v1"},"factor_sha256":"a"*64},
                   {"anchor":{"fixture":"pit_ic_v1"},"query":"draft"}]
        for field, values in (("limit",(0,21,True,1.5,None)),("status",("running",None)),
                              ("match_on",("semantic",None)),("cursor",("x",None))):
            invalid.extend({"anchor":{"fixture":"pit_ic_v1"},field:value} for value in values)
        for body in invalid:
            with self.subTest(body=body):
                self.error(400,body,agent=True)
        for raw in ('null','{"anchor":{"fixture":"pit_ic_v1","fixture":"portfolio_v1"}}',
                    '{"anchor":{"fixture":"pit_ic_v1"},"anchor":{"run_id":"'+own["run_id"]+'"}}'):
            self.assertEqual(self.fixture.raw(ENDPOINT,raw)[0],400)
        request = {"anchor":{"fixture":"pit_ic_v1"}}
        self.error(405,request,method="GET",agent=True)
        for owner, token, expected in ((None,None,401),(OWNER,"invalid-capability",401),(OWNER,self.h.agent_token,403)):
            self.assertEqual(self.h.call("POST",ENDPOINT,request,owner=owner,token=token)[0],expected)
        self.query({"run_id":own["run_id"]})
        self.assertEqual(self.ledger(),before)

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_RUN_BINARY"),"set ALPHALAB_PRIOR_RUN_BINARY to exercise actual old persisted definitions")
    def test_prior_release_factor_history_is_readable_without_recomputation_or_db_changes(self):
        prior = Path(os.environ["ALPHALAB_PRIOR_RUN_BINARY"])
        self.assertTrue(prior.is_absolute() and prior.is_file())
        current = history.helper.ResearchRunsHttpTests.binary
        self.assertNotEqual(hashlib.sha256(prior.read_bytes()).hexdigest(),hashlib.sha256(current.read_bytes()).hexdigest())
        self.h.binary = prior
        self.start()
        left = self.completed("pit_ic_v1","prior-one","Old release independent words",budget=1)
        right = self.completed("pit_ic_v1","prior-two","另一种旧版研究目的",budget=3)
        late = self.completed("pit_ic_late_v1","prior-late","Late old data",expected="blocked")
        original = [self.h.get(run["run_id"],owner=OWNER) for run in (left,right,late)]
        self.h.stop()
        database = self.h.research / "runs.sqlite3"
        before_bytes = hashlib.sha256(database.read_bytes()).hexdigest()
        before_rows = self.ledger()
        self.h.binary = current
        self.start(without_python=True)
        strict = self.query({"fixture":"pit_ic_v1"})
        self.assertEqual(self.references(strict),{(left["run_id"],1),(right["run_id"],1)})
        broad = self.query({"run_id":left["run_id"]},match_on="factor")
        self.assertEqual(self.references(broad),{(left["run_id"],1),(right["run_id"],1),(late["run_id"],1)})
        self.assertEqual([self.h.get(run["run_id"],owner=OWNER) for run in (left,right,late)],original)
        self.assertEqual(self.ledger(),before_rows)
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(),before_bytes)
        self.h.stop()
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(),before_bytes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
