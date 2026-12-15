"""Check the optional synthetic audit tools through the MCP stdio SDK."""

from contextlib import asynccontextmanager, contextmanager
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
BASE_TOOLS = {"research_pit_ic", "research_portfolio_replay"}
AUDIT_TOOLS = {"get_audit_evidence", "verify_research_attempt"}
TOKEN = "d" * 64
REVIEW = "a" * 32
DEFINITION = "b" * 64
MANIFEST = "c" * 64
ROUTE = "/v1/workspace/research/reviews/" + REVIEW
BINDING = {"definition_sha256": DEFINITION, "manifest_sha256": MANIFEST}


@asynccontextmanager
async def client(settings, *, evidence_role=None):
    environment = {
        "PATH": os.defpath,
        "CATALOG_URL": None,
        "CATALOG_READER_TOKEN": None,
        "SYNTHETIC_RUN_URL": None,
        "SYNTHETIC_RUN_TOKEN": None,
        "RESEARCH_AUDIT_URL": None,
        "RESEARCH_AUDITOR_TOKEN": None,
        "ALPHALAB_BASELINE_TOOLS": None,
        **settings,
    }
    # The stdio client inherits only its default platform whitelist plus env.
    args = ["-I", "-B", str(SERVER), "--binary", str(BINARY)]
    if evidence_role is not None:
        args.extend(["--evidence-role", evidence_role])
    parameters = StdioServerParameters(
        command=sys.executable,
        args=args,
        env={name: value for name, value in environment.items() if value is not None},
        cwd=ROOT,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as session:
            await session.initialize()
            yield session


@contextmanager
def upstream(replies):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.reply()

        def do_POST(self):
            self.reply()

        def log_message(self, *args):
            pass

        def reply(self):
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size)) if size else None
            requests.append((self.command, self.path, self.headers.get("Authorization") == f"Bearer {TOKEN}",
                             self.headers.get("Origin"), self.headers.get("X-Alpha-User-Id"), body))
            status, response = replies.get((self.command, self.path), (404, b""))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{service.server_port}", requests
        finally:
            service.shutdown()
            thread.join()


def audit_environment(origin):
    return {"RESEARCH_AUDIT_URL": origin, "RESEARCH_AUDITOR_TOKEN": TOKEN}


@contextmanager
def rust_audit():
    with TemporaryDirectory(prefix="alphalab-audit-sdk-") as name:
        root = Path(name)
        workspace, research, audit = (root / name for name in ("workspace", "research", "audit"))
        arguments = [str(BINARY), "workspace", "--directory", str(workspace), "--cwd", str(ROOT), "--port", "0",
                     "--research-state", str(research), "--audit-state", str(audit), "--audit-reviewer", "mcp-auditor"]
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
                audit_token = json.loads((audit / "auditor-grant.json").read_text())["token"]
                yield port, token, audit_token, research
            finally:
                process.terminate()
                process.wait(timeout=8)


