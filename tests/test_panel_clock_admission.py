"""Isolated CLI/official MCP/owner HTTP acceptance for source panel clocks.

ALPHALAB_TEST_BINARY selects a frozen release. No research approval or numerical
worker is permitted. Temporary owner drafts are only read-isolation fixtures.
ALPHALAB_PANEL_CLOCK_REPORT optionally saves sanitized acceptance observations.
"""

from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
OWNER = "panel-clock-owner"
OTHER = "panel-clock-other"
PLAN = "/v1/workspace/research/runs/plan"
ADMISSION = "/v1/workspace/research/source-admission"
FIXTURES = ("pit_ic_v1", "pit_ic_late_v1")
MODE = "synthetic_panel_clock_check"

_spec = importlib.util.spec_from_file_location("_panel_clock_http_fixture", ROOT / "tests/research_runs_http.py")
helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helper)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value, *, canonical=False):
    return json.dumps(value, sort_keys=canonical, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def snapshot(directory):
    return {str(path.relative_to(directory)): None if path.is_dir() else sha(path.read_bytes())
            for path in sorted(directory.rglob("*"))}


def candidate(identifier, fixture):
    return {"candidate_id": identifier, "fixture": fixture,
            "mechanism": "Synthetic score inputs must be visible by the decision.",
            "falsifying_observation": "One original receipt clock is after the decision."}


def original_documents(fixture):
    """Reproduce only the published fixed byte substitution, not the checker."""
    sources = {slot: (ROOT / f"examples/research/pit-ic/{slot}.synthetic.json").read_bytes()
               for slot in ("query", "roster", "scores", "prices")}
    actual = dict(sources)
    if fixture == "pit_ic_late_v1":
        assert sources["scores"].count(b'"received_at_utc_s": 210') == 3
        actual["scores"] = sources["scores"].replace(b'"received_at_utc_s": 210', b'"received_at_utc_s": 301', 1)
        actual["query"] = sources["query"].replace(sha(sources["scores"]).encode(), sha(actual["scores"]).encode(), 1)
    manifests = [{"slot": slot, "source": f"examples/research/pit-ic/{slot}.synthetic.json",
                  "embedded_source_sha256": sha(sources[slot]), "sha256": sha(content),
                  "bytes": len(content), "encoding": "utf-8", "content": content.decode()}
                 for slot, content in actual.items()]
    return actual, sha(encoded(manifests, canonical=True))


class PanelClockAdmissionTests(unittest.IsolatedAsyncioTestCase):
    observations = {}

    @classmethod
    def setUpClass(cls):
        helper.ResearchRunsHttpTests.setUpClass()
        cls.binary = helper.ResearchRunsHttpTests.binary

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("ALPHALAB_PANEL_CLOCK_REPORT")
        if target:
            Path(target).write_text(json.dumps({"scope": "isolated_panel_clock_acceptance",
                "binary": str(cls.binary), "binary_sha256": sha(cls.binary.read_bytes()),
                "cases": cls.observations, "numerical_worker_invocations": 0,
                "real_model_calls": 0, "scientific_validation": False}, ensure_ascii=False, indent=2) + "\n")

    def setUp(self):
        self.h = helper.ResearchRunsHttpTests("runTest")
        self.h.setUp()
        self.addCleanup(self.h.tearDown)
        self.work = self.h.root / "readonly-cwd"
        self.work.mkdir()
        self.state_sentinel = self.work / "state-must-not-open"
        self.state_sentinel.write_bytes(b"Not a state database; this fixed check is read-only.\n")
        self.worker_bin = self.h.root / "forbidden-numerical-worker"
        self.worker_bin.mkdir()
        self.worker_marker = self.worker_bin / "unexpected-worker-invocations"
        worker = self.worker_bin / "python3"
        worker.write_text("#!/bin/sh\nprintf 'unexpected\\n' >> '" + str(self.worker_marker) + "'\nexit 7\n")
        worker.chmod(0o700)
        self.h.path_override = str(self.worker_bin)
        self.addCleanup(self.assert_worker_not_started)

    def assert_worker_not_started(self):
        self.assertFalse(self.worker_marker.exists(), "A read-only check started a numerical worker")

    def start(self):
        self.h.start(agent_owner=OWNER)

    @asynccontextmanager
    async def client(self, *, planning=False, token=None):
        settings = {"PATH": str(self.worker_bin), "ALPHALAB_RESEARCH_READ_TOOLS": "1"}
        if planning:
            settings.update(ALPHALAB_RESEARCH_PLANNING_TOOLS="1",
                            SYNTHETIC_RUN_URL=f"http://{self.h.host}:{self.h.port}",
                            SYNTHETIC_RUN_TOKEN=self.h.agent_token if token is None else token)
        parameters = StdioServerParameters(command=sys.executable,
            args=["-I", "-B", str(SERVER), "--binary", str(self.binary)], env=settings, cwd=self.work)
        before = snapshot(self.work)
        with TemporaryFile() as diagnostics:
            async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=15)) as session:
                    await session.initialize()
                    yield session
        self.assertEqual(snapshot(self.work), before)
        self.assert_worker_not_started()

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        value = response.structuredContent
        self.assertIsInstance(value, dict)
        self.assertEqual([json.loads(block.text) for block in response.content if block.type == "text"], [value])
        for token in (self.h.token, self.h.agent_token):
            if token:
                self.assertNotIn(token, response.model_dump_json())
        return value

    def cli(self, fixture, *extra):
        before = snapshot(self.work)
        result = subprocess.run([str(self.binary), "--state", str(self.state_sentinel),
                                 "research-panel-clocks", "--fixture", fixture, *extra],
                                input=b"", cwd=self.work, env={"PATH": str(self.worker_bin)},
                                capture_output=True, timeout=10, check=False)
        self.assertEqual(snapshot(self.work), before)
        self.assert_worker_not_started()
        return result

    def direct(self, method, endpoint, body=None, *, owner=None, token=None, gateway=False):
        headers = {}
        actual_token = self.h.token if gateway else self.h.agent_token if token is None else token
        if actual_token:
            headers["Authorization"] = "Bearer " + actual_token
        if owner is not None:
            headers["X-Alpha-User-Id"] = owner
        raw = None
        if body is not None:
            raw = encoded(body)
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(self.h.host, self.h.port, timeout=10)
        try:
            connection.request(method, endpoint, body=raw, headers=headers)
            response = connection.getresponse()
            data = response.read()
            for secret in (self.h.token, self.h.agent_token):
                self.assertNotIn(secret.encode(), data)
            return response.status, json.loads(data)
        finally:
            connection.close()

    def state_snapshot(self):
        return {"workspace": snapshot(self.h.workspace), "research": snapshot(self.h.research)}

    def assert_clock_receipt(self, receipt, fixture):
        documents, inputs_hash = original_documents(fixture)
        query, roster, scores = [json.loads(documents[slot]) for slot in ("query", "roster", "scores")]
        claims_raw = (ROOT / "examples/research/source-admission/pit-score-clock-claims.synthetic.json").read_bytes()
        claims = json.loads(claims_raw)
        self.assertEqual(claims["purpose"], "retrospective_synthetic_metadata_only")
        self.assertEqual(claims["score_source_sha256"], sha((ROOT / "examples/research/pit-ic/scores.synthetic.json").read_bytes()))
        self.assertEqual(query["decision_utc_s"], 300)
        self.assertEqual(claims["decision_utc_s"], 300)
        self.assertEqual(query["score_snapshot_sha256"], sha(documents["scores"]))
        self.assertEqual(query["score_source_id"], scores["source_id"])
        self.assertEqual(query["universe_id"], roster["universe_id"])
        late = fixture == "pit_ic_late_v1"
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["scope"], "synthetic_pit_score_clock_claims")
        self.assertEqual(receipt["policy_version"], "pit-score-clock-claims-v1")
        self.assertEqual(receipt["fixture"], fixture)
        self.assertEqual(receipt["decision_utc_s"], 300)
        self.assertEqual(receipt["status"], "blocked" if late else "ready")
        self.assertEqual(receipt["claims_sha256"], sha(claims_raw))
        self.assertEqual(receipt["roster_status"], "eligible")
        expected_inputs = {"fixture_inputs_sha256": inputs_hash}
        for slot in ("query", "roster", "scores"):
            path = f"examples/research/pit-ic/{slot}.synthetic.json"
            expected_inputs[slot] = {"source": path, "sha256": sha(documents[slot]),
                                     "embedded_source_sha256": sha((ROOT / path).read_bytes())}
        self.assertEqual(receipt["inputs"], expected_inputs)
        self.assertEqual(receipt["counts"], {"required_members": 3, "claim_rows": 3,
                                             "ready_rows": 2 if late else 3, "blocked_rows": int(late)})
        self.assertIs(receipt["synthetic_only"], True)
        for field in ("real_data_admitted", "research_validated", "deployment_permitted"):
            self.assertIs(receipt[field], False)
        members = sorted(roster["members"])
        self.assertEqual(members, ["SYNTHETIC_A", "SYNTHETIC_B", "SYNTHETIC_C_DELISTED_AFTER_300"])
        self.assertEqual([row["instrument"] for row in receipt["rows"]], members)
        original_scores = json.loads((ROOT / "examples/research/pit-ic/scores.synthetic.json").read_bytes())
        changed = [(index, key) for index, original in enumerate(original_scores["records"])
                   for key, value in original.items() if scores["records"][index][key] != value]
        self.assertEqual(changed, [(0, "received_at_utc_s")] if late else [])
        for row, member in zip(receipt["rows"], members, strict=True):
            evidence = next(record for record in scores["records"] if record["key"]["instrument"] == member)
            claim = next(record for record in claims["claims"] if record["instrument"] == member)
            available = max(evidence["published_at_utc_s"], evidence["received_at_utc_s"])
            blocked = evidence["received_at_utc_s"] > query["decision_utc_s"]
            self.assertEqual(blocked, late and member == "SYNTHETIC_A")
            self.assertEqual(claim["available_utc_s"], 210)
            self.assertEqual(evidence["published_at_utc_s"], 200)
            self.assertEqual(evidence["received_at_utc_s"], 301 if blocked else 210)
            self.assertEqual(claim["revision"], evidence["revision"])
            self.assertEqual(claim["value"], evidence["value"])
            self.assertEqual(row, {
                **evidence["key"], "claimed_revision": claim["revision"],
                "selected_revision": None if blocked else evidence["revision"],
                "claimed_available_utc_s": claim["available_utc_s"],
                "source_published_utc_s": evidence["published_at_utc_s"],
                "source_received_utc_s": evidence["received_at_utc_s"],
                "source_available_utc_s": available,
                "pit_selection": "no_visible_revision" if blocked else "selected",
                "status": "blocked" if blocked else "ready",
                "reason": "source_received_after_decision" if blocked else None,
                "clock_relation": "early" if blocked else "exact",
            })

    def assert_planning(self, receipt, request, clocks):
        include = request.get("include_source_clocks", False)
        self.assertEqual(receipt["scope"], "synthetic_research_planning")
        self.assertEqual(receipt["policy_version"], "bounded-fixed-research-plan-v2" if include else "bounded-fixed-research-plan-v1")
        self.assertEqual(receipt["request_sha256"], sha(encoded(request)))
        self.assertEqual(receipt["status"], "planned")
        self.assertEqual(receipt["model_calls"], 0)
        self.assertEqual(receipt["paid_api_cost_usd"], 0)
        for field in ("research_validated", "deployment_permitted", "execution_authorized", "data_or_factor_adopted"):
            self.assertIs(receipt[field], False)
        budget = receipt["detail"]["budget"]
        self.assertEqual(budget["reserved_units"], 0)
        self.assertEqual(budget["spent_units"], 0)
        for row in receipt["detail"]["candidates"]:
            fixture = row["candidate"]["fixture"]
            eligible = include and fixture in FIXTURES and row["action"] != "duplicate_candidate"
            self.assertEqual("source_clocks" in row, eligible)
            if eligible:
                self.assertEqual(row["source_clocks"], clocks[fixture])
                self.assertEqual(row["source_clocks"]["inputs"]["fixture_inputs_sha256"], row["fixed_recipe_identity"]["inputs"])

    async def test_cli_and_official_sdk_bind_original_and_derived_source_bytes(self):
        original = {str(path): path.read_bytes() for path in (ROOT / "examples/research/pit-ic").glob("*.synthetic.json")}
        results = {}
        async with self.client() as session:
            tools = {tool.name for tool in (await session.list_tools()).tools}
            self.assertEqual(tools, {"research_pit_ic", "research_portfolio_replay", "check_data_admission", "list_datasets"})
            for fixture in FIXTURES:
                process = self.cli(fixture)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(process.stderr, b"")
                value = json.loads(process.stdout)
                self.assert_clock_receipt(value, fixture)
                actual = self.unwrap(await session.call_tool("check_data_admission", {"input": {"mode": MODE, "fixture": fixture}}))
                self.assertEqual(actual, value)
                self.assertEqual(self.cli(fixture).stdout, process.stdout)
                self.assertEqual(self.unwrap(await session.call_tool("check_data_admission", {"input": {"mode": MODE, "fixture": fixture}})), value)
                results[fixture] = value
            # The old no-argument contract remains its original synthetic preflight.
            self.assertEqual(self.unwrap(await session.call_tool("check_data_admission", {}))["scope"], "synthetic_contract_check")
        self.assertEqual({name: Path(name).read_bytes() for name in original}, original)
        self.observations["cli_sdk"] = {"receipts": results, "working_tree_unchanged": True,
                                         "fixed_source_bytes_unchanged": True, "worker_started": False}

    async def test_gateway_and_owner_planning_use_same_receipts_without_ledger_writes(self):
        self.start()
        clocks = {fixture: json.loads(self.cli(fixture).stdout) for fixture in FIXTURES}
        for fixture, value in clocks.items():
            self.assert_clock_receipt(value, fixture)
        requested = {"budget_units": 1, "candidates": [candidate("timely", "pit_ic_v1"), candidate("late", "pit_ic_late_v1")],
                     "include_source_clocks": True}
        old_request = {key: value for key, value in requested.items() if key != "include_source_clocks"}
        before = self.state_snapshot()
        for fixture, value in clocks.items():
            body = {"mode": MODE, "fixture": fixture}
            self.assertEqual(self.direct("POST", ADMISSION, body, gateway=True, owner=OWNER), (200, value))
            self.assertEqual(self.direct("POST", ADMISSION, body, gateway=True, owner=OTHER), (200, value))
            self.assertEqual(self.direct("POST", ADMISSION, body, token="")[0], 401)
            self.assertEqual(self.direct("POST", ADMISSION, body, token="bad-capability", owner=OWNER)[0], 401)
            self.assertEqual(self.direct("GET", ADMISSION, gateway=True, owner=OWNER)[0], 405)
            self.assertEqual(self.direct("POST", ADMISSION, body)[0], 403)
        async with self.client(planning=True) as session:
            tools = {tool.name for tool in (await session.list_tools()).tools}
            self.assertIn("plan_research", tools)
            old = self.unwrap(await session.call_tool("plan_research", old_request))
            self.assert_planning(old, old_request, clocks)
            self.assertEqual(self.direct("POST", PLAN, old_request), (200, old))
            actual = self.unwrap(await session.call_tool("plan_research", requested))
            self.assert_planning(actual, requested, clocks)
            self.assertEqual(self.direct("POST", PLAN, requested), (200, actual))
            self.assertEqual(self.unwrap(await session.call_tool("plan_research", requested)), actual)
            self.assertEqual(actual["detail"]["eligible_candidate_ids"], ["timely"])
            self.assertEqual(actual["detail"]["candidates"][1]["action"], "known_late_evidence_block")
            self.assertEqual(actual["detail"]["candidates"][1]["known_block"], "score_received_after_decision")
            self.assertEqual(self.state_snapshot(), before)
        # Only explicitly unapproved drafts are added to make owner scope observable.
        submission = {"idempotency_key": "panel-clock-draft", "question": "Unapproved synthetic timing evidence fixture.",
                      "fixture": "pit_ic_v1", "budget_units": 1}
        own = self.h.submit(submission, owner=OWNER)
        foreign = self.h.submit(submission, owner=OTHER)
        self.assertEqual(own["status"], "awaiting_approval")
        self.assertEqual(foreign["status"], "awaiting_approval")
        self.assertEqual(own["attempts"], [])
        before_drafts_read = self.state_snapshot()
        self.assertEqual(self.h.submit(submission, owner=OWNER), own)
        self.assertEqual(self.state_snapshot(), before_drafts_read)
        duplicate = {"budget_units": 1, "candidates": [candidate("timely", "pit_ic_v1"),
                       candidate("same-timely", "pit_ic_v1"), candidate("late", "pit_ic_late_v1")],
                     "include_source_clocks": True}
        async with self.client(planning=True) as session:
            planned = self.unwrap(await session.call_tool("plan_research", duplicate))
            self.assert_planning(planned, duplicate, clocks)
            self.assertEqual(self.direct("POST", PLAN, duplicate), (200, planned))
            self.assertEqual(self.unwrap(await session.call_tool("plan_research", duplicate)), planned)
            first, same, late = planned["detail"]["candidates"]
            self.assertEqual(first["action"], "review_existing_submission")
            self.assertEqual([row["run_id"] for row in first["existing_runs"]], [own["run_id"]])
            self.assertEqual(same["action"], "duplicate_candidate")
            self.assertEqual(same["same_recipe_as"], "timely")
            self.assertNotIn("source_clocks", same)
            self.assertNotIn(foreign["run_id"], json.dumps(planned))
            other_code, other_plan = self.direct("POST", PLAN, duplicate, gateway=True, owner=OTHER)
            self.assertEqual(other_code, 200)
            self.assertNotIn(own["run_id"], json.dumps(other_plan))
            self.assertEqual(other_plan["detail"]["candidates"][0]["existing_runs"][0]["run_id"], foreign["run_id"])
            legacy = self.unwrap(await session.call_tool("plan_research", old_request))
            self.assert_planning(legacy, old_request, clocks)
            non_pit = {"budget_units": 1, "candidates": [candidate("portfolio", "portfolio_v1")], "include_source_clocks": True}
            unrelated = self.unwrap(await session.call_tool("plan_research", non_pit))
            self.assert_planning(unrelated, non_pit, clocks)
        self.assertEqual(self.state_snapshot(), before_drafts_read)
        self.assertEqual(self.h.get(own["run_id"], owner=OWNER), own)
        self.assertEqual(self.h.get(foreign["run_id"], owner=OTHER), foreign)
        self.observations["http_planning"] = {"initial_plan": actual, "duplicate_owner_plan": planned,
            "other_owner_plan": other_plan, "legacy_plan": legacy, "non_pit_plan": unrelated,
            "state_before": before_drafts_read, "state_after": self.state_snapshot(),
            "gateway_authentication_and_method_checks": True, "approved_attempts": 0}

    async def test_invalid_fixture_clock_path_identity_and_flag_arguments_are_rejected(self):
        self.start()
        before = self.state_snapshot()
        request = {"mode": MODE, "fixture": "pit_ic_v1"}
        invalid = [dict(request, fixture=value) for value in
                   ("portfolio_v1", "weighted_difference_v1", "component_baseline_v1", "../pit_ic_v1", 1, True, None)]
        invalid += [{"mode": MODE}, dict(request, path="/etc/passwd"), dict(request, url="https://example.invalid"),
                    dict(request, owner=OTHER), dict(request, token="untrusted-test-capability"),
                    dict(request, decision_utc_s=301), dict(request, query_json="{}"),
                    dict(request, scores_json="{}"), dict(request, policy="allow")]
        async with self.client(planning=True) as session:
            for value in invalid:
                with self.subTest(value=value):
                    error = await session.call_tool("check_data_admission", {"input": value})
                    self.assertTrue(error.isError)
                    self.assertIsNone(error.structuredContent)
                    self.assertEqual(self.direct("POST", ADMISSION, value, gateway=True, owner=OWNER)[0], 400)
            proposed = {"budget_units": 1, "candidates": [candidate("timely", "pit_ic_v1")]}
            for value in (None, 0, 1, "true", [], {}):
                body = dict(proposed, include_source_clocks=value)
                self.assertTrue((await session.call_tool("plan_research", body)).isError)
                self.assertEqual(self.direct("POST", PLAN, body)[0], 400)
            for field, value in (("owner", OTHER), ("token", "untrusted-test-capability"), ("path", "/etc/passwd")):
                body = {**proposed, "include_source_clocks": True, field: value}
                self.assertTrue((await session.call_tool("plan_research", body)).isError)
                self.assertEqual(self.direct("POST", PLAN, body)[0], 400)
            self.assert_clock_receipt(self.unwrap(await session.call_tool("check_data_admission", {"input": request})), "pit_ic_v1")
        for fixture, extra in (("portfolio_v1", ()), ("pit_ic_v1", ("--path", "/etc/passwd")),
                               ("pit_ic_v1", ("--decision-utc-s", "301")), ("../pit_ic_v1", ())):
            result = self.cli(fixture, *extra)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
        async with self.client(planning=True, token="0" * 64 if self.h.agent_token != "0" * 64 else "1" * 64) as session:
            error = await session.call_tool("plan_research", {"budget_units": 1,
                "candidates": [candidate("timely", "pit_ic_v1")], "include_source_clocks": True})
            self.assertTrue(error.isError)
        self.assertEqual(self.state_snapshot(), before)
        self.observations["rejections"] = {"invalid_clock_inputs": len(invalid), "invalid_flag_types": 6,
            "forged_identity_fields": 3, "invalid_cli_requests": 4,
            "incorrect_grant_rejected": True, "state_before": before, "state_after": self.state_snapshot()}


if __name__ == "__main__":
    unittest.main(verbosity=2)
