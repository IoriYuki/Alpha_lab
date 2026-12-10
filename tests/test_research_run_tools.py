"""SDK stdio checks for the synthetic run tools and opt-in local-service smoke.

Unit transport: python3 -I -B tests/test_research_run_tools.py
Real service: set SYNTHETIC_RUN_URL and SYNTHETIC_RUN_TOKEN to the restricted grant.
    python3 -I -B tests/test_research_run_tools.py --live-submit p0c-smoke
After approving the printed definition independently as the owner:
    python3 -I -B tests/test_research_run_tools.py --live-status RUN_ID --expect succeeded
"""

import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryFile
from threading import Thread
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
LEGACY_TOOLS = {"research_pit_ic", "research_portfolio_replay"}
CATALOG_TOOLS = {"search_factors", "get_factor", "get_replay_evidence"}
RUN_TOOLS = {"submit_research", "get_run_status"}
ENDPOINT = "/v1/workspace/research/runs"
TOKEN = "c" * 64
RUN_ID = "a" * 32
OTHER_ID = "b" * 32
DIGEST = "d" * 64
SUBMISSION = {
    "idempotency_key": "sdk:fixture-001",
    "question": "核对固定样例。",
    "fixture": "pit_ic_v1",
    "budget_units": 2,
}


def run_receipt(submission, run_id=RUN_ID):
    definition = {
        "schema_version": 1,
        "scope": "synthetic_research_recipe",
        "provenance": "RECONSTRUCTED_FROM_CHAT",
        "question": submission["question"],
        "fixture": submission["fixture"],
        "budget_units": submission["budget_units"],
        "recipe": {"sha256": DIGEST, "manifest": {"private_note": "omit-definition"}},
        "inputs": {"sha256": DIGEST, "documents": []},
        "code": {"sha256": DIGEST, "manifest": {}},
        "policy": {"sha256": DIGEST, "manifest": {}},
        "environment": {"os": "linux"},
        "preflight": {"receipt": {"validated": False, "deployment_permitted": False, "contract_status": "blocked"}},
        "execution_admission": {
            "requires_store_approval_and_budget_reservation": True, "scientific_execution_permitted": False,
        },
        "synthetic_only": True,
        "research_validated": False,
        "deployment_permitted": False,
    }
    budget = {"limit_units": submission["budget_units"], "reserved_units": 0, "spent_units": 0}
    return {
        "schema_version": 1, "scope": "synthetic_research_run", "run_id": run_id,
        "status": "awaiting_approval", "definition_sha256": DIGEST, "definition": definition,
        "budget": budget, "owner_budget": {**budget, "limit_units": 10},
        "attempt_number": 0, "active_attempt": None, "attempts": [],
        "result": None, "manifest": None, "manifest_sha256": None, "error": None,
        "created_at": 1, "updated_at": 1,
        "costs": {"currency": "USD", "paid_api_cost": 0, "work_unit": "fixed_synthetic_invocation"},
        "research_validated": False, "deployment_permitted": False,
    }


@contextmanager
def endpoint(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            value = json.loads(body) if body else None
            headers = {name.lower(): value for name, value in self.headers.items()}
            request = (self.command, self.path, headers, value)
            requests.append(request)
            code, response = respond(*request)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

        do_POST = handle_request
        do_GET = handle_request

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


@asynccontextmanager
async def connected(environment, diagnostics, binary=sys.executable):
    options = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", str(SERVER), "--binary", str(binary)],
        env=environment,
    )
    async with stdio_client(options, errlog=diagnostics) as (rx, tx):
        async with ClientSession(rx, tx, read_timeout_seconds=timedelta(seconds=12)) as session:
            await session.initialize()
            yield session


def run_environment(origin, credential=TOKEN):
    return {"SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": credential}


class ResearchRunToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_inventory_and_fail_closed_configuration(self):
        origin = "http://127.0.0.1:45001"
        catalog = {"CATALOG_URL": origin, "CATALOG_READER_TOKEN": TOKEN}
        for environment, defined, diagnostic in (
            ({}, LEGACY_TOOLS, False),
            (catalog, LEGACY_TOOLS | CATALOG_TOOLS, False),
            (run_environment(origin), LEGACY_TOOLS | RUN_TOOLS, False),
            ({**catalog, **run_environment(origin)}, LEGACY_TOOLS | CATALOG_TOOLS | RUN_TOOLS, False),
            ({**catalog, "SYNTHETIC_RUN_URL": origin}, LEGACY_TOOLS | CATALOG_TOOLS, True),
            (run_environment(origin, "not-a-grant"), LEGACY_TOOLS, True),
            (run_environment(origin + "/admin"), LEGACY_TOOLS, True),
        ):
            with TemporaryFile() as log:
                async with connected(environment, log) as session:
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(tools.keys(), defined)
                    for name in defined & RUN_TOOLS:
                        self.assertEqual(tools[name].annotations.readOnlyHint, name == "get_run_status")
                        self.assertTrue(tools[name].annotations.idempotentHint)
                        self.assertFalse(tools[name].inputSchema["additionalProperties"])
                log.seek(0)
                messages = log.read()
                self.assertEqual(bool(messages), diagnostic)
                self.assertNotIn(TOKEN.encode(), messages)

    async def test_requests_bind_receipts_and_hide_unapproved_fields(self):
        def respond(method, path, headers, body):
            if headers.get("authorization") != f"Bearer {TOKEN}":
                return 401, {"error": TOKEN}
            if method == "POST":
                if body["idempotency_key"] == "conflict":
                    return 409, {"error": TOKEN}
                if body["idempotency_key"] == "mismatch":
                    return 201, run_receipt({**body, "question": "Wrong question"})
                return 201, run_receipt(body)
            if path.endswith(OTHER_ID):
                return 200, run_receipt(SUBMISSION, RUN_ID)
            if not path.endswith(RUN_ID):
                return 404, {"error": TOKEN}
            return 200, run_receipt(SUBMISSION)

        with endpoint(respond) as (origin, requests), TemporaryFile() as log:
            async with connected(run_environment(origin), log) as session:
                submit = await session.call_tool("submit_research", SUBMISSION)
                self.assertFalse(submit.isError, submit)
                self.assertNotIn("omit-definition", submit.model_dump_json())
                read = await session.call_tool("get_run_status", {"run_id": RUN_ID})
                self.assertEqual(submit.structuredContent, read.structuredContent)
                self.assertEqual(read.structuredContent["status"], "awaiting_approval")
                self.assertEqual(requests[0][0:2], ("POST", ENDPOINT))
                self.assertEqual(requests[0][3], SUBMISSION)
                self.assertEqual(requests[1][0:2], ("GET", f"{ENDPOINT}/{RUN_ID}"))
                self.assertIsNone(requests[1][3])
                for _, _, headers, _ in requests:
                    self.assertEqual(headers["authorization"], f"Bearer {TOKEN}")
                    self.assertNotIn("x-alpha-user-id", headers)
                    self.assertNotIn("origin", headers)
                for tool, arguments in (
                    ("submit_research", {**SUBMISSION, "owner": "forged"}),
                    ("submit_research", {**SUBMISSION, "budget_units": True}),
                    ("submit_research", {**SUBMISSION, "question": "  "}),
                    ("submit_research", {**SUBMISSION, "fixture": "../unsafe"}),
                    ("get_run_status", {"run_id": RUN_ID + "/approve"}),
                ):
                    self.assert_clean_error(await session.call_tool(tool, arguments))
                self.assertEqual(len(requests), 2)
                for tool, arguments in (
                    ("submit_research", {**SUBMISSION, "idempotency_key": "conflict"}),
                    ("submit_research", {**SUBMISSION, "idempotency_key": "mismatch"}),
                    ("get_run_status", {"run_id": OTHER_ID}),
                    ("get_run_status", {"run_id": "1" * 32}),
                ):
                    self.assert_clean_error(await session.call_tool(tool, arguments))
            async with connected(run_environment(origin, "1" * 64), log) as session:
                self.assert_clean_error(await session.call_tool("get_run_status", {"run_id": RUN_ID}))

    def assert_clean_error(self, result):
        self.assertTrue(result.isError)
        self.assertIsNone(result.structuredContent)
        self.assertNotIn(TOKEN, result.model_dump_json())


async def live_smoke(args):
    environment = {name: os.environ[name] for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN")}
    environment["PATH"] = os.environ.get("PATH", os.defpath)
    binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
    with TemporaryFile() as log:
        async with connected(environment, log, binary) as session:
            if not RUN_TOOLS <= {tool.name for tool in (await session.list_tools()).tools}:
                raise RuntimeError("Synthetic research tools are not configured.")
            if args.live_submit:
                submission = {
                    **SUBMISSION, "idempotency_key": args.live_submit,
                    "fixture": args.fixture, "budget_units": 1,
                }
                created = await session.call_tool("submit_research", submission)
                if created.isError or not created.structuredContent:
                    raise RuntimeError("Synthetic research submission failed.")
                run_id = created.structuredContent["run_id"]
            else:
                run_id = args.live_status
            reply = await session.call_tool("get_run_status", {"run_id": run_id})
            if reply.isError or not reply.structuredContent:
                raise RuntimeError("Synthetic research status lookup failed.")
            run = reply.structuredContent
            if args.expect and run["status"] != args.expect:
                raise RuntimeError(f"Expected {args.expect}, observed {run['status']}.")
            summary = {
                name: run[name] for name in
                ("run_id", "definition_sha256", "status", "budget", "manifest_sha256")
            }
            result = run["result"]
            if result:
                summary["result_status"] = result["status"]
                if result.get("block"):
                    summary["block_stage"] = result["block"]["stage"]
            print(json.dumps(summary))


if __name__ == "__main__":
    if any(arg.startswith(("--live-submit", "--live-status")) for arg in sys.argv[1:]):
        parser = argparse.ArgumentParser(description=__doc__)
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--live-submit", metavar="IDEMPOTENCY_KEY")
        mode.add_argument("--live-status", metavar="RUN_ID")
        parser.add_argument("--expect")
        parser.add_argument("--fixture", choices=("pit_ic_v1", "portfolio_v1", "pit_ic_late_v1", "weighted_difference_v1",
                                                  "portfolio_study_baseline_v1", "portfolio_study_candidate_v1",
                                                  "factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1"), default="portfolio_v1")
        asyncio.run(live_smoke(parser.parse_args()))
    else:
        unittest.main(verbosity=2)
