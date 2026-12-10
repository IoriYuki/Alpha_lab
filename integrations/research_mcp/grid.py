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


OutcomeCounter = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
OutcomeZero = Annotated[int, Field(ge=0, le=0)]
OutcomeCpuReason = Literal["missing_execution_measurement", "execution_in_progress",
                          "cpu_measurement_unavailable", "cpu_total_overflow"]
OutcomeSlotName = Literal["w11", "w22", "w12"]
OUTCOME_LIMITATIONS = [
    "Counts describe one fixed synthetic grid, not scientific validation or candidate selection.",
    "Positive coefficient ratios identify only this frozen expression and context; they do not establish economic interchangeability.",
    "Execution CPU covers the attempt thread and reaped subprocesses; full real-world costs are unknown.",
    "Run and audit snapshots are separate; no cross-database atomic snapshot is claimed.",
]
TERMINAL_STATUSES = ("succeeded", "blocked", "failed", "interrupted", "cancelled")
FINAL_REVIEWS = ("matched", "mismatch", "blocked")
EXPECTED_REVIEW_METHOD = "independent_weighted_difference_pit_oracle"


class OutcomeCounting(Closed):
    deduplication: Literal["positive_coefficient_ratio_within_verified_frozen_grid"]
    group_rule: Literal["all_predeclared_members_succeeded_and_matched"]
    http_submissions: Literal["not_recorded"]
    cpu_scope: Literal["attempt_thread_plus_reaped_subprocesses"]


class OutcomeCounts(Closed):
    declared_slots: Annotated[int, Field(ge=3, le=3)]
    registered_runs: Count
    charged_attempts: Count
    terminal_runs: Count
    succeeded_runs: Count
    http_submissions: None
    distinct_candidate_models: Count
    duplicate_registered_runs: Count
    raw_matched_attempts: Count
    unique_matched_models: Count


class OutcomeCosts(Closed):
    work_units: Count
    paid_api_usd: OutcomeZero
    execution_cpu_us: OutcomeCounter | None
    cpu_reason: OutcomeCpuReason | None
    real_full_cost_usd: None


class OutcomeRatio(Closed):
    value: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    numerator: OutcomeCounter | None
    denominator: OutcomeCounter
    reason: Literal["grid_incomplete", "reviews_incomplete", "zero_denominator", "cost_unknown"] | None


class OutcomeRatios(Closed):
    raw_matched_per_charged_attempt: OutcomeRatio
    unique_matched_per_candidate: OutcomeRatio
    work_units_per_unique_match: OutcomeRatio
    execution_cpu_us_per_unique_match: OutcomeRatio
    paid_api_usd_per_unique_match: OutcomeRatio


class OutcomeReview(Closed):
    status: Literal["not_applicable", "unavailable", "not_assigned", "assigned", "matched", "mismatch", "blocked"]
    review_id: RunId | None
    assignment_sha256: Digest | None
    verification_sha256: Digest | None
    method: Literal["none", "independent_pit_oracle", "independent_weighted_difference_pit_oracle"] | None


class OutcomeSlot(Closed):
    slot: OutcomeSlotName
    fixture: Literal["factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1"]
    factor_sha256: Digest
    model_sha256: Digest
    normalized_coefficients: Parameters
    run_id: RunId | None
    definition_sha256: Digest | None
    attempt: Annotated[int, Field(ge=1, le=1)] | None
    manifest_sha256: Digest | None
    status: Literal["not_submitted", "unavailable", "awaiting_approval", "queued", "running",
                    "succeeded", "blocked", "failed", "interrupted", "cancelled"]
    charged_attempts: Unit
    work_units: Unit
    execution_cpu_us: OutcomeCounter | None
    cpu_reason: OutcomeCpuReason | None
    review: OutcomeReview

    def independently_matched(self) -> bool:
        return self.status == "succeeded" and self.review.status == "matched"


class OutcomeModel(Closed):
    model_sha256: Digest
    normalized_coefficients: Parameters
    slots: Annotated[list[OutcomeSlotName], Field(min_length=1, max_length=2)]
    registered_runs: Annotated[int, Field(ge=0, le=2)]
    status: Literal["matched", "not_matched", "pending"]
    reason: Literal["member_not_matched", "slot_incomplete", "review_incomplete"] | None
    raw_matched_attempts: Annotated[int, Field(ge=0, le=2)]


class OutcomeReceipt(Closed):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    scope: Literal["synthetic_factor_grid_outcomes"]
    policy_version: Literal["grid-outcomes-v1"]
    status: Literal["complete", "incomplete"]
    study_key: StudyKey
    study_instance_sha256: Digest
    plan_sha256: Digest
    audit_evidence: Literal["configured_snapshot", "not_configured"]
    counting: OutcomeCounting
    counts: OutcomeCounts
    costs: OutcomeCosts
    ratios: OutcomeRatios
    slots: Annotated[list[OutcomeSlot], Field(min_length=3, max_length=3)]
    models: Annotated[list[OutcomeModel], Field(min_length=2, max_length=2)]
    limitations: Annotated[list[str], Field(min_length=4, max_length=4)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]
    read_only: Literal[True]
    review_signature_created: Literal[False]


