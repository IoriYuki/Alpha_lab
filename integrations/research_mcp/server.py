"""Local stdio MCP adapter for AlphaLab's two fixed synthetic research commands."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import signal
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, BinaryIO

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import Settings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "examples" / "research"
MAX_QUERY_BYTES = 65_536
MAX_INPUT_BYTES = 512 * 1024
MAX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_STDERR_BYTES = 4096
COMMAND_TIMEOUT = 30
MAX_CONCURRENT_CALLS = 2
READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

QueryJson = Annotated[
    str, Field(min_length=1, max_length=MAX_QUERY_BYTES, description="Original query JSON text.")
]
SourceJson = Annotated[
    str, Field(min_length=1, max_length=MAX_INPUT_BYTES, description="Original source JSON text.")
]


class PitIcInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query_json: QueryJson
    roster_json: SourceJson
    scores_json: SourceJson
    prices_json: SourceJson


class PortfolioInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query_json: QueryJson
    rosters_json: Annotated[
        list[SourceJson],
        Field(min_length=1, max_length=8, description="One original roster JSON per decision, in order."),
    ]
    scores_json: SourceJson
    quotes_json: SourceJson


class ReplayError(Exception):
    """A bounded input or execution error suitable for the MCP client."""


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


class ResearchServer(FastMCP):
    def __init__(self) -> None:
        # Resolve the SDK's lifespan annotation before pydantic-settings reads settings.
        Settings.model_rebuild()
        super().__init__(
            "alphalab-research",
            instructions="Run fixed AlphaLab synthetic replays. Omit input to run the bundled fixture.",
            log_level="ERROR",
        )
        self.calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        data = arguments.get("input")
        if arguments.keys() - {"input"} or (data is not None and not isinstance(data, dict)):
            return tool_error("Supply only the optional input object or null.")
        if self.calls.locked():
            return tool_error("Both replay slots are busy. Retry after a call completes.")
        async with self.calls:
            try:
                return await super().call_tool(name, arguments)
            except ToolError:
                return tool_error("Invalid tool input. Supply all required JSON text fields and no extra fields.")


def load_documents(
    supplied: tuple[str, ...] | None,
    fixture: str,
    fixture_files: tuple[str, ...],
) -> list[bytes]:
    documents = []
    total = 0
    for index, file_name in enumerate(fixture_files if supplied is None else supplied):
        limit = MAX_QUERY_BYTES if index == 0 else MAX_INPUT_BYTES - total
        if supplied is None:
            with (FIXTURES / fixture / file_name).open("rb") as source:
                raw = source.read(limit + 1)
        else:
            try:
                raw = file_name.encode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise ReplayError("Source JSON text must encode as UTF-8.") from exc
        if len(raw) > limit:
            if index == 0:
                raise ReplayError("The original query exceeds 65,536 UTF-8 bytes.")
            raise ReplayError("The original JSON documents exceed 512 KiB in total.")
        total += len(raw)
        documents.append(raw)
    return documents


def write_document(path: Path, data: bytes) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(data)


async def read_limited(stream: asyncio.StreamReader, limit: int) -> bytes:
    data = bytearray()
    while chunk := await stream.read(16 * 1024):
        if len(data) + len(chunk) > limit:
            raise ReplayError("Rust diagnostic or receipt exceeded the output limit.")
        data.extend(chunk)
    return bytes(data)


async def drain(stream: asyncio.StreamReader) -> None:
    while await stream.read(16 * 1024):
        pass


async def run_process(
    args: list[str], work: Path, query: BinaryIO
) -> tuple[int, bytes, bytes]:
    child = await asyncio.create_subprocess_exec(
        *args,
        cwd=work,
        stdin=query,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", os.defpath)},
        start_new_session=True,
    )
    assert child.stdout is not None and child.stderr is not None
    readers = (
        asyncio.create_task(read_limited(child.stdout, MAX_STDOUT_BYTES)),
        asyncio.create_task(read_limited(child.stderr, MAX_STDERR_BYTES)),
    )
    completed = False
    try:
        async with asyncio.timeout(COMMAND_TIMEOUT):
            stdout, stderr = await asyncio.gather(*readers)
            code = await child.wait()
            completed = True
            return code, stdout, stderr
    except TimeoutError as exc:
        raise ReplayError("Rust command exceeded the 30-second timeout.") from exc
    finally:
        if not completed:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            with suppress(TimeoutError):
                async with asyncio.timeout(2):
                    await asyncio.gather(drain(child.stdout), drain(child.stderr), child.wait())


def rust_error(code: int, stderr: bytes) -> ReplayError:
    detail = stderr.decode("utf-8", errors="replace").strip()
    try:
        diagnostic = json.loads(detail)
    except ValueError:
        diagnostic = None
    if isinstance(diagnostic, dict) and isinstance(diagnostic.get("error"), str):
        detail = diagnostic["error"]
    first_line = detail.partition("\n")[0]
    summary = "".join(char for char in first_line if char.isprintable())[:240].strip()
    return ReplayError(f"Rust command failed (exit {code})." + (f" {summary}" if summary else ""))


def finite_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("nonfinite JSON number")
    return number


async def replay(
    binary: Path,
    name: str,
    fixture: str,
    fixture_files: tuple[str, ...],
    supplied: tuple[str, ...] | None,
    observations: str,
) -> CallToolResult:
    try:
        query, *rosters, scores, snapshot = load_documents(supplied, fixture, fixture_files)
        with TemporaryDirectory(prefix="alphalab-research-mcp-") as directory:
            work = Path(directory)
            args = [str(binary), "--state", str(work / "unused-state"), name]
            query_path = work / "query.json"
            write_document(query_path, query)
            for index, roster in enumerate(rosters, 1):
                path = work / f"roster-{index}.json"
                write_document(path, roster)
                args.extend(["--roster", str(path)])
            for flag, raw in (("scores", scores), (observations, snapshot)):
                path = work / f"{flag}.json"
                write_document(path, raw)
                args.extend([f"--{flag}", str(path)])
            with query_path.open("rb") as stdin:
                code, stdout, stderr = await run_process(args, work, stdin)
        if code != 0:
            raise rust_error(code, stderr)
        try:
            receipt_text = stdout.decode("utf-8")
            receipt = json.loads(receipt_text, parse_float=finite_number, parse_constant=finite_number)
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise ReplayError("Rust command returned an invalid JSON receipt.") from exc
        if (
            not isinstance(receipt, dict)
            or receipt.get("scope") != f"synthetic_{name.removeprefix('research-').replace('-', '_')}"
            or receipt.get("status") not in ("computed", "blocked")
            or receipt.get("synthetic_only") is not True
            or receipt.get("research_validated") is not False
            or receipt.get("deployment_permitted") is not False
        ):
            raise ReplayError("Rust command returned an unexpected synthetic receipt.")
        return CallToolResult(
            content=[TextContent(type="text", text=receipt_text.strip())],
            structuredContent=receipt,
        )
    except ReplayError as exc:
        return tool_error(str(exc))
    except OSError:
        return tool_error("Could not read the bundled fixture, prepare scratch files, or start the configured Rust binary.")


def build_server(binary: Path) -> ResearchServer:
    server = ResearchServer()

    @server.tool(annotations=READ_ONLY)
    async def research_pit_ic(input: PitIcInput | None = None) -> CallToolResult:
        """Compute PIT IC on a synthetic roster, scores and total-return prices."""
        supplied = (
            (input.query_json, input.roster_json, input.scores_json, input.prices_json)
            if input is not None else None
        )
        return await replay(
            binary, "research-pit-ic", "pit-ic",
            ("query.synthetic.json", "roster.synthetic.json", "scores.synthetic.json", "prices.synthetic.json"),
            supplied, "prices",
        )

    @server.tool(annotations=READ_ONLY)
    async def research_portfolio_replay(input: PortfolioInput | None = None) -> CallToolResult:
        """Replay a fixed-lot synthetic portfolio using dated rosters, scores and quotes."""
        supplied = (
            (input.query_json, *input.rosters_json, input.scores_json, input.quotes_json)
            if input is not None else None
        )
        return await replay(
            binary, "research-portfolio-replay", "portfolio",
            (
                "query.synthetic.json", "roster1.synthetic.json", "roster2.synthetic.json",
                "roster3.synthetic.json", "scores.synthetic.json", "quotes.synthetic.json",
            ),
            supplied, "quotes",
        )

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary",
        type=Path,
        default=ROOT / "target" / "release" / "alpha-lab",
        help="Host path to the trusted AlphaLab release binary.",
    )
    args = parser.parse_args()
    binary = args.binary.expanduser().resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error("AlphaLab executable is unavailable. Build with cargo build --release --locked or set --binary.")
    build_server(binary).run(transport="stdio")


if __name__ == "__main__":
    main()
