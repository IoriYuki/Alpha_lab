"""Official SDK checks for opt-in cancellation and a disposable local v2 ledger.

Run with python3 -I -B tests/test_research_cancel_mcp.py. The live test needs the
current release binary (or ALPHALAB_TEST_BINARY). It uses only fresh synthetic
state and a delayed fixed-worker shim; native/model execution stays disabled.
"""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
from time import monotonic
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
ENDPOINT = "/v1/workspace/research/runs"
OWNER = "cancel-sdk-owner"
TOKEN = "c" * 64
RUN_TOKEN = "f" * 64
RUN_ID = "a" * 32
DIGEST = "d" * 64
LEGACY_TOOLS = {"research_pit_ic", "research_portfolio_replay"}
REQUEST = {"run_id": RUN_ID, "definition_sha256": DIGEST, "expected_attempt": 0}


def sealed(receipt):
    original = {name: value for name, value in receipt.items() if name != "cancellation_sha256"}
    raw = json.dumps(original, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {**original, "cancellation_sha256": hashlib.sha256(raw).hexdigest()}


def cancellation_receipt(**changes):
    return sealed({
        "schema_version": 1, "scope": "synthetic_research_cancellation", "run_id": RUN_ID,
        "owner": OWNER, "definition_sha256": DIGEST, "status": "cancelled",
        "previous_status": "awaiting_approval", "expected_attempt": 0, "attempt": None,
        "cancelled_at": 123, "request_accepted": True, "run_terminal": True, "execution_terminated": False,
        "execution_state": "never_started", "work_units": 0, "synthetic_only": True,
        "research_validated": False, "deployment_permitted": False, **changes,
    })


def environment(origin, token=TOKEN, enabled="1"):
    return {
        "ALPHALAB_RESEARCH_CANCEL_TOOLS": enabled,
        "SYNTHETIC_CANCEL_URL": origin,
        "SYNTHETIC_CANCEL_TOKEN": token,
    }


@asynccontextmanager
async def client(settings, diagnostics):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", str(SERVER), "--binary", sys.executable],
        env={"PATH": os.defpath, **settings},
    )
    async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=12)) as session:
            await session.initialize()
            yield session


