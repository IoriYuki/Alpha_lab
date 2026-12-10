"""Read owner-scoped archival evidence for the fixed component campaign."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError

CampaignKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Counter = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
One = Annotated[int, Field(ge=1, le=1)]
Unit = Annotated[int, Field(ge=0, le=1)]
RoundIndex = Annotated[int, Field(ge=1, le=3)]
TOTAL_CPU_US = 5_000_000
TOTAL_WALL_NS = 15_000_000_000
ROUND_COUNT = 3
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
HTTP_ERRORS = {
    400: "Component campaign rejected the campaign key.",
    401: "Component campaign rejected the configured credential.",
    403: "Component campaign denied the configured grant.",
    404: "Component campaign not_found.",
    409: "Component campaign has conflicting archived evidence.",
    429: "Component campaign capacity exceeded.",
    503: "Component campaign is unavailable.",
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Limits(Closed):
    cpu_us: Annotated[int, Field(ge=TOTAL_CPU_US, le=TOTAL_CPU_US)]
    wall_ns: Annotated[int, Field(ge=TOTAL_WALL_NS, le=TOTAL_WALL_NS)]
    max_rounds_per_arm: Annotated[int, Field(ge=ROUND_COUNT, le=ROUND_COUNT)]


class Round(Closed):
    round: RoundIndex
    status: Literal["not_submitted", "unavailable", "awaiting_approval", "queued", "running",
                    "succeeded", "blocked", "failed", "interrupted", "cancelled"]
    run_id: RunId | None
    definition_sha256: Digest | None
    manifest_sha256: Digest | None
    result_sha256: Digest | None
    cancellation_sha256: Digest | None
    attempt: One | None
    work_units: Unit | None
    allocated_cpu_us: Counter | None
    allocated_wall_ns: Counter | None
    spent_cpu_us: Counter | None
    spent_wall_ns: Counter | None


class Arm(Closed):
    status: Literal["ready", "pending", "uncertain", "exhausted", "complete", "conflict"]
    next_round: RoundIndex | None
    can_submit_next: bool
    spent_cpu_us: Counter | None
    spent_wall_ns: Counter | None
    remaining_cpu_us: Counter | None
    remaining_wall_ns: Counter | None
    rounds: Annotated[list[Round], Field(min_length=ROUND_COUNT, max_length=ROUND_COUNT)]


class Arms(Closed):
    baseline: Arm
    current: Arm


class Campaign(Closed):
    schema_version: One
    scope: Literal["synthetic_ic_component_campaign"]
    policy_version: Literal["fixed-ic-component-campaign-v1"]
    campaign_key: CampaignKey
    campaign_sha256: Digest
    limits: Limits
    arms: Arms
    read_only: Literal[True]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


UNREGISTERED = ("not_submitted", "unavailable")
PENDING = ("awaiting_approval", "queued", "running")


def check_round(row: Round) -> None:
    fields = (row.run_id, row.definition_sha256, row.manifest_sha256, row.result_sha256,
              row.cancellation_sha256, row.attempt, row.work_units, row.allocated_cpu_us,
              row.allocated_wall_ns, row.spent_cpu_us, row.spent_wall_ns)
    if row.status in UNREGISTERED:
        if any(item is not None for item in fields):
            raise ValueError("unregistered campaign round exposes evidence")
        return
    if (row.run_id is None or row.definition_sha256 is None or row.work_units is None
            or row.allocated_cpu_us is None or not 0 < row.allocated_cpu_us <= TOTAL_CPU_US
            or row.allocated_wall_ns is None or not 0 < row.allocated_wall_ns <= TOTAL_WALL_NS):
        raise ValueError("campaign round lacks registration evidence")
    if (row.spent_cpu_us is None) != (row.spent_wall_ns is None):
        raise ValueError("campaign usage must be a measured or unknown pair")
    spent = row.spent_cpu_us, row.spent_wall_ns
    if row.status in PENDING:
        expected = {"awaiting_approval": (None, 0, (0, 0)), "queued": (1, 0, (0, 0)),
                    "running": (1, 1, (None, None))}
        if ((row.attempt, row.work_units, spent) != expected[row.status]
                or any(item is not None for item in (row.manifest_sha256, row.result_sha256, row.cancellation_sha256))):
            raise ValueError("campaign round exposes inconsistent unfinished evidence")
        return
    if ((row.status == "cancelled") != (row.cancellation_sha256 is not None)
            or (row.attempt is None) != (row.manifest_sha256 is None)
            or (row.status in ("succeeded", "blocked")) != (row.result_sha256 is not None)
            or row.status != "cancelled" and row.attempt != 1
            or row.status == "cancelled" and row.work_units != 0
            or row.status in ("succeeded", "blocked") and row.work_units != 1
            or row.status == "interrupted" and spent != (None, None)
            or row.status == "cancelled" and spent != (0, 0)
            or row.status == "failed" and row.work_units == 0 and spent not in ((0, 0), (None, None))
            or row.status == "succeeded" and row.spent_cpu_us is not None and (
                row.spent_cpu_us >= row.allocated_cpu_us or row.spent_wall_ns >= row.allocated_wall_ns
            )):
        raise ValueError("campaign round exposes inconsistent terminal evidence")


def check_arm(arm: Arm, conflict: bool) -> None:
    cpu = wall = 0
    uncertain = pending = active_usage = False
    next_round = None
    for index, row in enumerate(arm.rounds, start=1):
        check_round(row)
        if row.round != index:
            raise ValueError("campaign rounds must have canonical order")
        if row.status in UNREGISTERED:
            if next_round is None:
                next_round = index
            continue
        if next_round is not None or pending or uncertain:
            raise ValueError("campaign cannot register after an unsettled slot")
        if (row.allocated_cpu_us, row.allocated_wall_ns) != (TOTAL_CPU_US - cpu, TOTAL_WALL_NS - wall):
            raise ValueError("campaign allocation does not match previous rounds")
        pending |= row.status in PENDING
        if row.spent_cpu_us is None:
            active_usage |= row.status == "running"
            uncertain |= not pending
        else:
            cpu += row.spent_cpu_us
            wall += row.spent_wall_ns
            uncertain |= max(cpu, wall) > (1 << 64) - 1
    spent_cpu, spent_wall, remaining_cpu, remaining_wall = (
        (None, None, None, None) if uncertain or active_usage else
        (cpu, wall, max(TOTAL_CPU_US - cpu, 0), max(TOTAL_WALL_NS - wall, 0))
    )
    if (arm.spent_cpu_us, arm.spent_wall_ns, arm.remaining_cpu_us, arm.remaining_wall_ns) != (
        spent_cpu, spent_wall, remaining_cpu, remaining_wall
    ):
        raise ValueError("campaign cumulative usage mismatch")
    if conflict:
        status = "conflict"
    elif uncertain:
        status = "uncertain"
    elif pending:
        status = "pending"
    elif next_round is None:
        status = "complete"
    elif remaining_cpu == 0 or remaining_wall == 0:
        status = "exhausted"
    else:
        status = "ready"
    if (arm.next_round, arm.status, arm.can_submit_next) != (next_round, status, status == "ready"):
        raise ValueError("campaign continuation decision mismatch")


def project_campaign(campaign_key: str, value: Any) -> dict[str, Any]:
    report = Campaign.model_validate(value)
    flags = {"read_only": True, "synthetic_only": True, "research_validated": False, "deployment_permitted": False}
    if report.campaign_key != campaign_key or any(value[key] is not expected for key, expected in flags.items()):
        raise ValueError("campaign response binding mismatch")
    arms = report.arms.baseline, report.arms.current
    rows = [row for arm in arms for row in arm.rounds]
    run_ids = [row.run_id for row in rows if row.run_id is not None]
    if not run_ids or len(run_ids) != len(set(run_ids)):
        raise ValueError("campaign does not bind unique registered rounds")
    conflict = any(row.status == "unavailable" for row in rows)
    for arm in arms:
        check_arm(arm, conflict)
    return report.model_dump()


def register_tool(server: Any, transport: Any, *, loopback_error: type[Exception], tool_error: Any) -> None:
    @server.tool(annotations=READ_ONLY)
    async def get_component_campaign(campaign_key: CampaignKey) -> CallToolResult:
        """Read the owner campaign's archived rounds and per-arm cumulative resource evidence."""
        try:
            _, value = await transport.receive(
                "POST", "/v1/workspace/research/runs/component-campaign", "Component campaign", HTTP_ERRORS,
                submission={"campaign_key": campaign_key}, success_status=200,
            )
            output = project_campaign(campaign_key, value)
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(output, ensure_ascii=False))],
                                  structuredContent=output)
        except loopback_error as error:
            return tool_error(str(error))
        except (ValidationError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            return tool_error("Component campaign returned invalid or unbound evidence.")
