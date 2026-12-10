"""Local stdio MCP adapter for fixed replays, catalog reads, and synthetic runs."""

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
import unicodedata
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, BinaryIO, Literal, Self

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
LOOPBACK_TIMEOUT = 5
MAX_LOOPBACK_BYTES = 512 * 1024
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
RUN_FIELDS = {
    "submit_research": {"idempotency_key", "question", "fixture", "budget_units"},
    "get_run_status": {"run_id"},
}
RUNS_PATH = "/v1/workspace/research/runs"
RUN_HTTP_ERRORS = {
    400: "Synthetic research service rejected the input.",
    401: "Synthetic research service rejected the configured credential.",
    403: "Synthetic research service denied the configured grant.",
    404: "Synthetic research run not_found.",
    409: "Synthetic research submission conflicts with an existing definition.",
    429: "Synthetic research service quota or capacity exceeded.",
    503: "Synthetic research service unavailable.",
}
LOOPBACK_ORIGIN = re.compile(
    r"https?://(?P<host>127(?:\.[0-9]{1,3}){3}|\[::1\])(?::(?P<port>[0-9]{1,5}))?"
)
BEARER_TOKEN = re.compile(r"[!-~]{32,512}")
HEX_DIGEST = re.compile(r"[a-f0-9]{64}")
READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
SUBMIT_RUN = ToolAnnotations(
    readOnlyHint=False,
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
RunId = Annotated[str, Strict(), Field(pattern=r"^[a-f0-9]{32}$")]
RunFixture = Literal["pit_ic_v1", "portfolio_v1", "pit_ic_late_v1"]
RunBudget = Annotated[int, Strict(), Field(ge=1, le=10)]
RunKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,120}$")]
RunQuestion = Annotated[str, Strict(), Field(min_length=1, max_length=500)]
RunStatus = Literal["awaiting_approval", "queued", "running", "succeeded", "blocked", "failed", "interrupted"]
AttemptStatus = Literal["succeeded", "blocked", "failed", "interrupted"]
RunCounter = Annotated[int, Field(ge=0)]
RunUsage = Annotated[int, Field(ge=0, le=10)]
RunErrorCode = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,80}$")]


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


class ResearchBudget(CatalogProjection):
    limit_units: RunBudget
    reserved_units: RunUsage
    spent_units: RunUsage


class ResearchCosts(CatalogProjection):
    currency: Literal["USD"]
    paid_api_cost: Literal[0]
    work_unit: Literal["fixed_synthetic_invocation"]