@contextmanager
def mock_service(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            # Keep only a credential match, never the credential itself, in diagnostics.
            request = {
                "path": self.path, "body": body,
                "cancel_credential": self.headers.get("Authorization") == f"Bearer {TOKEN}",
                "origin": self.headers.get("Origin"), "owner": self.headers.get("X-Alpha-User-Id"),
            }
            requests.append(request)
            status, value = respond(request)
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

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


def http_call(port, token, method, path, payload=None, owner=None):
    headers = {"Authorization": f"Bearer {token}"}
    if owner is not None:
        headers["X-Alpha-User-Id"] = owner
    if payload is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, json.dumps(payload).encode() if payload is not None else None, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@contextmanager
def temporary_service():
    """No shared state, native execution, actual calculation, or foreign process cleanup."""
    with TemporaryDirectory(prefix="alphalab-cancel-mcp-") as directory, TemporaryFile() as errors:
        root = Path(directory)
        workspace, research = root / "workspace", root / "research-v2"
        wrapper_directory = root / "delayed-worker"
        wrapper_directory.mkdir()
        started, release = root / "worker-started", root / "worker-release"
        wrapper = wrapper_directory / "python3"
        wrapper.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$$\" > " + shlex.quote(str(started)) + "\n"
            "alpha_cancel_waits=0\n"
            "while [ ! -e " + shlex.quote(str(release)) + " ]; do\n"
            "  alpha_cancel_waits=$((alpha_cancel_waits + 1))\n"
            "  if [ \"$alpha_cancel_waits\" -ge 300 ]; then exit 75; fi\n"
            "  /bin/sleep 0.1\n"
            "done\n"
            "exit 75\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o700)
        arguments = [str(BINARY), "workspace", "--directory", str(workspace), "--cwd", str(ROOT),
                     "--port", "0", "--research-state", str(research),
                     "--research-agent-owner", OWNER, "--research-cancel-owner", OWNER]
        process = subprocess.Popen(
            arguments, stdout=subprocess.PIPE, stderr=errors, text=True, start_new_session=True,
            env={"PATH": str(wrapper_directory)}, cwd=root,
        )
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=10):
                    raise RuntimeError("Disposable cancellation service readiness timed out.")
            line = process.stdout.readline()
            if not line:
                raise RuntimeError("Disposable cancellation service failed; build a binary with the v2 cancellation grant.")
            ready = json.loads(line)
            if ready["execution_enabled"] is not False:
                raise RuntimeError("Native execution must remain disabled.")
            port = int(ready["listening"].rsplit(":", 1)[1])
            yield {
                "port": port, "root": root, "research": research, "started": started, "release": release,
                "workspace_token": (workspace / "workspace.key").read_text().strip(),
                "agent": json.loads((research / "research-agent-grant.json").read_text()),
                "cancel": json.loads((research / "research-cancel-grant.json").read_text()),
            }
        finally:
            release.write_text("release\n")
            if started.exists() and started.stat().st_size:
                worker_pid = int(started.read_text().strip())
                try:
                    os.kill(worker_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
            process.stdout.close()


class CancellationMcpTests(unittest.IsolatedAsyncioTestCase):
    def assert_clean_error(self, result, secrets=(TOKEN, RUN_TOKEN)):
        self.assertTrue(result.isError)
        self.assertIsNone(result.structuredContent)
        for secret in secrets:
            self.assertNotIn(secret, result.model_dump_json())

    async def test_opt_in_inventory_requires_its_own_valid_grant(self):
        origin = "http://127.0.0.1:45001"
        for settings, wanted, diagnostic in (
            ({}, LEGACY_TOOLS, False),
            (environment(origin, enabled="0"), LEGACY_TOOLS, False),
            ({"ALPHALAB_RESEARCH_CANCEL_TOOLS": "1", "SYNTHETIC_RUN_URL": origin,
              "SYNTHETIC_RUN_TOKEN": RUN_TOKEN}, LEGACY_TOOLS | {"submit_research", "get_run_status"}, False),
            (environment(origin), LEGACY_TOOLS | {"cancel_run"}, False),
            ({"ALPHALAB_RESEARCH_CANCEL_TOOLS": "1", "SYNTHETIC_CANCEL_URL": origin}, LEGACY_TOOLS, True),
            (environment("https://example.invalid"), LEGACY_TOOLS, True),
            (environment(origin + "/admin"), LEGACY_TOOLS, True),
            (environment(origin, token="not-a-grant"), LEGACY_TOOLS, True),
        ):
            with self.subTest(settings=sorted(settings)), TemporaryFile() as diagnostics:
                async with client(settings, diagnostics) as session:
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(tools.keys(), wanted)
                    if "cancel_run" in tools:
                        tool = tools["cancel_run"]
                        self.assertFalse(tool.annotations.readOnlyHint)
                        self.assertTrue(tool.annotations.destructiveHint)
                        self.assertTrue(tool.annotations.idempotentHint)
                        self.assertFalse(tool.annotations.openWorldHint)
                        self.assertFalse(tool.inputSchema["additionalProperties"])
                        self.assertEqual(set(tool.inputSchema["required"]), set(REQUEST))
                diagnostics.seek(0)
                output = diagnostics.read()
                self.assertEqual(bool(output), diagnostic)
                self.assertNotIn(TOKEN.encode(), output)
                self.assertNotIn(RUN_TOKEN.encode(), output)

    async def test_bound_request_uses_only_cancel_credential_and_returns_never_started(self):
        def respond(request):
            attempt = request["body"]["expected_attempt"]
            return 200, cancellation_receipt(**(
                {"previous_status": "queued", "expected_attempt": attempt, "attempt": attempt} if attempt else {}
            ))

        with mock_service(respond) as (origin, requests), TemporaryFile() as diagnostics:
            settings = {**environment(origin), "SYNTHETIC_RUN_URL": origin, "SYNTHETIC_RUN_TOKEN": RUN_TOKEN}
            async with client(settings, diagnostics) as session:
                first = await session.call_tool("cancel_run", REQUEST)
                repeated = await session.call_tool("cancel_run", REQUEST)
                queued = await session.call_tool("cancel_run", {**REQUEST, "expected_attempt": 1})
                for result in (first, repeated, queued):
                    self.assertFalse(result.isError, result)
                    self.assertIs(result.structuredContent["request_accepted"], True)
                    self.assertIs(result.structuredContent["run_terminal"], True)
                    self.assertIs(result.structuredContent["execution_terminated"], False)
                    self.assertEqual(result.structuredContent["execution_state"], "never_started")
                    self.assertEqual(result.structuredContent["work_units"], 0)
                    self.assertIs(result.structuredContent["research_validated"], False)
                    self.assertIs(result.structuredContent["deployment_permitted"], False)
                self.assertEqual(first.structuredContent, repeated.structuredContent)
                self.assertIsNone(first.structuredContent["attempt"])
                self.assertEqual(queued.structuredContent["attempt"], 1)
            self.assertEqual(len(requests), 3)
            for request in requests:
                self.assertEqual(request["path"], f"{ENDPOINT}/{RUN_ID}/cancel")
                self.assertEqual(set(request["body"]), {"definition_sha256", "expected_attempt"})
                self.assertTrue(request["cancel_credential"])
                self.assertIsNone(request["origin"])
                self.assertIsNone(request["owner"])

    async def test_invalid_arguments_do_not_reach_the_service(self):
        variants = [
            {**REQUEST, "owner": "forged"}, {**REQUEST, "token": TOKEN},
            {**REQUEST, "run_id": RUN_ID + "/approve"}, {**REQUEST, "definition_sha256": "D" * 64},
            {**REQUEST, "expected_attempt": True}, {**REQUEST, "expected_attempt": "0"},
            {**REQUEST, "expected_attempt": -1}, {**REQUEST, "expected_attempt": 31},
            {name: value for name, value in REQUEST.items() if name != "expected_attempt"},
        ]
        with mock_service(lambda _: (200, cancellation_receipt())) as (origin, requests), TemporaryFile() as diagnostics:
            async with client(environment(origin), diagnostics) as session:
                for arguments in variants:
                    self.assert_clean_error(await session.call_tool("cancel_run", arguments))
            self.assertEqual(requests, [])

    async def test_receipt_binding_hash_and_execution_claims_fail_closed(self):
        responses = [
            cancellation_receipt(run_id="b" * 32), cancellation_receipt(definition_sha256="e" * 64),
            cancellation_receipt(expected_attempt=1), cancellation_receipt(attempt=1),
            cancellation_receipt(previous_status="running"), cancellation_receipt(execution_state="interrupted"),
            cancellation_receipt(previous_status="queued"), cancellation_receipt(request_accepted=False),
            cancellation_receipt(execution_terminated=True), cancellation_receipt(synthetic_only=False),
            cancellation_receipt(research_validated=True), cancellation_receipt(deployment_permitted=True),
            cancellation_receipt(schema_version=True), cancellation_receipt(request_accepted=1),
            cancellation_receipt(work_units=False), cancellation_receipt(expected_attempt=False),
            cancellation_receipt(extra="unapproved data"), cancellation_receipt(owner=TOKEN),
            {**cancellation_receipt(), "cancellation_sha256": "0" * 64},
            cancellation_receipt(run_terminal=False),
        ]
        with mock_service(lambda _: (200, responses.pop(0))) as (origin, requests), TemporaryFile() as diagnostics:
            async with client(environment(origin), diagnostics) as session:
                for _ in range(len(responses)):
                    self.assert_clean_error(await session.call_tool("cancel_run", REQUEST))
            self.assertEqual(len(requests), 20)

    async def test_http_errors_never_claim_acceptance_or_echo_response_details(self):
        statuses = [400, 401, 403, 404, 409, 429, 503, 500, 302]
        with mock_service(lambda _: (statuses.pop(0), {"error": TOKEN, "private": "do-not-echo"})) as (origin, requests), TemporaryFile() as diagnostics:
            async with client(environment(origin), diagnostics) as session:
                for _ in range(len(statuses)):
                    result = await session.call_tool("cancel_run", REQUEST)
                    self.assert_clean_error(result)
                    self.assertNotIn("do-not-echo", result.model_dump_json())
            self.assertEqual(len(requests), 9)

    async def test_real_v2_dedicated_grant_cancels_only_unstarted_work(self):
        with temporary_service() as service, TemporaryFile() as diagnostics:
            port = service["port"]
            origin = f"http://127.0.0.1:{port}"
            grant, agent = service["cancel"], service["agent"]
            self.assertEqual(grant["owner"], OWNER)
            self.assertEqual(agent["owner"], OWNER)
            self.assertEqual(len({grant["token"], agent["token"], service["workspace_token"]}), 3)
            self.assertEqual(stat.S_IMODE(service["research"].stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((service["research"] / "research-cancel-grant.json").stat().st_mode), 0o600)
            marker = json.loads((service["research"] / "research-run-format.json").read_text())
            self.assertEqual(marker["format"], "alphalab-synthetic-research-runs-v2")

            def call(token, method, path, payload=None, owner=None):
                return http_call(port, token, method, path, payload, owner)

            def submit(key, owner=OWNER):
                status, run = call(service["workspace_token"], "POST", ENDPOINT, {
                    "idempotency_key": key, "question": "SYNTHETIC ONLY: cancellation boundary check.",
                    "fixture": "pit_ic_v1", "budget_units": 1,
                }, owner)
                self.assertEqual(status, 201)
                return run

            def arguments(run):
                return {"run_id": run["run_id"], "definition_sha256": run["definition_sha256"],
                        "expected_attempt": run["attempt_number"]}

            def read(run):
                status, result = call(agent["token"], "GET", f"{ENDPOINT}/{run['run_id']}")
                self.assertEqual(status, 200)
                return result

            pending = submit("cancel-pending")
            path = f"{ENDPOINT}/{pending['run_id']}"
            body = {"definition_sha256": pending["definition_sha256"], "expected_attempt": 0}
            for credential, owner in ((agent["token"], None), (service["workspace_token"], OWNER)):
                self.assertEqual(call(credential, "POST", path + "/cancel", body, owner)[0], 403)
            self.assertEqual(read(pending)["status"], "awaiting_approval")
            for method, endpoint, payload in (
                ("GET", path, None), ("POST", ENDPOINT, {}),
                ("POST", path + "/approve", {"definition_sha256": pending["definition_sha256"]}),
            ):
                self.assertEqual(call(grant["token"], method, endpoint, payload)[0], 403)
            self.assertEqual(call(grant["token"], "POST", path + "/cancel", body, OWNER)[0], 403)

            settings = {**environment(origin, grant["token"]), "SYNTHETIC_RUN_URL": origin,
                        "SYNTHETIC_RUN_TOKEN": agent["token"]}
            async with client(settings, diagnostics) as session:
                invalid = await session.call_tool("cancel_run", {**arguments(pending), "definition_sha256": "0" * 64})
                self.assert_clean_error(invalid, (grant["token"], agent["token"]))
                stale = await session.call_tool("cancel_run", {**arguments(pending), "expected_attempt": 1})
                self.assert_clean_error(stale, (grant["token"], agent["token"]))
                self.assertEqual(read(pending)["status"], "awaiting_approval")
                first = await session.call_tool("cancel_run", arguments(pending))
                repeated = await session.call_tool("cancel_run", arguments(pending))
                self.assertFalse(first.isError, first)
                self.assertEqual(first.structuredContent, repeated.structuredContent)
                self.assertEqual(first.structuredContent["previous_status"], "awaiting_approval")
                self.assertIs(first.structuredContent["run_terminal"], True)
                self.assertIs(first.structuredContent["execution_terminated"], False)
                self.assertEqual(first.structuredContent["execution_state"], "never_started")
                status_read = await session.call_tool("get_run_status", {"run_id": pending["run_id"]})
                self.assertFalse(status_read.isError, status_read)
                self.assertEqual(status_read.structuredContent["status"], "cancelled")
                self.assertEqual(status_read.structuredContent["budget"]["spent_units"], 0)
                self.assertEqual(status_read.structuredContent["cancellation"]["sha256"], first.structuredContent["cancellation_sha256"])
                foreign = submit("foreign-pending", "cancel-sdk-other-owner")
                self.assert_clean_error(await session.call_tool("cancel_run", arguments(foreign)), (grant["token"], agent["token"]))

                running = submit("cancel-running-refused")
                running_path = f"{ENDPOINT}/{running['run_id']}"
                self.assertEqual(call(service["workspace_token"], "POST", running_path + "/approve",
                                      {"definition_sha256": running["definition_sha256"]}, OWNER)[0], 200)
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    running = read(running)
                    if running["status"] == "running" and service["started"].exists() and service["started"].stat().st_size:
                        break
                    await asyncio.sleep(0.025)
                self.assertEqual(running["status"], "running")
                self.assertTrue(service["started"].exists())
                self.assert_clean_error(await session.call_tool("cancel_run", arguments(running)), (grant["token"], agent["token"]))
                self.assertEqual(read(running)["status"], "running")
                os.kill(int(service["started"].read_text().strip()), 0)

                queued = submit("cancel-queued")
                queued_path = f"{ENDPOINT}/{queued['run_id']}"
                status, queued = call(service["workspace_token"], "POST", queued_path + "/approve",
                                      {"definition_sha256": queued["definition_sha256"]}, OWNER)
                self.assertEqual(status, 200)
                self.assertEqual(queued["status"], "queued")
                stale = await session.call_tool("cancel_run", {**arguments(queued), "expected_attempt": 0})
                self.assert_clean_error(stale, (grant["token"], agent["token"]))
                self.assertEqual(read(queued)["status"], "queued")
                cancelled = await session.call_tool("cancel_run", arguments(queued))
                self.assertFalse(cancelled.isError, cancelled)
                repeated_queued = await session.call_tool("cancel_run", arguments(queued))
                self.assertFalse(repeated_queued.isError, repeated_queued)
                self.assertEqual(cancelled.structuredContent, repeated_queued.structuredContent)
                self.assertEqual(cancelled.structuredContent["previous_status"], "queued")
                self.assertIs(cancelled.structuredContent["run_terminal"], True)
                self.assertIs(cancelled.structuredContent["execution_terminated"], False)
                self.assertEqual(cancelled.structuredContent["execution_state"], "never_started")
                cancelled_status = await session.call_tool("get_run_status", {"run_id": queued["run_id"]})
                self.assertFalse(cancelled_status.isError, cancelled_status)
                saved = cancelled_status.structuredContent
                self.assertEqual(saved["status"], "cancelled")
                self.assertEqual(saved["budget"]["reserved_units"], 0)
                self.assertEqual(saved["budget"]["spent_units"], 0)
                self.assertIsNone(saved["result"])
                self.assertEqual(saved["attempts"][0]["status"], "cancelled")
                self.assertIsNone(saved["attempts"][0]["started_at"])
                self.assertEqual(saved["attempts"][0]["manifest"]["error"], "owner_cancelled")
                self.assertEqual(read(running)["budget"]["spent_units"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
