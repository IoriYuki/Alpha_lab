"""Bounded, read-only MCP projection for the fixed three-point factor grid."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, Any, Literal

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError


GRID_FIELDS = {"study_key"}
GRID_POINTS = (
    ("factor_grid_11_v1", "w11", {"left_weight": 1, "right_weight": 1}),
    ("factor_grid_22_v1", "w22", {"left_weight": 2, "right_weight": 2}),
    ("factor_grid_12_v1", "w12", {"left_weight": 1, "right_weight": 2}),
)
StudyKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,110}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Time = Annotated[int, Strict(), Field(ge=0, le=253402300799)]
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
LIMITATIONS = [
    "One fixed synthetic cross-section is reused for every parameter setting.",
    "Exposure correlation is descriptive and does not establish economic interchangeability.",
    "No independent samples, FDR estimates, out-of-sample claims, or parameter selection.",
]
HTTP_ERRORS = {
    400: "Factor grid rejected the study key.",
    401: "Factor grid rejected the configured credential.",
    403: "Factor grid denied the configured grant.",
    404: "Factor grid study not_found.",
    409: "Factor grid has conflicting frozen evidence.",
    429: "Factor grid capacity exceeded.",
    503: "Factor grid is unavailable.",
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Parameters(Closed):
    left_weight: Annotated[int, Strict(), Field(ge=1, le=2)]
    right_weight: Annotated[int, Strict(), Field(ge=1, le=2)]


class GridEntry(Closed):
    id: Literal["attempt-1", "attempt-2", "attempt-3"]
    parameters: Parameters
    factor_sha256: Digest


class SourceTrust(Closed):
    raw: Literal["pinned_bundled_synthetic"]
    reference_documents: Literal["pinned_project_synthetic_originals"]
    historical_market_authenticity: Literal[False]


class OriginalHashes(Closed):
    base_query: Digest = Field(alias="base-query.json")
    prices: Digest = Field(alias="prices.json")
    raw_signals: Digest = Field(alias="raw-signals.json")
    roster: Digest = Field(alias="roster.json")


class CrossSection(Closed):
    universe_id: Literal["SYNTHETIC_PIT_IC_UNIVERSE"]
    score_period_end_utc_s: Time
    decision_utc_s: Time
    label_end_utc_s: Time
    evaluation_utc_s: Time
    members: Annotated[list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]], Field(min_length=3, max_length=4096)]
    originals_sha256: OriginalHashes
    source_trust: SourceTrust


class Engine(Closed):
    binary_sha256: Digest
    worker_sha256: Digest
    engine_commit: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]


class GridPlan(Closed):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    scope: Literal["synthetic_factor_sensitivity_plan"]
    policy_version: Literal["fixed-weighted-difference-grid-v1"]
    cross_section: CrossSection
    grid: Annotated[list[GridEntry], Field(min_length=3, max_length=3)]
    engine: Engine
    generator_sha256: Digest
    analysis_sha256: Digest
    max_recipe_attempts: Annotated[int, Strict(), Field(ge=3, le=3)]
    max_retries: Annotated[int, Strict(), Field(ge=0, le=0)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


def canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def formula_hash(parameters: dict[str, int]) -> str:
    ast = {"op": "subtract"}
    for side, name in (("left", "raw_a"), ("right", "raw_b")):
        ast[side] = {"op": "multiply", "parameter": side + "_weight", "input": {
            "op": "input_field", "source_id": "SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE", "field": name,
        }}
    return canonical_sha({"version": "weighted-raw-difference-v1", "ast": ast, "parameters": parameters})


def validate_plan(value: Any, expected_sha: str | None = None) -> dict[str, Any]:
    plan = GridPlan.model_validate(value)
    output = plan.model_dump(by_alias=True)
    section = plan.cross_section
    if (value["synthetic_only"] is not True or value["research_validated"] is not False
            or value["deployment_permitted"] is not False
            or value["cross_section"]["source_trust"]["historical_market_authenticity"] is not False
            or section.members != sorted(set(section.members))
            or not section.score_period_end_utc_s <= section.decision_utc_s < section.label_end_utc_s <= section.evaluation_utc_s
            or (expected_sha is not None and canonical_sha(output) != expected_sha)):
        raise ValueError("Invalid frozen grid plan binding.")
    for index, (entry, (_, _, parameters)) in enumerate(zip(plan.grid, GRID_POINTS, strict=True), 1):
        if (entry.id != "attempt-" + str(index) or entry.parameters.model_dump() != parameters
                or entry.factor_sha256 != formula_hash(parameters)):
            raise ValueError("Invalid fixed grid parameters.")
    return output


RunId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Reason = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,128}$")]
Correlation = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]
Unit = Annotated[int, Strict(), Field(ge=0, le=1)]
Count = Annotated[int, Strict(), Field(ge=0, le=3)]
AttemptId = Literal["attempt-1", "attempt-2", "attempt-3"]


class Runtime(Closed):
    python: Annotated[str, Field(pattern=r"^[A-Za-z0-9.+_-]{1,64}$")]
    numpy: Annotated[str, Field(pattern=r"^[A-Za-z0-9.+_-]{1,64}$")]
    pandas: Annotated[str, Field(pattern=r"^[A-Za-z0-9.+_-]{1,64}$")]
    scipy: Annotated[str, Field(pattern=r"^[A-Za-z0-9.+_-]{1,64}$")]


class Metric(Closed):
    value: Correlation | None
    reason: Reason | None


class Metrics(Closed):
    pearson_ic: Metric
    rank_ic: Metric


class PointUsage(Closed):
    approved_attempts: Unit
    spent_units: Unit
    reserved_units: Unit


class Point(Closed):
    id: AttemptId
    slot: Literal["w11", "w22", "w12"]
    fixture: Literal["factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1"]
    parameters: Parameters
    factor_sha256: Digest
    status: Literal["not_submitted", "unavailable", "awaiting_approval", "queued", "running",
                    "succeeded", "blocked", "failed", "interrupted", "cancelled"]
    reason: Reason | None
    run_id: RunId | None
    definition_sha256: Digest | None
    attempt: Annotated[int, Strict(), Field(ge=1, le=1)] | None
    manifest_sha256: Digest | None
    result_sha256: Digest | None
    runtime: Runtime | None
    metrics: Metrics
    usage: PointUsage | None


class Exposure(Closed):
    left: AttemptId
    right: AttemptId
    pearson: Correlation | None
    rank: Correlation | None
    reason: Literal["attempt_unavailable", "incomplete_exposure_panel", "constant_exposure"] | None


class MetricRange(Closed):
    min: Correlation | None
    max: Correlation | None
    span: Annotated[float, Field(ge=0, le=2, allow_inf_nan=False)] | None
    reason: Literal["incomplete_grid_metric"] | None
    missing_attempts: Annotated[list[AttemptId], Field(max_length=3)]


class Ranges(Closed):
    pearson_ic: MetricRange
    rank_ic: MetricRange


class Usage(Closed):
    registered_runs: Count
    recipe_attempts: Count
    spent_units: Count
    reserved_units: Count
    retries: Annotated[int, Strict(), Field(ge=0, le=0)]
    model_calls: Annotated[int, Strict(), Field(ge=0, le=0)]
    paid_api_cost_usd: Annotated[int, Strict(), Field(ge=0, le=0)]


class Receipt(Closed):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    scope: Literal["synthetic_factor_parameter_sensitivity"]
    policy_version: Literal["fixed-weighted-difference-grid-v1"]
    status: Literal["computed", "incomplete"]
    study_key: StudyKey
    study_instance_sha256: Digest
    plan: GridPlan
    plan_sha256: Digest
    attempts: Annotated[list[Point], Field(min_length=3, max_length=3)]
    shared_worker_runtime: Runtime | None
    exposure_correlations: Annotated[list[Exposure], Field(min_length=3, max_length=3)]
    metric_ranges: Ranges
    usage: Usage
    distinct_cross_sections: Annotated[int, Strict(), Field(ge=1, le=1)]
    candidate_selection: None
    multiplicity_adjustment: None
    limitations: Annotated[list[str], Field(min_length=3, max_length=3)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]
    read_only: Literal[True]
    review_signature_created: Literal[False]


def project_receipt(study_key: str, value: Any) -> dict[str, Any]:
    """Check provenance and internal consistency; never reconstruct exposures or run workers."""
    receipt = Receipt.model_validate(value)
    validate_plan(value["plan"], receipt.plan_sha256)
    if (receipt.study_key != study_key or receipt.limitations != LIMITATIONS
            or value["synthetic_only"] is not True or value["research_validated"] is not False
            or value["deployment_permitted"] is not False or value["read_only"] is not True
            or value["review_signature_created"] is not False):
        raise ValueError("Invalid factor grid scope or request binding.")
    registered, approved, spent, reserved = 0, 0, 0, 0
    successful_runtimes = []
    seen = set()
    for index, (point, entry, (fixture, slot, parameters)) in enumerate(zip(receipt.attempts, receipt.plan.grid, GRID_POINTS, strict=True), 1):
        if (point.id != entry.id or point.id != "attempt-" + str(index) or point.fixture != fixture
                or point.slot != slot or point.parameters.model_dump() != parameters
                or point.factor_sha256 != entry.factor_sha256):
            raise ValueError("Invalid fixed grid point binding.")
        missing = point.status in ("not_submitted", "unavailable")
        if missing:
            if (any(item is not None for item in (point.run_id, point.definition_sha256, point.attempt,
                                                 point.manifest_sha256, point.result_sha256, point.runtime, point.usage))
                    or point.reason != ("not_submitted" if point.status == "not_submitted" else "key_occupied")):
                raise ValueError("Missing point leaked or fabricated a run binding.")
        else:
            if point.run_id is None or point.definition_sha256 is None or point.usage is None or point.run_id in seen:
                raise ValueError("Invalid registered point binding.")
            seen.add(point.run_id)
            registered += 1
            approved += point.usage.approved_attempts
            spent += point.usage.spent_units
            reserved += point.usage.reserved_units
            if (point.usage.spent_units + point.usage.reserved_units > point.usage.approved_attempts
                    or (point.attempt is not None) != (point.usage.approved_attempts == 1)):
                raise ValueError("Invalid point budget binding.")
            if point.status in ("awaiting_approval", "queued", "running"):
                expected = {"awaiting_approval":(0,0,0), "queued":(1,0,1), "running":(1,1,0)}[point.status]
                if ((point.usage.approved_attempts,point.usage.spent_units,point.usage.reserved_units) != expected
                        or point.manifest_sha256 is not None or point.result_sha256 is not None):
                    raise ValueError("Unfinished point has a terminal receipt.")
            elif (point.attempt is not None) != (point.manifest_sha256 is not None):
                raise ValueError("Terminal point is missing its manifest.")
            if (point.status in ("succeeded", "blocked")) != (point.result_sha256 is not None):
                raise ValueError("Result provenance does not agree with the point outcome.")
        for name in ("pearson_ic", "rank_ic"):
            metric = getattr(point.metrics, name)
            if (metric.value is None) != (metric.reason is not None):
                raise ValueError("Metric availability is inconsistent.")
            if point.status != "succeeded" and metric.value is not None:
                raise ValueError("Unsuccessful point cannot provide a metric.")
        if point.status == "succeeded":
            if (point.reason is not None or point.result_sha256 is None or point.runtime is None
                    or point.usage is None or point.usage.spent_units != 1 or point.usage.reserved_units != 0):
                raise ValueError("Successful point is missing archived evidence.")
            successful_runtimes.append(point.runtime)
        elif point.reason is None or point.runtime is not None:
            raise ValueError("Unavailable point needs a bounded reason and no worker runtime.")
    if ((receipt.usage.registered_runs, receipt.usage.recipe_attempts, receipt.usage.spent_units, receipt.usage.reserved_units)
            != (registered, approved, spent, reserved)
            or (not successful_runtimes and receipt.shared_worker_runtime is not None)
            or any(runtime != receipt.shared_worker_runtime for runtime in successful_runtimes)):
        raise ValueError("Grid usage or worker evidence is inconsistent.")
    pairs = (("attempt-1", "attempt-2"), ("attempt-1", "attempt-3"), ("attempt-2", "attempt-3"))
    points = {point.id: point for point in receipt.attempts}
    for correlation, expected in zip(receipt.exposure_correlations, pairs, strict=True):
        if (correlation.left, correlation.right) != expected:
            raise ValueError("Exposure comparison changed the fixed grid.")
        available = all(points[key].status == "succeeded" for key in expected)
        if not available:
            if correlation.pearson is not None or correlation.rank is not None or correlation.reason != "attempt_unavailable":
                raise ValueError("Unavailable points cannot supply exposure correlations.")
        elif (correlation.pearson is not None and correlation.rank is not None) != (correlation.reason is None):
            raise ValueError("Exposure availability is inconsistent.")
    for name in ("pearson_ic", "rank_ic"):
        bounds = getattr(receipt.metric_ranges, name)
        missing = [point.id for point in receipt.attempts if getattr(point.metrics, name).value is None]
        if bounds.missing_attempts != missing:
            raise ValueError("Range missing-point provenance is inconsistent.")
        if missing:
            if any(item is not None for item in (bounds.min,bounds.max,bounds.span)) or bounds.reason != "incomplete_grid_metric":
                raise ValueError("An incomplete grid cannot supply a metric range.")
        else:
            values = [getattr(point.metrics, name).value for point in receipt.attempts]
            if (bounds.reason is not None or bounds.min != min(values) or bounds.max != max(values)
                    or bounds.span is None or not math.isclose(bounds.span, max(values)-min(values),rel_tol=1e-12,abs_tol=1e-12)):
                raise ValueError("Range does not agree with the archived metrics.")
    complete = (all(row.reason is None for row in receipt.exposure_correlations)
                and all(getattr(receipt.metric_ranges,name).reason is None for name in ("pearson_ic","rank_ic")))
    if (receipt.status == "computed") != complete:
        raise ValueError("Grid completion is inconsistent with missing evidence.")
    return receipt.model_dump(by_alias=True)


def register_grid_tool(server: Any, transport: Any, *, loopback_error: type[Exception], tool_error: Any) -> None:
    @server.tool(annotations=READ_ONLY)
    async def get_factor_grid(study_key: StudyKey) -> CallToolResult:
        """Read one fixed three-point synthetic parameter grid owned by the configured grant.

        The result preserves missing and unsuccessful points. It neither runs a
        recipe nor chooses a candidate, and it creates no reviewer signature.
        """
        try:
            _, value = await transport.receive("POST", "/v1/workspace/research/runs/factor-grid",
                "Factor grid", HTTP_ERRORS, submission={"study_key":study_key}, success_status=200)
            output = project_receipt(study_key,value)
            return CallToolResult(content=[TextContent(type="text",text=json.dumps(output,ensure_ascii=False))],
                                  structuredContent=output)
        except loopback_error as error:
            return tool_error(str(error))
        except (ValidationError,ValueError,TypeError,KeyError,RecursionError,OverflowError):
            return tool_error("Factor grid returned an invalid or unbound response.")
