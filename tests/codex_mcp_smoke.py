"""Call both bundled synthetic examples through a local Codex App Server, without a model turn."""

import asyncio
import json
import math
import os
from pathlib import Path
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"research_pit_ic", "research_portfolio_replay"}


async def verify(profile, project):
    process = await asyncio.create_subprocess_exec(
        "codex", "app-server", "--listen", "stdio://",
        cwd=project, env={"CODEX_HOME": str(profile), "PATH": os.environ["PATH"]},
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
        if len(servers) != 1 or set(servers[0]["tools"]) != TOOLS:
            raise RuntimeError(f"Unexpected AlphaLab inventory: {[(s['name'], list(s['tools']), s.get('toolsError')) for s in servers]}")
        receipts = {}
        for tool in sorted(TOOLS):
            response = await request("mcpServer/tool/call", {
                "threadId": thread, "server": "alphalab", "tool": tool, "arguments": {},
            })
            if response.get("isError"):
                raise RuntimeError(f"{tool} failed: {response['content']}")
            receipt = response["structuredContent"]
            assert receipt["status"] == "computed" and receipt["synthetic_only"] is True
            assert receipt["research_validated"] is False and receipt["deployment_permitted"] is False
            receipts[tool] = receipt
        calc = receipts["research_pit_ic"]["calculation"]
        assert calc["observation_count"] == 3
        assert math.isclose(calc["periods"][0]["pearson_ic"], math.sqrt(12 / 13))
        assert calc["periods"][0]["rank_ic"] == 1
        result = receipts["research_portfolio_replay"]["result"]
        assert result["ending_cash_minor"] == 2070 and math.isclose(result["max_drawdown"], 0.105)
        print(json.dumps({"tools": sorted(TOOLS), "pearson_ic": calc["periods"][0]["pearson_ic"],
                          "ending_cash_minor": result["ending_cash_minor"], "max_drawdown": result["max_drawdown"]}))
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()


def main():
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
        asyncio.run(verify(profile, project))


if __name__ == "__main__":
    main()