def check_outcome_model(model: OutcomeModel, members: list[OutcomeSlot]) -> None:
    expected_matched = sum(slot.independently_matched() for slot in members)
    if expected_matched == len(members):
        status, reason = "matched", None
    elif any(slot.status in TERMINAL_STATUSES and slot.status != "succeeded"
             or slot.review.status in FINAL_REVIEWS and not slot.independently_matched() for slot in members):
        status, reason = "not_matched", "member_not_matched"
    elif any(slot.status not in TERMINAL_STATUSES for slot in members):
        status, reason = "pending", "slot_incomplete"
    else:
        status, reason = "pending", "review_incomplete"
    if (model.slots != [slot.slot for slot in members] or model.model_sha256 != members[0].model_sha256
            or model.normalized_coefficients != members[0].normalized_coefficients
            or model.registered_runs != sum(slot.run_id is not None for slot in members)
            or model.raw_matched_attempts != expected_matched or (model.status, model.reason) != (status, reason)):
        raise ValueError("Grid model deduplication or outcome mismatch.")


def check_outcome_ratios(receipt: OutcomeReceipt, gate: str | None) -> None:
    counts, costs = receipt.counts, receipt.costs
    inputs = (
        ("raw_matched_per_charged_attempt", counts.raw_matched_attempts, counts.charged_attempts),
        ("unique_matched_per_candidate", counts.unique_matched_models, counts.distinct_candidate_models),
        ("work_units_per_unique_match", costs.work_units, counts.unique_matched_models),
        ("execution_cpu_us_per_unique_match", costs.execution_cpu_us, counts.unique_matched_models),
        ("paid_api_usd_per_unique_match", costs.paid_api_usd, counts.unique_matched_models),
    )
    for field, numerator, denominator in inputs:
        reason = gate or ("zero_denominator" if denominator == 0 else "cost_unknown" if numerator is None else None)
        value = float(numerator) / float(denominator) if reason is None else None
        ratio = getattr(receipt.ratios, field)
        if (ratio.numerator, ratio.denominator, ratio.reason, ratio.value) != (numerator, denominator, reason, value):
            raise ValueError("Grid outcome ratio mismatch.")