class ResearchManifest(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_research_attempt"]
    run_id: RunId
    attempt: RunCounter
    definition_sha256: CatalogHash
    approval_sha256: CatalogHash
    status: AttemptStatus
    approved_at: RunCounter
    started_at: RunCounter | None
    finished_at: RunCounter
    work_units: Literal[0, 1]
    paid_api_cost_usd: Literal[0]
    result_sha256: CatalogHash | None
    error: RunErrorCode | None
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class ActiveResearchAttempt(CatalogProjection):
    attempt: RunCounter
    approved_at: RunCounter
    approval_expires_at: RunCounter
    started_at: RunCounter | None


class ResearchAttempt(CatalogProjection):
    attempt: RunCounter
    status: AttemptStatus
    approved_at: RunCounter
    started_at: RunCounter | None
    finished_at: RunCounter
    spent_units: Literal[0, 1]
    result: dict[str, Any] | None
    manifest: ResearchManifest
    manifest_sha256: CatalogHash


class ResearchDefinition(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_research_recipe"]
    provenance: Literal["RECONSTRUCTED_FROM_CHAT"]
    question: RunQuestion
    fixture: RunFixture
    budget_units: RunBudget
    recipe: dict[str, Any]
    inputs: dict[str, Any]
    code: dict[str, Any]
    environment: dict[str, Any]
    policy: dict[str, Any]
    preflight: dict[str, Any]
    execution_admission: dict[str, Any]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class ResearchRunReceipt(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_research_run"]
    run_id: RunId
    definition_sha256: CatalogHash
    status: RunStatus
    definition: ResearchDefinition
    budget: ResearchBudget
    owner_budget: ResearchBudget
    attempt_number: RunCounter
    active_attempt: ActiveResearchAttempt | None
    attempts: list[ResearchAttempt]
    result: dict[str, Any] | None
    manifest: ResearchManifest | None
    manifest_sha256: CatalogHash | None
    error: RunErrorCode | None
    created_at: RunCounter
    updated_at: RunCounter
    costs: ResearchCosts
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class ReplayError(Exception):
    """A bounded input or execution error suitable for the MCP client."""


class LoopbackError(Exception):
    """A static service diagnostic suitable for the MCP client."""


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


class ResearchServer(FastMCP):
    def __init__(self, catalog_enabled: bool = False, runs_enabled: bool = False) -> None:
        # Resolve the SDK's lifespan annotation before pydantic-settings reads settings.
        Settings.model_rebuild()
        instructions = "Run fixed AlphaLab synthetic replays. Omit input to run the bundled fixture."
        if catalog_enabled:
            instructions += " Read definitions and stored replay evidence from the configured factor catalog."
        if runs_enabled:
            instructions += " Submit and read synthetic research runs. The owner approves each run separately."
        super().__init__(
            "alphalab-research",
            instructions=instructions,
            log_level="ERROR",
        )
        self.calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        self.catalog_enabled = catalog_enabled
        self.runs_enabled = runs_enabled

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        catalog_fields = CATALOG_FIELDS.get(name) if self.catalog_enabled else None
        run_fields = RUN_FIELDS.get(name) if self.runs_enabled else None
        if run_fields is not None:
            if arguments.keys() != run_fields:
                return tool_error("Supply exactly the declared synthetic research arguments.")
        elif catalog_fields is not None:
            if arguments.keys() - catalog_fields:
                return tool_error("Supply only the declared factor catalog arguments.")
        else:
            data = arguments.get("input")
            if arguments.keys() - {"input"} or (data is not None and not isinstance(data, dict)):
                return tool_error("Supply only the optional input object or null.")
        if self.calls.locked():
            slots = "tool" if self.catalog_enabled or self.runs_enabled else "replay"
            return tool_error(f"Both {slots} slots are busy. Retry after a call completes.")
        async with self.calls:
            try:
                return await super().call_tool(name, arguments)
            except ToolError:
                if run_fields is not None:
                    return tool_error("Invalid synthetic research arguments. Check the tool schema.")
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
class LoopbackService:
    origin: str
    token: str = field(repr=False)

    @classmethod
    def configured(
        cls, name: str, origin_env: str, token_env: str, token_pattern: re.Pattern[str] = BEARER_TOKEN,
    ) -> Self | None:
        origin = os.environ.get(origin_env)
        token = os.environ.get(token_env)
        if origin is None and token is None:
            return None
        if origin is not None and len(origin) <= 64 and token is not None and len(token) <= 512:
            match = LOOPBACK_ORIGIN.fullmatch(origin)
            if match is not None and token_pattern.fullmatch(token):
                try:
                    address = ipaddress.ip_address(match["host"].strip("[]"))
                    port = int(match["port"] or "80")
                except ValueError:
                    pass
                else:
                    if address.is_loopback and 1 <= port <= 65_535:
                        return cls(origin, token)
        raise LoopbackError(
            f"{name} disabled. Set {origin_env} to a bare loopback origin "
            f"and {token_env} to a dedicated bearer token."
        )

    async def receive(
        self,
        method: Literal["GET", "POST"],
        path: str,
        name: str,
        errors: dict[int, str],
        *,
        parameters: dict[str, str | int] | None = None,
        submission: dict[str, str | int] | None = None,
    ) -> tuple[str, Any]:
        try:
            async with asyncio.timeout(LOOPBACK_TIMEOUT):
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
                    async with client.stream(
                        method,
                        f"{self.origin}{path}",
                        params=parameters,
                        json=submission,
                        headers={
                            "Authorization": f"Bearer {self.token}",
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                        },
                    ) as response:
                        if response.status_code != (201 if method == "POST" else 200):
                            raise LoopbackError(errors.get(
                                response.status_code, f"{name} returned an unsuccessful response."
                            ))
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise LoopbackError(f"{name} returned an unsupported response encoding.")
                        data = bytearray()
                        async for chunk in response.aiter_raw():
                            if len(data) + len(chunk) > MAX_LOOPBACK_BYTES:
                                raise LoopbackError(f"{name} response exceeded 512 KiB.")
                            data.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise LoopbackError(f"{name} request timed out.") from None
        except (httpx.HTTPError, OSError, UnicodeError, ValueError):
            raise LoopbackError(f"{name} request failed.") from None
        try:
            text = data.decode("utf-8")
            receipt = json.loads(
                text, parse_float=finite_number, parse_constant=finite_number, object_pairs_hook=unique_fields,
            )
        except (UnicodeError, ValueError, RecursionError):
            raise LoopbackError(f"{name} returned an invalid JSON response.") from None
        try:
            if self.token in text or contains_token(receipt, self.token):
                raise LoopbackError(f"{name} returned an unexpected response schema.")
        except RecursionError:
            raise LoopbackError(f"{name} returned an unexpected response schema.") from None
        return text, receipt


class FactorCatalog(LoopbackService):
    async def read(self, tool: str, parameters: dict[str, str | int]) -> CallToolResult:
        try:
            text, receipt = await self.receive(
                "GET", "/api/factor-catalog", "Factor catalog", CATALOG_HTTP_ERRORS,
                parameters={"tool": tool, **parameters},
            )
            if not valid_catalog_receipt(tool, parameters, receipt):
                raise LoopbackError("Factor catalog returned an unexpected response schema.")
            return CallToolResult(
                content=[TextContent(type="text", text=text)],
                structuredContent=receipt,
            )
        except LoopbackError as exc:
            return tool_error(str(exc))


class SyntheticRuns(LoopbackService):
    async def call(
        self, *, submission: dict[str, str | int] | None = None, run_id: str | None = None,
    ) -> CallToolResult:
        try:
            _, receipt = await self.receive(
                "GET" if submission is None else "POST",
                f"{RUNS_PATH}/{run_id}" if run_id is not None else RUNS_PATH,
                "Synthetic research service", RUN_HTTP_ERRORS, submission=submission,
            )
            projection = project_run_receipt(receipt, submission, run_id)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                structuredContent=projection,
            )
        except LoopbackError as exc:
            return tool_error(str(exc))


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


def run_schema_error() -> LoopbackError:
    return LoopbackError("Synthetic research service returned an unexpected response schema.")


def result_fields(value: Any, *fields: str) -> dict[str, Any]:
    """Select known scalar evidence fields from the nested calculation."""
    if not isinstance(value, dict):
        raise run_schema_error()
    selected = {name: value[name] for name in fields if name in value}
    if any(item is not None and type(item) not in (str, int, float, bool) for item in selected.values()):
        raise run_schema_error()
    return selected


def project_run_calculation(value: Any, fixture: RunFixture, status: str) -> Any:
    if value is None:
        if status in ("succeeded", "blocked"):
            raise run_schema_error()
        return None
    scope = "synthetic_portfolio_replay" if fixture == "portfolio_v1" else "synthetic_pit_ic"
    expected_status = "computed" if status == "succeeded" else "blocked"
    result = result_fields(
        value, "schema_version", "scope", "policy_version", "provenance", "status",
        "query_sha256", "synthetic_only", "research_validated", "deployment_permitted",
    )
    if (
        type(result.get("schema_version")) is not int
        or result.get("schema_version") != 1
        or status not in ("succeeded", "blocked")
        or result.get("scope") != scope
        or result.get("status") != expected_status
        or result.get("synthetic_only") is not True
        or result.get("research_validated") is not False
        or result.get("deployment_permitted") is not False
    ):
        raise run_schema_error()
    if status == "blocked":
        result["block"] = result_fields(value.get("block"), "stage", "reason", "instrument", "period", "tick_utc_s")
    elif fixture == "portfolio_v1":
        result["result"] = result_fields(
            value.get("result"), "ending_cash_minor", "total_fees_minor", "gross_pnl_minor",
            "net_pnl_minor", "gross_return", "net_return", "max_drawdown", "ledger_verified",
            "engine", "engine_commit", "input_sha256", "worker_sha256",
        )
    else:
        calculation = value.get("calculation")
        ic = result_fields(calculation, "engine", "engine_commit", "observation_count", "input_sha256", "worker_sha256")
        periods = calculation.get("periods")
        if not isinstance(periods, list) or len(periods) != 1:
            raise run_schema_error()
        ic["periods"] = [
            result_fields(
                period, "decision_utc_s", "label_end_utc_s", "sample_size",
                "pearson_ic", "rank_ic", "pearson_reason", "rank_reason",
            )
            for period in periods
        ]
        result["calculation"] = ic
        result.update(result_fields(value, "member_count"))
    return result


def project_run_definition(definition: ResearchDefinition) -> dict[str, Any]:
    output = definition.model_dump(exclude={"recipe", "inputs", "code", "environment", "policy", "preflight", "execution_admission"})
    for name in ("recipe", "inputs", "code", "policy"):
        digest = getattr(definition, name).get("sha256")
        if not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest):
            raise run_schema_error()
        output[name] = {"sha256": digest}
    output["environment"] = result_fields(
        definition.environment, "os", "arch", "qlib_commit", "requirements_sha256",
        "version_evidence_at_definition", "execution_version_policy",
    )
    output["preflight"] = {"receipt": result_fields(
        definition.preflight.get("receipt"), "schema_version", "scope",
        "status", "contract_status", "policy_version", "validated", "deployment_permitted",
    )}
    output["execution_admission"] = result_fields(
        definition.execution_admission, "scope", "units_per_attempt",
        "requires_store_approval_and_budget_reservation", "scientific_execution_permitted",
    )
    if (
        output["preflight"]["receipt"].get("validated") is not False
        or output["preflight"]["receipt"].get("deployment_permitted") is not False
        or output["execution_admission"].get("scientific_execution_permitted") is not False
        or output["execution_admission"].get("requires_store_approval_and_budget_reservation") is not True
    ):
        raise run_schema_error()
    return output


def matches_run_manifest(
    run: ResearchRunReceipt, attempt: ResearchAttempt,
) -> bool:
    manifest = attempt.manifest
    return (
        manifest.run_id == run.run_id
        and manifest.definition_sha256 == run.definition_sha256
        and manifest.attempt == attempt.attempt
        and manifest.status == attempt.status
        and manifest.work_units == attempt.spent_units
        and manifest.approved_at == attempt.approved_at
        and manifest.started_at == attempt.started_at
        and manifest.finished_at == attempt.finished_at
    )


def project_run_receipt(
    value: Any, submission: dict[str, str | int] | None, run_id: str | None,
) -> dict[str, Any]:
    try:
        run = ResearchRunReceipt.model_validate(value)
    except ValidationError:
        raise run_schema_error() from None
    definition = run.definition
    if (
        (run_id is not None and run.run_id != run_id)
        or (submission is not None and (
            definition.question != submission["question"]
            or definition.fixture != submission["fixture"]
            or definition.budget_units != submission["budget_units"]
        ))
        or run.budget.limit_units != definition.budget_units
        or run.budget.reserved_units + run.budget.spent_units > run.budget.limit_units
        or run.owner_budget.reserved_units + run.owner_budget.spent_units > run.owner_budget.limit_units
        or run.attempt_number != len(run.attempts) + (run.active_attempt is not None)
    ):
        raise run_schema_error()
    if run.attempts:
        latest = run.attempts[-1]
        if (
            run.manifest != latest.manifest or run.manifest_sha256 != latest.manifest_sha256
            or run.error != latest.manifest.error or run.result != latest.result
        ):
            raise run_schema_error()
    elif any(item is not None for item in (run.manifest, run.manifest_sha256, run.error, run.result)):
        raise run_schema_error()
    projected = run.model_dump(exclude={"definition", "result", "attempts"})
    projected["definition"] = project_run_definition(definition)
    projected["result"] = project_run_calculation(
        run.result, definition.fixture, run.manifest.status if run.manifest else run.status,
    )
    projected["attempts"] = []
    for number, attempt in enumerate(run.attempts, start=1):
        if attempt.attempt != number or not matches_run_manifest(run, attempt):
            raise run_schema_error()
        rendered = attempt.model_dump(exclude={"result"})
        rendered["result"] = project_run_calculation(attempt.result, definition.fixture, attempt.status)
        projected["attempts"].append(rendered)
    return projected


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


def build_server(
    binary: Path, catalog: FactorCatalog | None = None, runs: SyntheticRuns | None = None,
) -> ResearchServer:
    server = ResearchServer(catalog_enabled=catalog is not None, runs_enabled=runs is not None)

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

    if runs is not None:
        @server.tool(annotations=SUBMIT_RUN)
        async def submit_research(
            idempotency_key: RunKey, question: RunQuestion, fixture: RunFixture, budget_units: RunBudget,
        ) -> CallToolResult:
            """Create or read one synthetic research run. Owner approval is a separate operation."""
            if not question.strip() or any(unicodedata.category(char) == "Cc" for char in question):
                return tool_error("Supply a nonblank research question without control characters.")
            return await runs.call(submission={
                "idempotency_key": idempotency_key,
                "question": question,
                "fixture": fixture,
                "budget_units": budget_units,
            })

        @server.tool(annotations=READ_ONLY)
        async def get_run_status(run_id: RunId) -> CallToolResult:
            """Read a synthetic research run and its available evidence."""
            return await runs.call(run_id=run_id)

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
        catalog = FactorCatalog.configured("Factor catalog", "CATALOG_URL", "CATALOG_READER_TOKEN")
    except LoopbackError as exc:
        print(str(exc), file=sys.stderr)
        catalog = None
    try:
        runs = SyntheticRuns.configured(
            "Synthetic research tools", "SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN", HEX_DIGEST,
        )
    except LoopbackError as exc:
        print(str(exc), file=sys.stderr)
        runs = None
    build_server(binary, catalog, runs).run(transport="stdio")


if __name__ == "__main__":
    main()