def rust_call(port, token, method, request_path, body=None, owner=None):
    headers = {"Authorization": "Bearer " + token}
    if owner:
        headers["X-Alpha-User-Id"] = owner
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, request_path, None if body is None else raw_json(body).encode(), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def raw_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def archived_receipt(resource_usage=None):
    documents = []
    for slot in ("query", "roster", "scores", "prices"):
        source = f"examples/research/pit-ic/{slot}.synthetic.json"
        content = (ROOT / source).read_bytes().decode("utf-8")
        documents.append({
            "slot": slot, "source": source, "embedded_source_sha256": digest(content),
            "sha256": digest(content), "bytes": len(content.encode("utf-8")), "encoding": "utf-8",
            "content": content,
        })
    definition = {
        "schema_version": 1, "scope": "synthetic_research_recipe", "provenance": "RECONSTRUCTED_FROM_CHAT",
        "question": "Verify the frozen synthetic source", "fixture": "pit_ic_v1", "budget_units": 1,
        "recipe": {}, "inputs": {"sha256": digest(raw_json(documents)), "documents": documents}, "code": {},
        "environment": {}, "policy": {}, "preflight": {}, "execution_admission": {},
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
    }
    definition_sha256 = digest(raw_json(definition))
    run_id = "e" * 32
    approval = {
        "run_id": run_id, "owner": "synthetic-author", "attempt": 1, "retry_of": None,
        "definition_sha256": definition_sha256, "approved_at": 10, "expires_at": 310,
    }
    approval_sha256 = digest(raw_json(approval))
    manifest = {
        "schema_version": 1, "scope": "synthetic_research_attempt", "run_id": run_id, "attempt": 1,
        "definition_sha256": definition_sha256, "approval_sha256": approval_sha256, "status": "failed",
        "approved_at": 10, "started_at": 20, "finished_at": 30, "work_units": 1, "paid_api_cost_usd": 0,
        "result_sha256": None, "error": "worker_failed", "synthetic_only": True,
        "research_validated": False, "deployment_permitted": False,
    }
    if resource_usage is not None:
        manifest["resource_usage"] = resource_usage
    manifest_sha256 = digest(raw_json(manifest))
    evidence = {
        "definition": definition, "manifest": manifest, "approval": approval, "result": None,
        "original_bytes": {"definition": raw_json(definition), "manifest": raw_json(manifest),
                           "approval": raw_json(approval), "result": None},
        "definition_sha256": definition_sha256, "manifest_sha256": manifest_sha256,
        "approval_sha256": approval_sha256, "result_sha256": None,
    }
    evidence["input_sha256"] = digest(raw_json(evidence))
    assignment = {
        "schema_version": 1, "scope": "synthetic_audit_assignment", "policy_version": "independent-audit-v1",
        "review_id": REVIEW, "author_principal": approval["owner"], "reviewer_principal": "synthetic-reviewer",
        "run_id": run_id, "attempt": 1, "definition_sha256": definition_sha256, "manifest_sha256": manifest_sha256,
        "input_sha256": evidence["input_sha256"], "created_at": 40, "synthetic_only": True,
        "research_validated": False, "deployment_permitted": False,
    }
    return {
        "schema_version": 1, "scope": "synthetic_independent_audit", "policy_version": "independent-audit-v1",
        "review_id": REVIEW, "author_principal": approval["owner"], "reviewer_principal": "synthetic-reviewer",
        "run_id": run_id, "attempt": 1, "definition_sha256": definition_sha256, "manifest_sha256": manifest_sha256,
        "created_at": 40, "verified_at": None, "status": "assigned", "verdict": None,
        "assignment": assignment, "assignment_sha256": digest(raw_json(assignment)),
        "evidence": evidence,
        "verification": None, "verification_sha256": None, "synthetic_only": True,
        "research_validated": False, "deployment_permitted": False,
    }


class ResearchAuditMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_are_optional_and_invalid_configuration_fails_closed(self):
        for settings in (
            {}, {"RESEARCH_AUDITOR_TOKEN": TOKEN}, {"RESEARCH_AUDIT_URL": "http://127.0.0.1:8888"},
            audit_environment("http://localhost:8888"),
            audit_environment("http://127.0.0.1:8888/private"),
            {**audit_environment("http://127.0.0.1:8888"), "RESEARCH_AUDITOR_TOKEN": "token"},
        ):
            async with client(settings) as session:
                self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, BASE_TOOLS)

    async def test_only_declared_operations_and_arguments_can_access_the_service(self):
        with upstream({}) as (origin, requests):
            async with client(audit_environment(origin)) as session:
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                self.assertEqual(set(tools), BASE_TOOLS | AUDIT_TOOLS)
                self.assertTrue(tools["get_audit_evidence"].annotations.readOnlyHint)
                self.assertFalse(tools["verify_research_attempt"].annotations.readOnlyHint)
                for name in AUDIT_TOOLS:
                    self.assertFalse(tools[name].inputSchema["additionalProperties"])
                for name, args in [
                    ("get_audit_evidence", {"review_id": "../other"}),
                    ("get_audit_evidence", {"review_id": REVIEW, "reviewer_id": "other"}),
                    ("get_audit_evidence", {"review_id": REVIEW, "path": "/tmp/snapshot"}),
                    ("verify_research_attempt", {"review_id": REVIEW, **BINDING, "verdict": "passed"}),
                    ("verify_research_attempt", {"review_id": REVIEW, "manifest_sha256": MANIFEST}),
                    ("verify_research_attempt", {"review_id": REVIEW, **BINDING, "manifest_sha256": 8}),
                ]:
                    self.assertTrue((await session.call_tool(name, args)).isError)
                self.assertEqual(requests, [])
                for name, args in [
                    ("get_audit_evidence", {"review_id": REVIEW}),
                    ("verify_research_attempt", {"review_id": REVIEW, **BINDING}),
                ]:
                    result = await session.call_tool(name, args)
                    self.assertTrue(result.isError)
                    self.assertIn("not_found", result.content[0].text)
            self.assertEqual(requests, [
                ("GET", ROUTE, True, None, None, None),
                ("POST", ROUTE + "/verify", True, None, None, BINDING),
            ])

    async def test_read_projects_real_archived_source_and_rejects_corruption(self):
        good = archived_receipt()
        replies = {("GET", ROUTE): (200, raw_json(good).encode())}
        with upstream(replies) as (origin, _):
            async with client(audit_environment(origin)) as session:
                reply = await session.call_tool("get_audit_evidence", {"review_id": REVIEW})
                self.assertFalse(reply.isError, reply.content)
                evidence = reply.structuredContent["evidence"]
                self.assertEqual(evidence["documents"][2]["content"],
                                 good["evidence"]["definition"]["inputs"]["documents"][2]["content"])
                self.assertNotIn("original_bytes", evidence)
                self.assertNotIn("source", evidence["documents"][2])
                self.assertNotIn("resource_usage", evidence["manifest"])

                usage = {"schema_version": 1, "method": "linux_rusage_thread_wait4", "wall_ns": 1000,
                         "thread": {"user_cpu_us": 2, "system_cpu_us": 3, "reason": None},
                         "subprocesses": [], "total_cpu_us": 5, "total_cpu_reason": None}
                measured = archived_receipt(usage)
                replies["GET", ROUTE] = (200, raw_json(measured).encode())
                reply = await session.call_tool("get_audit_evidence", {"review_id": REVIEW})
                self.assertFalse(reply.isError, reply.content)
                self.assertEqual(reply.structuredContent["evidence"]["manifest"], measured["evidence"]["manifest"])

                malformed = archived_receipt()
                malformed["evidence"]["original_bytes"]["definition"] += " "
                for raw in (
                    raw_json({**good, "review_id": "0" * 32}).encode(),
                    raw_json({**good, "reviewer_principal": good["author_principal"]}).encode(),
                    raw_json(malformed).encode(),
                    raw_json(archived_receipt({**usage, "total_cpu_us": 10})).encode(),
                    raw_json({**good, "research_validated": 0}).encode(),
                    raw_json({**good, "unknown": TOKEN}).encode(),
                    b" " * (2 * 1024 * 1024 + 1),
                ):
                    replies["GET", ROUTE] = (200, raw)
                    rejected = await session.call_tool("get_audit_evidence", {"review_id": REVIEW})
                    self.assertTrue(rejected.isError)
                    self.assertNotIn(TOKEN, rejected.content[0].text)

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_AUDIT_TEST") == "1", "run explicitly with the built Rust backend")
    async def test_disposable_rust_assignment_and_immutable_verify_over_stdio(self):
        await self.check_rust_assignment("pit_ic_late_v1", "blocked")

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_AUDIT_TEST") == "1", "run explicitly with the built Rust backend")
    async def test_weighted_original_formula_and_v2_audit_over_stdio(self):
        await self.check_rust_assignment("weighted_difference_v1", "succeeded")

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_AUDIT_TEST") == "1", "run explicitly with the built Rust backend")
    async def test_study_frozen_plan_and_same_engine_audit_over_stdio(self):
        for arm in ("baseline","candidate"):
            with self.subTest(arm=arm):
                await self.check_rust_assignment("portfolio_study_"+arm+"_v1", "succeeded")

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_AUDIT_TEST") == "1", "run explicitly with the built Rust backend")
    async def test_grid_parameters_and_v2_audit_over_stdio(self):
        for point in ("11","22","12"):
            with self.subTest(point=point):
                await self.check_rust_assignment("factor_grid_"+point+"_v1", "succeeded")

    @unittest.skipUnless(os.environ.get("ALPHALAB_REAL_AUDIT_TEST") == "1", "run explicitly with the built Rust backend")
    async def test_assigned_order_replays_keep_blocked_outcomes_and_unknown_rates(self):
        for case in ("reference", "zero_capacity", "missing_ask"):
            with self.subTest(case=case):
                await self.check_rust_assignment(f"order_{case}_v1", "succeeded" if case == "reference" else "blocked")

    async def check_rust_assignment(self, fixture, expected):
        with rust_audit() as (port, token, audit_token, research):
            def owner_call(method, path, body=None):
                return rust_call(port, token, method, path, body, "mcp-author")

            runs = "/v1/workspace/research/runs"
            is_study = fixture.startswith("portfolio_study_")
            is_order = fixture.startswith("order_")
            key = "stdio-audited"
            if is_study:
                key += "." + ("baseline" if fixture == "portfolio_study_baseline_v1" else "candidate")
            if fixture.startswith("factor_grid_"):
                key += ".w" + fixture.split("_")[2]
            status, run = owner_call("POST", runs, {
                "idempotency_key": key, "question": "Verify archived synthetic evidence",
                "fixture": fixture, "budget_units": 1,
            })
            self.assertEqual(status, 201)
            run_path = runs + "/" + run["run_id"]
            definition = {"definition_sha256": run["definition_sha256"]}
            self.assertEqual(owner_call("POST", run_path + "/approve", definition)[0], 200)
            deadline = monotonic() + 8
            while monotonic() < deadline:
                status, run = owner_call("GET", run_path)
                self.assertEqual(status, 200)
                if run["status"] in ("succeeded", "blocked", "failed", "interrupted"):
                    break
                sleep(0.025)
            self.assertEqual(run["status"], expected)
            binding = {**definition, "manifest_sha256": run["manifest_sha256"]}
            status, assignment = owner_call("POST", run_path + "/reviews", {
                **binding, "reviewer_principal": "mcp-auditor", "attempt": 1,
            })
            self.assertEqual(status, 201)
            args = {"review_id": assignment["review_id"]}
            database = research / "runs.sqlite3"
            original_database = hashlib.sha256(database.read_bytes()).digest()
            async with client({
                "RESEARCH_AUDIT_URL": f"http://127.0.0.1:{port}", "RESEARCH_AUDITOR_TOKEN": audit_token,
            }) as session:
                evidence = await session.call_tool("get_audit_evidence", args)
                self.assertFalse(evidence.isError, evidence.content)
                self.assertEqual(evidence.structuredContent["evidence"]["manifest"]["resource_usage"],
                                 run["manifest"]["resource_usage"])
                docs = evidence.structuredContent["evidence"]["documents"]
                self.assertEqual(docs[2]["content"], assignment["evidence"]["definition"]["inputs"]["documents"][2]["content"])
                if fixture == "pit_ic_late_v1":
                    self.assertNotEqual(docs[2]["sha256"], docs[2]["embedded_source_sha256"])
                elif is_order:
                    self.assertEqual([doc["slot"] for doc in docs],
                                     ["query", "roster1", "roster2", "roster3", "scores", "quotes", "settlement", "protocol"])
                    self.assertEqual(len(json.loads(docs[7]["content"])["orders"]), 6)
                    self.assertEqual(evidence.structuredContent["evidence"]["result"], run["result"])
                elif is_study:
                    self.assertEqual([doc["slot"] for doc in docs],
                                     ["query","roster1","roster2","roster3","scores","quotes","plan","observations"])
                    self.assertEqual(json.loads(docs[6]["content"])["budget"]["max_retries"],0)
                    self.assertEqual(docs[7]["sha256"],json.loads(docs[6]["content"])["observations_sha256"])
                else:
                    self.assertEqual([doc["slot"] for doc in docs],
                                     ["query","roster","scores","prices","raw_signals","base_query","formula","lineage"])
                    parameters = {"left_weight":1,"right_weight":1}
                    if fixture.startswith("factor_grid_"):
                        point = fixture.split("_")[2]
                        parameters = {"left_weight":int(point[0]),"right_weight":int(point[1])}
                    self.assertEqual(json.loads(docs[6]["content"])["parameters"],parameters)
                    self.assertIsInstance(json.loads(docs[7]["content"]),list)
                wrong = await session.call_tool("verify_research_attempt", {**args, **binding, "manifest_sha256": "0" * 64})
                self.assertTrue(wrong.isError)
                verified = await session.call_tool("verify_research_attempt", {**args, **binding})
                self.assertFalse(verified.isError, verified.content)
                result = verified.structuredContent
                self.assertEqual(result["status"], "reviewed")
                self.assertEqual(result["verdict"], "blocked" if expected == "blocked" and not is_order else "matched")
                checks = {check["id"]: check["status"] for check in result["verification"]["metrics"]["checks"]}
                metrics = result["verification"]["metrics"]
                if fixture == "pit_ic_late_v1":
                    self.assertEqual(checks["late_evidence_status"], "matched")
                    self.assertEqual(checks["late_score_clock"], "blocked")
                    self.assertEqual(metrics["verifier_version"],"research-audit-metrics-v1")
                elif is_order:
                    self.assertEqual(metrics["verifier_version"], "research-audit-metrics-v3")
                    self.assertEqual(metrics["method"], "controlled_recomputation_same_engine")
                    self.assertEqual(result["evidence"]["manifest"]["status"], expected)
                    self.assertEqual("fully_known_fill_rate" in metrics["verified_metrics"], expected == "succeeded")
                    for field in ("orders", "ledger_proof", "status_counts", "order_receipt_sha256"):
                        self.assertEqual(checks[field], "matched")
                elif is_study:
                    self.assertEqual(metrics["verifier_version"],"research-audit-metrics-v1")
                    self.assertEqual(metrics["method"],"controlled_recomputation_same_engine")
                else:
                    self.assertEqual(metrics["verifier_version"],"research-audit-metrics-v2")
                    self.assertEqual(metrics["method"],"independent_weighted_difference_pit_oracle")
                    for check in ("fixed_generating_expression","generated_score_snapshot_sha256","generated_query"):
                        self.assertEqual(checks[check],"matched")
                self.assertFalse(result["research_validated"])
                self.assertFalse(result["deployment_permitted"])
                repeated = await session.call_tool("verify_research_attempt", {**args, **binding})
                self.assertEqual(result, repeated.structuredContent)
            self.assertEqual(original_database, hashlib.sha256(database.read_bytes()).digest())

    @unittest.skipUnless(os.environ.get("ALPHALAB_BASELINE_TEST") == "1", "run explicitly with the pinned adapter installed")
    async def test_real_model_free_upstream_comparison_through_sdk(self):
        async with client({"ALPHALAB_BASELINE_TOOLS": "1"}) as session:
            self.assertEqual({tool.name for tool in (await session.list_tools()).tools},
                             BASE_TOOLS | {"compare_upstream_fixture"})
            rejected = await session.call_tool("compare_upstream_fixture", {"path": "/tmp/synthetic"})
            self.assertTrue(rejected.isError)
            reply = await session.call_tool("compare_upstream_fixture", {})
            self.assertFalse(reply.isError, reply.content)
            result = reply.structuredContent
            self.assertEqual(result["status"], "matched")
            self.assertEqual(result["costs"], {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0})
            self.assertFalse(result["full_rdagent_workflow_executed"])
            self.assertEqual(result["controlled_baseline_study"], "NOT_RUN")
            self.assertTrue(result["source"]["shared_upstream_blob"])


if __name__ == "__main__":
    unittest.main()