def check_outcome_slot(slot: OutcomeSlot, fixture: str, name: str, parameters: dict[str, int],
                       receipt: OutcomeReceipt) -> None:
    gcd = math.gcd(parameters["left_weight"], parameters["right_weight"])
    normalized = {field: value // gcd for field, value in parameters.items()}
    model_sha = canonical_sha({
        "version": "positive-coefficient-ratio-v1", "plan_sha256": receipt.plan_sha256, **normalized,
    })
    if (slot.fixture != fixture or slot.slot != name or slot.factor_sha256 != formula_hash(parameters)
            or slot.normalized_coefficients.model_dump() != normalized or slot.model_sha256 != model_sha
            or slot.work_units != slot.charged_attempts):
        raise ValueError("Grid outcome does not match its fixed slot.")
    absent = slot.status in ("not_submitted", "unavailable")
    if ((slot.run_id is None) != absent or (slot.definition_sha256 is None) != absent
            or absent and any(item is not None for item in (slot.attempt, slot.manifest_sha256))
            or slot.status == "awaiting_approval" and slot.attempt is not None
            or slot.status not in TERMINAL_STATUSES and slot.manifest_sha256 is not None
            or slot.status in TERMINAL_STATUSES and (slot.attempt is None) != (slot.manifest_sha256 is None)
            or slot.status in ("queued", "running", "succeeded", "blocked", "failed", "interrupted") and slot.attempt != 1
            or slot.status in ("running", "succeeded", "blocked") and slot.work_units != 1
            or slot.status in ("not_submitted", "unavailable", "awaiting_approval", "queued", "cancelled")
            and slot.work_units != 0):
        raise ValueError("Grid outcome has inconsistent archive references.")
    review = slot.review
    assigned = review.status in ("assigned", *FINAL_REVIEWS)
    final = review.status in FINAL_REVIEWS
    archived = slot.manifest_sha256 is not None
    if ((review.review_id is not None) != assigned or (review.assignment_sha256 is not None) != assigned
            or (review.verification_sha256 is not None) != final or (review.method is not None) != final
            or (not archived) != (review.status == "not_applicable")
            or (archived and receipt.audit_evidence == "not_configured") != (review.status == "unavailable")
            or review.status == "matched" and (slot.status != "succeeded" or review.method != EXPECTED_REVIEW_METHOD)):
        raise ValueError("Grid outcome review evidence is inconsistent.")


def check_outcome_costs(receipt: OutcomeReceipt) -> None:
    null_reasons: set[str] = set()
    measured_cpu = 0
    for slot in receipt.slots:
        cpu, reason = slot.execution_cpu_us, slot.cpu_reason
        if (slot.work_units == 0 and (cpu, reason) != (0, None)
                or slot.status == "running" and (cpu, reason) != (None, "execution_in_progress")
                or slot.status != "running" and reason == "execution_in_progress"
                or (cpu is None) != (reason is not None)):
            raise ValueError("Grid slot CPU measurement mismatch.")
        if cpu is not None:
            measured_cpu += cpu
        else:
            null_reasons.add(reason)
    if measured_cpu >= 1 << 64:
        null_reasons.add("cpu_total_overflow")
    priority = ("execution_in_progress", "missing_execution_measurement", "cpu_measurement_unavailable", "cpu_total_overflow")
    total_reason = next((reason for reason in priority if reason in null_reasons), None)
    if (receipt.costs.execution_cpu_us, receipt.costs.cpu_reason) != (
        measured_cpu if total_reason is None else None, total_reason
    ):
        raise ValueError("Grid CPU total does not match the archived slots.")


def project_outcomes(study_key: str, value: Any) -> dict[str, Any]:
    receipt = OutcomeReceipt.model_validate(value)
    flags = {"synthetic_only": True, "research_validated": False, "deployment_permitted": False,
             "read_only": True, "review_signature_created": False}
    if (receipt.study_key != study_key or receipt.limitations != OUTCOME_LIMITATIONS
            or any(value[name] is not expected for name, expected in flags.items())):
        raise ValueError("Grid outcome scope or request binding mismatch.")

    slots = receipt.slots
    for slot, (fixture, name, parameters) in zip(slots, GRID_POINTS, strict=True):
        check_outcome_slot(slot, fixture, name, parameters, receipt)
    for model, members in zip(receipt.models, (slots[:2], slots[2:]), strict=True):
        check_outcome_model(model, members)
    run_ids = [slot.run_id for slot in slots if slot.run_id is not None]
    review_ids = [slot.review.review_id for slot in slots if slot.review.review_id is not None]
    registered_models = sum(model.registered_runs > 0 for model in receipt.models)
    terminal = sum(slot.status in TERMINAL_STATUSES for slot in slots)
    successes = [slot for slot in slots if slot.status == "succeeded"]
    charged = sum(slot.charged_attempts for slot in slots)
    expected = {
        "declared_slots": 3, "registered_runs": len(run_ids), "charged_attempts": charged,
        "terminal_runs": terminal, "succeeded_runs": len(successes), "http_submissions": None,
        "distinct_candidate_models": registered_models, "duplicate_registered_runs": len(run_ids) - registered_models,
        "raw_matched_attempts": sum(slot.independently_matched() for slot in slots),
        "unique_matched_models": sum(model.status == "matched" for model in receipt.models),
    }
    if (not run_ids or len(set(run_ids)) != len(run_ids) or len(set(review_ids)) != len(review_ids)
            or receipt.counts.model_dump() != expected or receipt.costs.work_units != charged):
        raise ValueError("Grid outcome counts do not match the archived slots.")
    gate = ("grid_incomplete" if terminal != len(slots) else "reviews_incomplete"
            if any(slot.review.status not in FINAL_REVIEWS for slot in successes) else None)
    if (receipt.status == "complete") != (gate is None):
        raise ValueError("Grid outcome completion mismatch.")
    check_outcome_costs(receipt)
    check_outcome_ratios(receipt, gate)
    return receipt.model_dump()


def register_grid_tool(server: Any, transport: Any, *, loopback_error: type[Exception], tool_error: Any) -> None:
    async def read_grid(route, project, study_key):
        try:
            _, value = await transport.receive("POST", f"/v1/workspace/research/runs/{route}",
                "Factor grid", HTTP_ERRORS, submission={"study_key":study_key}, success_status=200)
            output = project(study_key, value)
            return CallToolResult(content=[TextContent(type="text",text=json.dumps(output,ensure_ascii=False))],
                                  structuredContent=output)
        except loopback_error as error:
            return tool_error(str(error))
        except (ValidationError,ValueError,TypeError,KeyError,RecursionError,OverflowError):
            return tool_error("Factor grid returned an invalid or unbound response.")

    @server.tool(annotations=READ_ONLY)
    async def get_factor_grid(study_key: StudyKey) -> CallToolResult:
        """Read one fixed three-point synthetic parameter grid owned by the configured grant.

        The result preserves missing and unsuccessful points. It neither runs a
        recipe nor chooses a candidate, and it creates no reviewer signature.
        """
        return await read_grid("factor-grid", project_receipt, study_key)

    @server.tool(annotations=READ_ONLY)
    async def get_factor_grid_outcomes(study_key: StudyKey) -> CallToolResult:
        """Read archived outcomes and redundancy for one owned synthetic factor grid."""
        return await read_grid("factor-grid-outcomes", project_outcomes, study_key)
