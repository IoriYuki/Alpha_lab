"""Opt-in MCP cancellation of synthetic drafts or unstarted queued attempts."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Callable, Literal

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError, model_validator


CANCEL_FIELDS = {"run_id", "definition_sha256", "expected_attempt"}
CANCEL_PATH = "/v1/workspace/research/runs"
CANCEL_HTTP_ERRORS = {
    400: "Synthetic cancellation rejected the input.",
    401: "Synthetic cancellation rejected the configured credential.",
    403: "Synthetic cancellation denied the dedicated cancellation grant.",
    404: "Synthetic cancellation run not_found.",
    409: "Synthetic cancellation was not accepted: the definition or attempt changed, or the run is no longer eligible. Read its status before retrying.",
    429: "Synthetic cancellation service capacity exceeded.",
    503: "Synthetic cancellation service unavailable.",
}
CANCEL_RUN = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=False,
)
CancelRunId = Annotated[str, Strict(), Field(pattern=r"^[a-f0-9]{32}$")]
CancelDigest = Annotated[str, Strict(), Field(pattern=r"^[a-f0-9]{64}$")]
CancelAttempt = Annotated[int, Strict(), Field(ge=0, le=30)]


class CancellationReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    scope: Literal["synthetic_research_cancellation"]
    run_id: CancelRunId
    owner: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,200}$")]
    definition_sha256: CancelDigest
    status: Literal["cancelled"]
    previous_status: Literal["awaiting_approval", "queued"]
    expected_attempt: CancelAttempt
    attempt: Annotated[int, Field(ge=1, le=30)] | None
    cancelled_at: Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
    request_accepted: Literal[True]
    run_terminal: Literal[True]
    execution_terminated: Literal[False]
    execution_state: Literal["never_started"]
    work_units: Literal[0]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]
    cancellation_sha256: CancelDigest

    @model_validator(mode="before")
    @classmethod
    def literal_types(cls, value: Any) -> Any:
        # Literal equality alone accepts 1 as True and True as 1 in Pydantic.
        if not isinstance(value, dict) or any(
            type(value.get(name)) is not kind
            for kind, names in (
                (int, ("schema_version", "work_units")),
                (bool, ("request_accepted", "run_terminal", "execution_terminated", "synthetic_only",
                        "research_validated", "deployment_permitted")),
            )
            for name in names
        ):
            raise ValueError("Invalid cancellation receipt literals.")
        return value


def project_cancellation_receipt(
    value: Any, run_id: str, definition_sha256: str, expected_attempt: int,
) -> dict[str, Any]:
    """Check the request binding and canonical digest; preserve its scoped meaning."""
    try:
        receipt = CancellationReceipt.model_validate(value)
    except ValidationError:
        raise ValueError("Invalid synthetic cancellation receipt.") from None
    if (
        receipt.run_id != run_id
        or receipt.definition_sha256 != definition_sha256
        or receipt.expected_attempt != expected_attempt
        or (receipt.previous_status == "awaiting_approval" and (
            receipt.expected_attempt != 0 or receipt.attempt is not None
        ))
        or (receipt.previous_status == "queued" and (
            receipt.expected_attempt < 1 or receipt.attempt != receipt.expected_attempt
        ))
    ):
        raise ValueError("Invalid synthetic cancellation binding.")
    projected = receipt.model_dump()
    original = {key: item for key, item in projected.items() if key != "cancellation_sha256"}
    # Rust policy::canonical sorts object keys and writes compact UTF-8 JSON.
    canonical = json.dumps(original, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(canonical).hexdigest() != receipt.cancellation_sha256:
        raise ValueError("Invalid synthetic cancellation digest.")
    return projected


def register_cancel_tool(
    server: Any, transport: Any, *, loopback_error: type[Exception],
    tool_error: Callable[[str], CallToolResult],
) -> None:
    """Reuse the host's bounded loopback transport and static MCP error format."""

    @server.tool(annotations=CANCEL_RUN)
    async def cancel_run(
        run_id: CancelRunId, definition_sha256: CancelDigest, expected_attempt: CancelAttempt,
    ) -> CallToolResult:
        """Cancel a synthetic draft or unstarted queued attempt with an owner grant.

        Bind the current definition digest and attempt (0 before approval). Running
        work is rejected: never_started refers to the selected attempt, and
        execution_terminated stays false. Read status after an uncertain response.
        """
        try:
            _, receipt = await transport.receive(
                "POST", f"{CANCEL_PATH}/{run_id}/cancel", "Synthetic cancellation",
                CANCEL_HTTP_ERRORS,
                submission={"definition_sha256": definition_sha256, "expected_attempt": expected_attempt},
                success_status=200,
            )
            projection = project_cancellation_receipt(receipt, run_id, definition_sha256, expected_attempt)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                structuredContent=projection,
            )
        except loopback_error as exc:
            return tool_error(str(exc))
        except (ValueError, RecursionError):
            return tool_error("Synthetic cancellation returned an unexpected response schema.")
