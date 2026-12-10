"""Call both bundled synthetic examples through a local Codex App Server, without a model turn."""

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"research_pit_ic", "research_portfolio_replay"}
CATALOG_TOOLS = {"search_factors", "get_factor", "get_replay_evidence"}


async def verify(profile, project, catalog_fixture, run_key, audit_fixture, baseline, history_fixture):
    env = {"CODEX_HOME": str(profile), "PATH": os.environ["PATH"]}
    if catalog_fixture:
        for name in ("CATALOG_URL", "CATALOG_READER_TOKEN"):
            env[name] = os.environ[name]
    if run_key or history_fixture:
        for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN"):
            env[name] = os.environ[name]
    if audit_fixture:
        for name in ("RESEARCH_AUDIT_URL", "RESEARCH_AUDITOR_TOKEN"):
            env[name] = os.environ[name]
    if baseline:
        env["ALPHALAB_BASELINE_TOOLS"] = "1"
    if history_fixture:
        env["ALPHALAB_RESEARCH_HISTORY_TOOLS"] = "1"
    process = await asyncio.create_subprocess_exec(
        "codex", "app-server", "--listen", "stdio://",
        cwd=project, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
    )
    request_id = 0

    async def send(frame):
        process.stdin.write(json.dumps(frame).encode() + b"\n")
        await process.stdin.drain()

    async def request(method, params):
        nonlocal request_id
        request_id += 1
        await send({"id": request_id, "method": method, "params": params})
        async with asyncio.timeout(50):
            while line := await process.stdout.readline():
                frame = json.loads(line)
                if "method" in frame:
                    if "id" in frame:
                        raise RuntimeError(f"Unexpected server request: {frame['method']}")
                    continue
                if frame.get("id") == request_id:
                    if "error" in frame:
                        raise RuntimeError(f"{method}: {frame['error']}")
                    return frame["result"]
        raise RuntimeError(f"App Server closed the pipe during {method}")

    try:
        await request("initialize", {
            "clientInfo": {"name": "alphalab_mcp_smoke", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        await send({"method": "initialized"})
        started = await request("thread/start", {
            "cwd": str(project), "ephemeral": True, "approvalPolicy": "never",
            "sandbox": "read-only", "modelProvider": "fixture",
        })
        thread = started["thread"]["id"]
        inventory = await request("mcpServerStatus/list", {"threadId": thread, "serverName": "alphalab"})
        servers = [s for s in inventory["data"] if s["name"] == "alphalab"]
        expected = TOOLS | (CATALOG_TOOLS if catalog_fixture else set())
        if run_key or history_fixture:
            expected = expected | {"submit_research", "get_run_status"}
        if history_fixture:
            expected |= {"search_research", "compare_factors", "search_factor_history"}
        if audit_fixture:
            expected |= {"get_audit_evidence", "verify_research_attempt"}
        if baseline:
            expected |= {"compare_upstream_fixture"}
        if len(servers) != 1 or set(servers[0]["tools"]) != expected:
            raise RuntimeError(f"Unexpected AlphaLab inventory: {[(s['name'], list(s['tools']), s.get('toolsError')) for s in servers]}")

        async def call(tool, arguments):
            response = await request("mcpServer/tool/call", {
                "threadId": thread, "server": "alphalab", "tool": tool, "arguments": arguments,
            })
            if response.get("isError"):
                raise RuntimeError(f"{tool} returned an MCP error")
            return response["structuredContent"]

        receipts = {}
        for tool in sorted(TOOLS):
            receipt = await call(tool, {})
            assert receipt["status"] == "computed" and receipt["synthetic_only"] is True
            assert receipt["research_validated"] is False and receipt["deployment_permitted"] is False
            receipts[tool] = receipt
        calc = receipts["research_pit_ic"]["calculation"]
        assert calc["observation_count"] == 3
        assert math.isclose(calc["periods"][0]["pearson_ic"], math.sqrt(12 / 13))
        assert calc["periods"][0]["rank_ic"] == 1
        result = receipts["research_portfolio_replay"]["result"]
        assert result["ending_cash_minor"] == 2070 and math.isclose(result["max_drawdown"], 0.105)
        if catalog_fixture:
            keyword, day = catalog_fixture
            search = await call("search_factors", {"keyword": keyword})
            ref = search["items"][0]["factor_ref"]
            factor = await call("get_factor", {"factor_ref": ref})
            replay = await call("get_replay_evidence", {"factor_ref": ref, "day": day})
            assert search["catalog_id"] == factor["catalog_id"] == replay["catalog_id"]
            assert factor["factor"]["factor_ref"] == ref
            assert replay["evidence"]["factor_ref"] == ref and replay["evidence"]["day"] == day
        run_summary = {}
        if run_key:
            submitted = await call("submit_research", {
                "idempotency_key": run_key, "question": "Recover the synthetic portfolio calculation.",
                "fixture": "portfolio_v1", "budget_units": 1,
            })
            saved = await call("get_run_status", {"run_id": submitted["run_id"]})
            assert saved["run_id"] == submitted["run_id"]
            assert saved["definition_sha256"] == submitted["definition_sha256"]
            assert saved["research_validated"] is False and saved["deployment_permitted"] is False
            run_summary = {k: saved[k] for k in ("run_id", "definition_sha256", "status", "budget")}
        audit_summary = {}
        if audit_fixture:
            review_id, definition, manifest = audit_fixture
            before = await call("get_audit_evidence", {"review_id": review_id})
            assert before["review_id"] == review_id and before["definition_sha256"] == definition
            assert before["manifest_sha256"] == manifest
            params = {"review_id": review_id, "definition_sha256": definition, "manifest_sha256": manifest}
            certified = await call("verify_research_attempt", params)
            latest = await call("get_audit_evidence", {"review_id": review_id})
            assert latest["verification_sha256"] == certified["verification_sha256"]
            assert latest["author_principal"] != latest["reviewer_principal"]
            assert certified["research_validated"] is False and certified["deployment_permitted"] is False
            audit_summary = {"audit_verdict": certified["verdict"], "review_status": latest["status"]}
        if baseline:
            compared = await call("compare_upstream_fixture", {})
            assert compared["status"] == "matched" and compared["research_validated"] is False
            audit_summary["component_comparison"] = compared["status"]
        if history_fixture:
            question, run_a, run_b, blocked_run = history_fixture
            found = await call("search_research", {"query": question})
            assert {run_a, run_b}.issubset({row["run_id"] for row in found["matches"]})
            left = {"run_id": run_a, "attempt": 1}
            comparisons = []
            for right_id, expected_status in ((run_b, "comparable"), (blocked_run, "not_comparable")):
                pair = await call("compare_factors", {"left": left, "right": {"run_id": right_id, "attempt": 1}})
                assert pair["status"] == expected_status
                assert pair["research_validated"] is False and pair["deployment_permitted"] is False
                comparisons.append(pair["status"])
            run_summary["history"] = {"matches": len(found["matches"]), "comparisons": comparisons}
            anchor = {"run_id": run_a}
            exact = await call("search_factor_history", {"anchor": anchor})
            across = await call("search_factor_history", {"anchor": anchor, "match_on": "factor"})
            assert {run_a, run_b}.issubset({row["run_id"] for row in exact["matches"]})
            assert all(row["same_data_version"] for row in exact["matches"])
            assert across["identity"] == exact["identity"] and across["matching"]["automatic_reuse"] is False
            run_summary["factor_history"] = {
                "exact_attempts": len(exact["matches"]), "source_field_attempts": len(across["matches"]),
                "different_data_versions_seen": any(not row["same_data_version"] for row in across["matches"]),
                "factor_sha256": exact["identity"]["factor_sha256"],
                "data_version_sha256": exact["identity"]["data_version"]["sha256"],
            }
        print(json.dumps({"tools": sorted(expected), **run_summary, **audit_summary, "pearson_ic": calc["periods"][0]["pearson_ic"],
                          "ending_cash_minor": result["ending_cash_minor"], "max_drawdown": result["max_drawdown"]}))
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-fixture", nargs=2, metavar=("KEYWORD", "DAY"),
                        help="Also query an explicitly configured local synthetic catalog")
    parser.add_argument("--run-fixture", metavar="IDEMPOTENCY_KEY", help="Submit/read a synthetic run in the configured isolated service")
    parser.add_argument("--audit-fixture", nargs=3, metavar=("REVIEW_ID","DEFINITION_SHA","MANIFEST_SHA"),
                        help="Review a preassigned local synthetic attempt through the dedicated reviewer grant")
    parser.add_argument("--baseline", action="store_true", help="Check the pinned offline GitHub component comparison")
    parser.add_argument("--history-fixture", nargs=4, metavar=("QUERY", "RUN_A", "RUN_B", "BLOCKED_RUN"),
                        help="Search pre-existing history and compare two matched-scope attempts and a blocked attempt")
    args = parser.parse_args()
    registration = tomllib.loads((ROOT / ".codex/config.toml").read_text())["mcp_servers"]["alphalab"]
    with tempfile.TemporaryDirectory(prefix="alphalab-codex-mcp-") as tmp:
        profile, project = Path(tmp) / "profile", Path(tmp) / "project"
        profile.mkdir()
        project.mkdir()
        (project / "integrations").symlink_to(ROOT / "integrations", target_is_directory=True)
        # Use the exact checked-in MCP registration, isolated from user auth and other servers.
        config = [
            'model_provider = "fixture"', 'model = "fixture"',
            '[model_providers.fixture]', 'name = "Unused local fixture"',
            'base_url = "http://127.0.0.1:9/v1"', 'wire_api = "responses"',
            '[mcp_servers.alphalab]',
        ]
        config += [f"{k} = {json.dumps(v)}" for k, v in registration.items()]
        (profile / "config.toml").write_text("\n".join(config) + "\n")
        asyncio.run(verify(profile, project, args.catalog_fixture, args.run_fixture, args.audit_fixture,
                           args.baseline, args.history_fixture))


if __name__ == "__main__":
    main()
