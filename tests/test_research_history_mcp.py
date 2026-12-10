"""Official MCP stdio checks for read-only synthetic run history."""

from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from datetime import timedelta
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
ENDPOINT = "/v1/workspace/research/runs"
OWNER = "history-test-owner"
OTHER = "history-test-other"
TOKEN = "c" * 64
BASE = {"research_pit_ic", "research_portfolio_replay"}
RUNS = {"submit_research", "get_run_status"}
HISTORY = {"search_research", "compare_factors", "search_factor_history"}


@asynccontextmanager
async def client(origin=None, token=None, history=False):
    environment = {"PATH": os.defpath}
    if origin is not None:
        environment["SYNTHETIC_RUN_URL"] = origin
    if token is not None:
        environment["SYNTHETIC_RUN_TOKEN"] = token
    if history:
        environment["ALPHALAB_RESEARCH_HISTORY_TOOLS"] = "1"
    parameters = StdioServerParameters(
        command=sys.executable, args=["-I", "-B", str(SERVER), "--binary", str(BINARY)],
        env=environment, cwd=ROOT,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as session:
            await session.initialize()
            yield session


@contextmanager
def temporary_history():
    with TemporaryDirectory(prefix="alphalab-history-sdk-") as directory:
        root = Path(directory)
        workspace, research = root / "workspace", root / "research"
        arguments = [str(BINARY), "workspace", "--directory", str(workspace), "--cwd", str(ROOT), "--port", "0",
                     "--research-state", str(research), "--research-agent-owner", OWNER]
        with subprocess.Popen(
            arguments, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env={"PATH": str(Path(sys.executable).parent) + ":" + os.defpath},
        ) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    if not selector.select(timeout=8):
                        raise RuntimeError("Disposable Rust service did not report readiness")
                startup = json.loads(process.stdout.readline())
                port = int(startup["listening"].rsplit(":", 1)[-1])
                assert startup["execution_enabled"] is False
                token = (workspace / "workspace.key").read_text().strip()
                grant = json.loads((research / "research-agent-grant.json").read_text())
                assert grant["owner"] == OWNER and grant["token"] != token
                yield port, token, grant["token"], research
            finally:
                process.terminate()
                process.wait(timeout=8)


def http_call(port, token, method, path, body=None, owner=None):
    headers = {"Authorization": "Bearer " + token}
    if owner:
        headers["X-Alpha-User-Id"] = owner
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def seed_run(port, token, owner, key, question, fixture="pit_ic_v1", approve=False):
    status, run = http_call(port, token, "POST", ENDPOINT, {
        "idempotency_key": key, "question": question, "fixture": fixture, "budget_units": 1,
    }, owner)
    assert status == 201, status
    if not approve:
        return run
    path = ENDPOINT + "/" + run["run_id"]
    status, _ = http_call(port, token, "POST", path + "/approve", {"definition_sha256": run["definition_sha256"]}, owner)
    assert status == 200, status
    deadline = monotonic() + 10
    while monotonic() < deadline:
        status, run = http_call(port, token, "GET", path, owner=owner)
        assert status == 200, status
        if run["status"] in {"succeeded", "blocked", "failed", "interrupted"}:
            return run
        sleep(0.025)
    raise RuntimeError("Synthetic attempt did not reach a terminal state")


@contextmanager
def mock_history(response):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, data, self.headers.get("Authorization") == f"Bearer {TOKEN}",
                          self.headers.get("Origin"), self.headers.get("X-Alpha-User-Id")))
            status, value = response(self.path, data)
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join()


class HistoryMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_and_owner_grant_are_both_required(self):
        with mock_history(lambda *_: (404, {})) as (origin, calls):
            for url, token, enabled, expected in (
                (None, None, True, BASE), (origin, None, True, BASE),
                (origin, TOKEN, False, BASE | RUNS), (origin, TOKEN, True, BASE | RUNS | HISTORY),
            ):
                async with client(url, token, enabled) as session:
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(set(tools), expected)
                    if enabled and token:
                        for name in HISTORY:
                            self.assertTrue(tools[name].annotations.readOnlyHint)
                            self.assertFalse(tools[name].inputSchema["additionalProperties"])
            self.assertEqual(calls, [])

    async def test_arguments_cannot_add_scope_or_forward_unbound_results(self):
        ref = {"run_id": "a" * 32, "attempt": 1}
        with mock_history(lambda *_: (200, {"research_validated": True, "leak": TOKEN})) as (origin, calls):
            async with client(origin, TOKEN, True) as session:
                for name, args in (
                    ("search_research", {"owner": OTHER}),
                    ("search_research", {}),
                    ("search_research", {"limit": True}),
                    ("search_research", {"fixture": "pit_ic_v1", "limit": 21}),
                    ("search_research", {"status": "running"}),
                    ("search_research", {"query": None, "fixture": "pit_ic_v1"}),
                    ("search_research", {"fixture": "pit_ic_v1", "match_mode": "related"}),
                    ("search_research", {"fixture": "pit_ic_v1", "cursor": "/tmp/previous"}),
                    ("compare_factors", {"left": {**ref, "owner": OTHER}, "right": ref}),
                    ("compare_factors", {"left": {**ref, "run_id": "https://outside.invalid"}, "right": ref}),
                    ("compare_factors", {"left": {**ref, "attempt": 31}, "right": ref}),
                    ("search_factor_history", {}),
                    ("search_factor_history", {"anchor": {"run_id": ref["run_id"], "fixture": "pit_ic_v1"}}),
                    ("search_factor_history", {"anchor": {"run_id": ref["run_id"], "owner": OTHER}}),
                    ("search_factor_history", {"anchor": {"fixture": "pit_ic_v1", "snapshot": "/tmp/data"}}),
                    ("search_factor_history", {"anchor": {"fixture": "arbitrary"}}),
                    ("search_factor_history", {"anchor": {"fixture": "pit_ic_v1"}, "match_on": "semantic"}),
                    ("search_factor_history", {"anchor": {"fixture": "pit_ic_v1"}, "limit": True}),
                ):
                    self.assertTrue((await session.call_tool(name, args)).isError)
                self.assertEqual(calls, [])
                for name, args in (
                    ("search_research", {"query": "sample", "limit": 1}),
                    ("compare_factors", {"left": ref, "right": {**ref, "run_id": "b" * 32}}),
                    ("search_factor_history", {"anchor": {"fixture": "pit_ic_v1"}, "match_on": "factor"}),
                ):
                    rejected = await session.call_tool(name, args)
                    self.assertTrue(rejected.isError)
                    self.assertNotIn(TOKEN, rejected.content[0].text)
            self.assertEqual(calls, [
                (ENDPOINT + "/search", {"query": "sample", "limit": 1}, True, None, None),
                (ENDPOINT + "/compare", {"left": ref, "right": {**ref, "run_id": "b" * 32}}, True, None, None),
                (ENDPOINT + "/factor-history", {"anchor": {"fixture": "pit_ic_v1"}, "match_on": "factor"}, True, None, None),
            ])

    async def test_comparison_accepts_only_request_bound_scoped_decisions(self):
        args = {"left": {"run_id": "a" * 32, "attempt": 1}, "right": {"run_id": "b" * 32, "attempt": 1}}
        attempt = {"fixture": "pit_ic_v1", "attempt_status": "succeeded", "definition_sha256": "d" * 64,
                   "manifest_sha256": "e" * 64, "result_sha256": "f" * 64}
        dimension = {"id": "fixture", "relation": "same", "left": "pit_ic_v1", "right": "pit_ic_v1", "reason": "Same scope."}
        metric = {"name": "pearson_ic", "unit": "coefficient", "left": 0.95, "right": 0.95, "comparable": True, "reason": None}
        valid = {"schema_version": 1, "scope": "synthetic_attempt_comparison",
                 "comparison_version": "fixed-recipe-comparison-v1", "status": "comparable",
                 "basis": "same_scope_synthetic_software_metrics_only",
                 **{side: {**attempt, **reference} for side, reference in args.items()},
                 "dimensions": [dimension], "differences": [], "metrics": [metric], "ranking": None,
                 "benchmark_comparison": None, "annualized_metrics": None, "out_of_sample_metrics": None,
                 "limitations": ["Stored synthetic software evidence only."], "synthetic_only": True,
                 "research_validated": False, "deployment_permitted": False}
        invalid = [
            {**valid, "right": {**valid["right"], "run_id": "0" * 32}},
            {**valid, "left": {**valid["left"], "manifest_sha256": "not-a-sha"}},
            {**valid, "deployment_permitted": 0},
            {**valid, "ranking": {"winner": "left"}},
            {**valid, "status": "not_comparable"},
            {**valid, "dimensions": [{**dimension, "relation": "unknown"}]},
        ]
        replies = iter([valid, *invalid])
        with mock_history(lambda *_: (200, next(replies))) as (origin, _):
            async with client(origin, TOKEN, True) as session:
                accepted = await session.call_tool("compare_factors", args)
                self.assertFalse(accepted.isError, accepted.content)
                self.assertEqual(accepted.structuredContent, valid)
                for _ in invalid:
                    self.assertTrue((await session.call_tool("compare_factors", args)).isError)

    async def test_paired_comparison_preserves_legacy_and_binds_archived_resource_usage(self):
        def arm(role, digit, status):
            return {"run_id": digit * 32, "attempt": 1, "fixture": f"portfolio_study_{role}_v1",
                    "attempt_status": status, "definition_sha256": "d" * 64,
                    "manifest_sha256": digit * 64, "result_sha256": None}

        baseline = arm("baseline", "a", "interrupted")
        candidate = arm("candidate", "b", "failed")
        keys = ("run_id", "attempt", "manifest_sha256")
        args = {side: {key: attempt[key] for key in keys[:2]} for side, attempt in
                (("left", candidate), ("right", baseline))}
        checks = ("opposite_fixed_arms", "registered_originals", "study_instance", "study_question",
                  "shared_plan_and_observations", "common_query", "frozen_code", "execution_policy",
                  "declared_environment", "study_budget", "completed_attempts", "receipt_bindings",
                  "ledger_accounting", "worker_identity")
        legacy = {
            "schema_version": 1, "scope": "synthetic_paired_portfolio_comparison",
            "comparison_version": "fixed-paired-portfolio-study-v1", "status": "not_comparable",
            "left": candidate, "right": baseline, "study_instance_sha256": "9" * 64,
            "plan_sha256": "e" * 64, "observations_sha256": "f" * 64,
            "checks": [{"id": check, "status": "matched" if index < 10 else "mismatch",
                        "reason": "Synthetic check."} for index, check in enumerate(checks)],
            "usage": {"scope": "selected_study_instance_all_attempts", "max_replay_invocations": 2,
                      "max_retries": 0, "baseline": None, "candidate": None,
                      "replay_invocations": None, "retries": None},
            "comparison": None, "net_improved": None, "after_cost_reversal": None, "ranking": None,
            "split_evidence": {"clock_source": "declared_synthetic_clocks",
                               "historical_preregistration_verified": False,
                               "independently_sealed_holdout_verified": False},
            "limitations": ["Archived synthetic fixture only."], "synthetic_only": True,
            "research_validated": False, "deployment_permitted": False,
        }
        unknown = {"status": "unknown", "method": None, "wall_ns": None, "total_cpu_us": None}
        measured = {"status": "measured", "method": "linux_rusage_thread_wait4", "wall_ns": 120,
                    "total_cpu_us": None}
        resource_usage = {"scope": "selected_archived_portfolio_attempts",
                          "baseline": {**{key: baseline[key] for key in keys}, **unknown},
                          "candidate": {**{key: candidate[key] for key in keys}, **measured}}
        valid = {**legacy, "resource_usage": resource_usage}
        wrong_study = deepcopy(valid)
        wrong_study["checks"][2]["status"] = "mismatch"
        invalid = [{**valid, "resource_usage": None}, {**valid, "study_instance_sha256": None}, wrong_study]
        for role, replacement in (
                ("candidate", {"manifest_sha256": "c" * 64}), ("candidate", {"attempt": 2}),
                ("candidate", {"run_id": "c" * 32}), ("candidate", {"wall_ns": True}),
                ("candidate", unknown), ("baseline", measured), ("baseline", {"total_cpu_us": 0}),
                ("candidate", resource_usage["baseline"])):
            invalid.append({**valid, "resource_usage": {
                **resource_usage, role: {**resource_usage[role], **replacement},
            }})
        replies = iter([legacy, valid, *invalid])
        with mock_history(lambda *_: (200, next(replies))) as (origin, calls):
            async with client(origin, TOKEN, True) as session:
                for expected in (legacy, valid):
                    result = await session.call_tool("compare_factors", args)
                    self.assertFalse(result.isError, result.content)
                    self.assertEqual(result.structuredContent, expected)
                for _ in invalid:
                    self.assertTrue((await session.call_tool("compare_factors", args)).isError)
        self.assertEqual(calls, [(ENDPOINT + "/compare", args, True, None, None)] * (2 + len(invalid)))

    async def test_search_receipts_match_the_requested_literal_filter(self):
        item = {
            "run_id": "a" * 32, "attempt": 1, "status": "blocked", "fixture": "pit_ic_late_v1",
            "question": "literal sample", "definition_sha256": "b" * 64, "manifest_sha256": "d" * 64,
            "result_status": "blocked", "finished_at": 100, "work_units": 1, "paid_api_cost_usd": 0,
            "reason": ["literal_question_substring"], "matched_terms": [],
            "term_overlap": {"matched": 0, "query": 0, "required": 0},
            "outcome_hint": {"error_code": None, "block_stage": "score", "block_reason": "incomplete_panel",
                             "message": "Synthetic score arrived late."},
        }
        valid = {
            "schema_version": 1, "scope": "synthetic_research_history", "attempt_scope": "terminal_attempts_only",
            "order": "most_recently_stored_attempt_first", "semantic_search": False,
            "filters": {"query": "literal", "fixture": None, "status": None, "limit": 10, "match_mode": "literal"},
            "matches": [item], "truncated": False, "next_cursor": None, "scanned_candidates": 1, "scan_limit": 512,
            "matching": {"literal": "Literal substring.", "related": "Word overlap.", "related_chinese": "Use literal."},
            "limitations": ["Only stored terminal attempts."], "synthetic_only": True,
            "research_validated": False, "deployment_permitted": False,
        }
        invalid = [
            {**valid, "semantic_search": True},
            {**valid, "matches": [{**item, "question": "Literal sample"}]},
            {**valid, "filters": {**valid["filters"], "limit": 1}},
            {**valid, "matches": [{**item, "manifest_sha256": "a" * 32}]},
            {**valid, "truncated": True, "next_cursor": "foreign-cursor"},
        ]
        replies = iter([valid, *invalid])
        with mock_history(lambda *_: (200, next(replies))) as (origin, _):
            async with client(origin, TOKEN, True) as session:
                accepted = await session.call_tool("search_research", {"query": "literal"})
                self.assertFalse(accepted.isError, accepted.content)
                self.assertEqual(accepted.structuredContent, valid)
                for _ in invalid:
                    self.assertTrue((await session.call_tool("search_research", {"query": "literal"})).isError)

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_HISTORY_TEST") == "1", "requires the built Rust service")
    async def test_real_owner_scoped_search_and_fixed_attempt_comparison(self):
        with temporary_history() as (port, token, grant, research):
            origin = f"http://127.0.0.1:{port}"
            question = "Archived SDK receipt for history"
            first = seed_run(port, token, OWNER, "history-one", question, approve=True)
            second = seed_run(port, token, OWNER, "history-two", question, approve=True)
            blocked = seed_run(port, token, OWNER, "history-late", question, "pit_ic_late_v1", approve=True)
            foreign = seed_run(port, token, OTHER, "foreign", question, approve=True)
            pending = seed_run(port, token, OWNER, "pending", question)
            weighted = seed_run(port, token, OWNER, "history-weighted", "Fixed generated expression", "weighted_difference_v1", approve=True)
            self.assertEqual(weighted["status"], "succeeded")
            study = {arm:seed_run(port,token,OWNER,"history-study."+arm,"Fixed paired portfolio study",
                                  "portfolio_study_"+arm+"_v1",approve=True) for arm in ("baseline","candidate")}
            self.assertTrue(all(run["status"] == "succeeded" for run in study.values()))
            grid = seed_run(port,token,OWNER,"history-grid.w22","Frozen grid point","factor_grid_22_v1",approve=True)
            self.assertEqual(grid["status"],"succeeded")
            self.assertEqual((first["status"], second["status"], blocked["status"], foreign["status"], pending["status"]),
                             ("succeeded", "succeeded", "blocked", "succeeded", "awaiting_approval"))
            database = research / "runs.sqlite3"
            frozen = hashlib.sha256(database.read_bytes()).digest()

            def selection(run):
                return {"run_id": run["run_id"], "attempt": 1}

            async with client(origin, grant, True) as session:
                grid_page = await session.call_tool("search_factor_history",{"anchor":{"fixture":"factor_grid_22_v1"}})
                self.assertFalse(grid_page.isError,grid_page.content)
                self.assertEqual(grid_page.structuredContent["identity"]["parameters"],{"left_weight":2,"right_weight":2})
                self.assertEqual([row["run_id"] for row in grid_page.structuredContent["matches"]],[grid["run_id"]])
                scaled = await session.call_tool("compare_factors",{"left":selection(weighted),"right":selection(grid)})
                self.assertFalse(scaled.isError,scaled.content)
                self.assertEqual(scaled.structuredContent["status"],"not_comparable")
                expression = next(item for item in scaled.structuredContent["dimensions"] if item["id"] == "generating_expression")
                self.assertEqual(expression["relation"],"different")
                study_identities = []
                for arm in ("baseline","candidate"):
                    page = await session.call_tool("search_factor_history",{"anchor":{"fixture":"portfolio_study_"+arm+"_v1"}})
                    self.assertFalse(page.isError,page.content)
                    identity = page.structuredContent["identity"]
                    self.assertEqual(identity["formula_status"],"upstream_generation_unknown")
                    self.assertEqual([doc["slot"] for doc in identity["data_version"]["documents"]],
                                     ["observations","plan","quotes","roster1","roster2","roster3","scores"])
                    self.assertEqual([row["run_id"] for row in page.structuredContent["matches"]],[study[arm]["run_id"]])
                    study_identities.append(identity)
                self.assertNotEqual(study_identities[0]["factor_sha256"],study_identities[1]["factor_sha256"])
                self.assertEqual(study_identities[0]["data_version"],study_identities[1]["data_version"])
                paired_request = {"left":selection(study["baseline"]),"right":selection(study["candidate"])}
                paired = await session.call_tool("compare_factors",paired_request)
                self.assertFalse(paired.isError,paired.content)
                self.assertEqual(paired.structuredContent["scope"],"synthetic_paired_portfolio_comparison")
                self.assertEqual(paired.structuredContent["status"],"comparable")
                self.assertEqual(paired.structuredContent["comparison"]["contribution"]["net_pnl_minor"],-10)
                same_arm = await session.call_tool("compare_factors",{"left":selection(study["baseline"]),"right":selection(study["baseline"])})
                self.assertFalse(same_arm.isError,same_arm.content)
                self.assertEqual(same_arm.structuredContent["status"],"not_comparable")
                self.assertIsNone(same_arm.structuredContent["comparison"])
                formula_page = await session.call_tool("search_factor_history", {"anchor":{"fixture":"weighted_difference_v1"}})
                self.assertFalse(formula_page.isError,formula_page.content)
                identity = formula_page.structuredContent["identity"]
                self.assertEqual(identity["parameters"],{"left_weight":1,"right_weight":1})
                self.assertEqual(identity["formula_status"],"known_fixed_expression")
                self.assertEqual([doc["slot"] for doc in identity["data_version"]["documents"]],["prices","raw_signals","roster"])
                self.assertEqual([row["run_id"] for row in formula_page.structuredContent["matches"]],[weighted["run_id"]])
                formula_compare = await session.call_tool("compare_factors", {"left":selection(weighted),"right":selection(weighted)})
                self.assertFalse(formula_compare.isError,formula_compare.content)
                self.assertEqual(formula_compare.structuredContent["status"],"comparable")
                dimension = next(item for item in formula_compare.structuredContent["dimensions"] if item["id"] == "generating_expression")
                self.assertEqual(dimension["relation"],"same")
                result = await session.call_tool("search_research", {
                    "query": question, "fixture": "pit_ic_v1", "status": "succeeded", "limit": 20,
                })
                self.assertFalse(result.isError, result.content)
                history = result.structuredContent
                self.assertEqual({item["run_id"] for item in history["matches"]}, {first["run_id"], second["run_id"]})
                self.assertFalse(history["research_validated"])
                self.assertFalse(history["deployment_permitted"])
                related_input = {"query": "ARCHIVED receipt", "match_mode": "related",
                                 "fixture": "pit_ic_v1", "status": "succeeded", "limit": 1}
                page = await session.call_tool("search_research", related_input)
                self.assertFalse(page.isError, page.content)
                self.assertTrue(page.structuredContent["truncated"])
                self.assertEqual(page.structuredContent["matches"][0]["matched_terms"], ["archived", "receipt"])
                cursor = page.structuredContent["next_cursor"]
                other_page = await session.call_tool("search_research", {**related_input, "cursor": cursor})
                self.assertFalse(other_page.isError, other_page.content)
                self.assertNotEqual(other_page.structuredContent["matches"][0]["run_id"],
                                    page.structuredContent["matches"][0]["run_id"])
                self.assertTrue((await session.call_tool(
                    "search_research", {**related_input, "status": "blocked", "cursor": cursor},
                )).isError)

                result = await session.call_tool("compare_factors", {"left": selection(first), "right": selection(second)})
                self.assertFalse(result.isError, result.content)
                self.assertEqual(result.structuredContent["status"], "comparable")
                self.assertEqual(result.structuredContent["left"]["manifest_sha256"], first["manifest_sha256"])
                self.assertTrue(any(metric["comparable"] for metric in result.structuredContent["metrics"]))
                self.assertIsNone(result.structuredContent["ranking"])

                result = await session.call_tool("compare_factors", {"left": selection(first), "right": selection(blocked)})
                self.assertFalse(result.isError, result.content)
                self.assertEqual(result.structuredContent["status"], "not_comparable")
                self.assertTrue(result.structuredContent["differences"])
                self.assertTrue(all(not metric["comparable"] for metric in result.structuredContent["metrics"]))
                self.assertIsNone(result.structuredContent["out_of_sample_metrics"])

                for right in (selection(foreign), {"run_id": first["run_id"], "attempt": 30}):
                    result = await session.call_tool("compare_factors", {"left": selection(first), "right": right})
                    self.assertTrue(result.isError)
                    self.assertIn("not_found", result.content[0].text)
                    self.assertNotIn(foreign["run_id"], result.content[0].text)

                exact = await session.call_tool("search_factor_history", {
                    "anchor": {"fixture": "pit_ic_v1"},
                })
                self.assertFalse(exact.isError, exact.content)
                self.assertEqual({item["run_id"] for item in exact.structuredContent["matches"]},
                                 {first["run_id"], second["run_id"]})
                self.assertIs(exact.structuredContent["research_validated"], False)
                self.assertIs(exact.structuredContent["deployment_permitted"], False)

                factor_query = {"anchor": {"run_id": pending["run_id"]}, "match_on": "factor"}
                related = await session.call_tool("search_factor_history", factor_query)
                self.assertFalse(related.isError, related.content)
                self.assertEqual({item["run_id"] for item in related.structuredContent["matches"]},
                                 {first["run_id"], second["run_id"], blocked["run_id"]})

                page = await session.call_tool("search_factor_history", {**factor_query, "limit": 1})
                self.assertFalse(page.isError, page.content)
                cursor = page.structuredContent["next_cursor"]
                self.assertIsNotNone(cursor)
                resumed = await session.call_tool("search_factor_history", {**factor_query, "limit": 1, "cursor": cursor})
                self.assertFalse(resumed.isError, resumed.content)
                self.assertNotEqual(resumed.structuredContent["matches"][0]["run_id"],
                                    page.structuredContent["matches"][0]["run_id"])
                for changed in ({"status": "blocked"}, {"match_on": "factor_and_data"}, {"anchor": {"fixture": "pit_ic_v1"}}):
                    result = await session.call_tool("search_factor_history", {**factor_query, "limit": 1, "cursor": cursor, **changed})
                    self.assertTrue(result.isError)
                for unavailable in (foreign["run_id"], "0" * 32):
                    result = await session.call_tool("search_factor_history", {"anchor": {"run_id": unavailable}})
                    self.assertTrue(result.isError)
                    self.assertIn("not_found", result.content[0].text)
                    self.assertNotIn(unavailable, result.content[0].text)
            # Feed altered copies of the real wire receipt through the same SDK.
            bad_fingerprint = deepcopy(exact.structuredContent)
            bad_fingerprint["identity"]["factor_ast"]["source_id"] = "DIFFERENT_SOURCE"
            bad_data = deepcopy(exact.structuredContent)
            bad_data["matches"][0]["factor_identity"]["data_version"]["documents"][0]["sha256"] = "0" * 64
            bad_anchor = deepcopy(exact.structuredContent)
            bad_anchor["anchor"] = {"fixture": "portfolio_v1"}
            bad_match = deepcopy(exact.structuredContent)
            bad_match["matches"][0]["same_data_version"] = False
            replies = iter((bad_fingerprint, bad_data, bad_anchor, bad_match))
            with mock_history(lambda *_: (200, next(replies))) as (origin, calls):
                async with client(origin, TOKEN, True) as projected:
                    for _ in range(4):
                        refused = await projected.call_tool("search_factor_history", {"anchor": {"fixture": "pit_ic_v1"}})
                        self.assertTrue(refused.isError)
                        self.assertIsNone(refused.structuredContent)
                self.assertEqual(len(calls), 4)
            corrupt_pairs = []
            for kind in ("delta","checks","budget","missing_hash","effect","arm","status"):
                corrupted = deepcopy(paired.structuredContent)
                if kind == "delta":
                    corrupted["comparison"]["contribution"]["net_pnl_minor"] = 0
                elif kind == "checks":
                    corrupted["checks"].pop()
                elif kind == "budget":
                    corrupted["usage"]["baseline"]["spent_units"] = 0
                elif kind == "missing_hash":
                    corrupted["plan_sha256"] = None
                elif kind == "effect":
                    corrupted["net_improved"] = True
                elif kind == "arm":
                    corrupted["comparison"]["arms"]["baseline"]["attempt"] = corrupted["comparison"]["arms"]["candidate"]["attempt"]
                else:
                    corrupted["status"] = "not_comparable"
                corrupt_pairs.append(corrupted)
            pair_replies = iter(corrupt_pairs + [paired.structuredContent])
            with mock_history(lambda *_:(200,next(pair_replies))) as (origin,calls):
                async with client(origin,TOKEN,True) as projected:
                    for _ in corrupt_pairs:
                        refused = await projected.call_tool("compare_factors",paired_request)
                        self.assertTrue(refused.isError)
                        self.assertIsNone(refused.structuredContent)
                    accepted = await projected.call_tool("compare_factors",paired_request)
                    self.assertFalse(accepted.isError,accepted.content)
                    self.assertEqual(accepted.structuredContent,paired.structuredContent)
            self.assertEqual(frozen, hashlib.sha256(database.read_bytes()).digest())


if __name__ == "__main__":
    unittest.main()
