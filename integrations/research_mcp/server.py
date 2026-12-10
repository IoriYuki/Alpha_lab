"""Local stdio MCP adapter for fixed research replays and an optional factor catalog."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import math
import os
import re
import signal
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, BinaryIO, Literal

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import Settings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "examples" / "research"
MAX_QUERY_BYTES = 65_536
MAX_INPUT_BYTES = 512 * 1024
MAX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_STDERR_BYTES = 4096
COMMAND_TIMEOUT = 30
MAX_CONCURRENT_CALLS = 2
CATALOG_TIMEOUT = 5
MAX_CATALOG_BYTES = 512 * 1024
CATALOG_FIELDS = {
    "search_factors": {"keyword", "limit", "cursor"},
    "get_factor": {"factor_ref"},
    "get_replay_evidence": {"factor_ref", "day"},
}
CATALOG_HTTP_ERRORS = {
    400: "Factor catalog rejected the query.",
    401: "Factor catalog rejected the configured reader.",
    403: "Factor catalog rejected the configured reader.",
    404: "Factor catalog record not_found.",
    409: "Factor catalog version conflict. Check the factor reference and the stored replay version.",
    429: "Factor catalog rate limit exceeded.",
    503: "Factor catalog reader is unavailable.",
}
LOOPBACK_ORIGIN = re.compile(
    r"https?://(?P<host>127(?:\.[0-9]{1,3}){3}|\[::1\])(?::(?P<port>[0-9]{1,5}))?"
)
BEARER_TOKEN = re.compile(r"[!-~]{32,512}")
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
CatalogKeyword = Annotated[str, Strict(), Field(max_length=80)]
CatalogLimit = Annotated[int, Strict(), Field(ge=1, le=25)]
CatalogCursor = Annotated[str, Strict(), Field(max_length=512)]
FactorRef = Annotated[str, Strict(), Field(min_length=1, max_length=256)]
CatalogDay = Annotated[str, Strict(), Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
CatalogResultRef = Annotated[
    str, Field(max_length=256, pattern=r"^fc1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}$")
]
CatalogResultCursor = Annotated[
    str, Field(max_length=512, pattern=r"^cc1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}$")
]
CatalogHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
CatalogId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
CatalogTimestamp = Annotated[str, Field(max_length=64)]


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


class CatalogProjection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FactorSummary(CatalogProjection):
    factor_ref: CatalogResultRef
    name: Annotated[str, Field(max_length=256)]
    definition_version: None
    revision_sha256: CatalogHash
    evidence_type: Literal["stored_factor_metadata"]
    created_at: CatalogTimestamp


class FactorParameters(CatalogProjection):
    percentile: Annotated[int, Field(ge=0, le=(1 << 53) - 1)]


class FactorSource(CatalogProjection):
    kind: Literal["isolated_catalog"]
    catalog_id: CatalogId


class FactorDetail(FactorSummary):
    definition: Annotated[str, Field(max_length=8000)]
    hypothesis: Annotated[str, Field(max_length=2000)]
    parameters: FactorParameters
    source: FactorSource
    missing_version_info: list[Literal["data_snapshot", "protocol", "authoritative_definition_version"]]


class EvidenceRow(CatalogProjection):
    label: Annotated[str, Field(max_length=256)] | None
    status: Literal["范围外", "缺证", "未触发", "触发"] | None
    reason: Annotated[str, Field(max_length=2000)] | None


class HistoricalScope(EvidenceRow):
    kind: Literal["unverified_historical_scope"]
    scope: Annotated[str, Field(max_length=256)] | None


class TeachingSample(CatalogProjection):
    kind: Literal["deterministic_teaching_sample"]
    ratio: float | None
    cutoff: float | None
    rows: Annotated[list[EvidenceRow], Field(max_length=25)]


class EvidenceProfits(CatalogProjection):
    gross_return: None
    net_return: None
    pnl: None
    reason: Literal["no_backtest_profit_evidence"]


class EvidenceLineage(CatalogProjection):
    factor_revision_sha256: CatalogHash
    stored_result_sha256: CatalogHash
    record_date_match: Literal[True] | None
    definition_match: Literal[True] | None
    research_version_verified: Literal[False]
    missing_fields: list[Literal[
        "data_snapshot", "protocol", "authoritative_research_version", "record_date", "record_definition"
    ]]


class ReplayEvidence(CatalogProjection):
    factor_ref: CatalogResultRef
    day: CatalogDay
    evidence_type: Literal["stored_replay_evidence"]
    real: HistoricalScope
    teaching: TeachingSample
    source_revision: Annotated[str, Field(max_length=256)] | None
    definition: Annotated[str, Field(max_length=8000)] | None
    created_at: CatalogTimestamp
    version_lineage: EvidenceLineage
    profits: EvidenceProfits
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class CatalogReceipt(CatalogProjection):
    schema_version: Literal[1]
    catalog_id: CatalogId


class SearchReceipt(CatalogReceipt):
    items: Annotated[list[FactorSummary], Field(max_length=25)]
    next_cursor: CatalogResultCursor | None


class FactorReceipt(CatalogReceipt):
    factor: FactorDetail


class EvidenceReceipt(CatalogReceipt):
    evidence: ReplayEvidence


class ReplayError(Exception):
    """A bounded input or execution error suitable for the MCP client."""


class CatalogError(Exception):
    """A static catalog diagnostic suitable for the MCP client."""


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


class ResearchServer(FastMCP):
    def __init__(self, catalog_enabled: bool = False) -> None:
        # Resolve the SDK's lifespan annotation before pydantic-settings reads settings.
        Settings.model_rebuild()
        instructions = "Run fixed AlphaLab synthetic replays. Omit input to run the bundled fixture."
        if catalog_enabled:
            instructions += " Read definitions and stored replay evidence from the configured factor catalog."
        super().__init__(
            "alphalab-research",
            instructions=instructions,
            log_level="ERROR",
        )
        self.calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        self.catalog_enabled = catalog_enabled

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        catalog_fields = CATALOG_FIELDS.get(name) if self.catalog_enabled else None
        if catalog_fields is not None:
            if arguments.keys() - catalog_fields:
                return tool_error("Supply only the declared factor catalog arguments.")
        else:
            data = arguments.get("input")
            if arguments.keys() - {"input"} or (data is not None and not isinstance(data, dict)):
                return tool_error("Supply only the optional input object or null.")
        if self.calls.locked():
            slots = "tool" if self.catalog_enabled else "replay"
            return tool_error(f"Both {slots} slots are busy. Retry after a call completes.")
        async with self.calls:
            try:
                return await super().call_tool(name, arguments)
            except ToolError:
                if catalog_fields is not None:
                    return tool_error("Invalid factor catalog arguments. Check the tool schema.")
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


def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON property")
    return fields


@dataclass(frozen=True)
class FactorCatalog:
    origin: str
    token: str = field(repr=False)

    @classmethod
    def from_environment(cls) -> FactorCatalog | None:
        origin = os.environ.get("CATALOG_URL")
        token = os.environ.get("CATALOG_READER_TOKEN")
        if origin is None and token is None:
            return None
        if origin is not None and len(origin) <= 64 and token is not None and len(token) <= 512:
            match = LOOPBACK_ORIGIN.fullmatch(origin)
            if match is not None and BEARER_TOKEN.fullmatch(token):
                try:
                    address = ipaddress.ip_address(match["host"].strip("[]"))
                    port = int(match["port"] or "80")
                except ValueError:
                    pass
                else:
                    if address.is_loopback and 1 <= port <= 65_535:
                        return cls(origin, token)
        raise CatalogError(
            "Factor catalog disabled. Set CATALOG_URL to a bare loopback origin "
            "and CATALOG_READER_TOKEN to a dedicated bearer token."
        )

    async def read(self, tool: str, parameters: dict[str, str | int]) -> CallToolResult:
        try:
            async with asyncio.timeout(CATALOG_TIMEOUT):
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                    async with client.stream(
                        "GET",
                        f"{self.origin}/api/factor-catalog",
                        params={"tool": tool, **parameters},
                        headers={
                            "Authorization": f"Bearer {self.token}",
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                        },
                    ) as response:
                        if response.status_code != 200:
                            raise CatalogError(CATALOG_HTTP_ERRORS.get(
                                response.status_code, "Factor catalog returned an unsuccessful response."
                            ))
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise CatalogError("Factor catalog returned an unsupported response encoding.")
                        data = bytearray()
                        async for chunk in response.aiter_raw():
                            if len(data) + len(chunk) > MAX_CATALOG_BYTES:
                                raise CatalogError("Factor catalog response exceeded 512 KiB.")
                            data.extend(chunk)
            try:
                text = data.decode("utf-8")
                receipt = json.loads(
                    text,
                    parse_float=finite_number,
                    parse_constant=finite_number,
                    object_pairs_hook=unique_fields,
                )
            except (UnicodeError, ValueError, RecursionError):
                raise CatalogError("Factor catalog returned an invalid JSON response.") from None
            if not valid_catalog_receipt(tool, parameters, receipt):
                raise CatalogError("Factor catalog returned an unexpected response schema.")
            if self.token in text or contains_token(receipt, self.token):
                raise CatalogError("Factor catalog returned an unexpected response schema.")
            return CallToolResult(
                content=[TextContent(type="text", text=text)],
                structuredContent=receipt,
            )
        except CatalogError as exc:
            return tool_error(str(exc))
        except (TimeoutError, httpx.TimeoutException):
            return tool_error("Factor catalog request timed out.")
        except (httpx.HTTPError, OSError, UnicodeError, ValueError):
            return tool_error("Factor catalog request failed.")


def contains_token(value: Any, token: str) -> bool:
    if isinstance(value, str):
        return token in value
    if isinstance(value, dict):
        return any(contains_token(item, token) for item in value.values())
    if isinstance(value, list):
        return any(contains_token(item, token) for item in value)
    return False


def valid_catalog_receipt(tool: str, parameters: dict[str, str | int], receipt: Any) -> bool:
    if not isinstance(receipt, dict) or type(receipt.get("schema_version")) is not int:
        return False
    try:
        if tool == "search_factors":
            search = SearchReceipt.model_validate(receipt)
            refs = {item.factor_ref for item in search.items}
            return len(search.items) == len(refs) <= int(parameters["limit"])
        if tool == "get_factor":
            detail = FactorReceipt.model_validate(receipt)
            return (
                detail.factor.factor_ref == parameters["factor_ref"]
                and detail.factor.source.catalog_id == detail.catalog_id
            )
        evidence = EvidenceReceipt.model_validate(receipt).evidence
        lineage = evidence.version_lineage
        missing_fields = {"data_snapshot", "protocol", "authoritative_research_version"}
        if lineage.record_date_match is None:
            missing_fields.add("record_date")
        if lineage.definition_match is None:
            missing_fields.add("record_definition")
        return (
            evidence.factor_ref == parameters["factor_ref"]
            and evidence.day == parameters["day"]
            and set(lineage.missing_fields) == missing_fields
            and receipt["evidence"]["research_validated"] is False
            and receipt["evidence"]["deployment_permitted"] is False
            and receipt["evidence"]["version_lineage"]["research_version_verified"] is False
        )
    except ValidationError:
        return False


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


def build_server(binary: Path, catalog: FactorCatalog | None = None) -> ResearchServer:
    server = ResearchServer(catalog_enabled=catalog is not None)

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

    if catalog is not None:
        @server.tool(annotations=READ_ONLY)
        async def search_factors(
            keyword: CatalogKeyword = "", limit: CatalogLimit = 10, cursor: CatalogCursor = ""
        ) -> CallToolResult:
            """Search the configured read-only factor catalog for stored definitions."""
            parameters: dict[str, str | int] = {"limit": limit}
            if keyword:
                parameters["keyword"] = keyword
            if cursor:
                parameters["cursor"] = cursor
            return await catalog.read("search_factors", parameters)

        @server.tool(annotations=READ_ONLY)
        async def get_factor(factor_ref: FactorRef) -> CallToolResult:
            """Read the stored factor definition for an opaque catalog reference."""
            return await catalog.read("get_factor", {"factor_ref": factor_ref})

        @server.tool(annotations=READ_ONLY)
        async def get_replay_evidence(factor_ref: FactorRef, day: CatalogDay) -> CallToolResult:
            """Read existing replay evidence for a factor and calendar day."""
            try:
                date.fromisoformat(day)
            except ValueError:
                return tool_error("Supply a valid calendar day in YYYY-MM-DD form.")
            return await catalog.read("get_replay_evidence", {"factor_ref": factor_ref, "day": day})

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
    try:
        catalog = FactorCatalog.from_environment()
    except CatalogError as exc:
        print(str(exc), file=sys.stderr)
        catalog = None
    build_server(binary, catalog).run(transport="stdio")


if __name__ == "__main__":
    main()
