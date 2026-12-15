"""Read-only MCP advice over the fixed synthetic research inventory."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Callable, Literal
import unicodedata

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError, field_validator, model_validator


PLANNING_FIELDS = {"budget_units", "candidates"}
PLAN_PATH = "/v1/workspace/research/runs/plan"
MAX_REQUEST_BYTES = 8192
PLAN_ERRORS = {
    400: "Synthetic planning rejected the input.",
    401: "Synthetic planning rejected the configured credential.",
    403: "Synthetic planning denied the configured research grant.",
    404: "Synthetic planning is unavailable on the configured service.",
    429: "Synthetic planning service capacity exceeded.",
    503: "Synthetic planning service unavailable.",
}
READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
)
LIMITATIONS = [
    "The mechanism and falsifying observation are caller declarations. A matching software result does not test them.",
    "The registered embedded synthetic recipes are the entire inventory. A proposal cannot submit, approve, spend, or retry.",
    "The budget is a read-only observation, not a reservation. No expected returns or candidate scores are estimated.",
]
STUDY_BUDGET_LIMITATION = "The budget is a read-only observation. A paired portfolio study allows two separate one-unit invocations with individual approvals, no retries, and no shared reservation. No expected returns or candidate scores are estimated."
GRID_BUDGET_LIMITATION = "The budget is a read-only observation. A full factor grid requires three separate one-unit invocations with individual approvals, no retries, and no shared reservation. No expected returns or candidate scores are estimated."
MIXED_BUDGET_LIMITATION = "The budget is a read-only observation. A paired portfolio study needs two approvals, and a full factor grid needs three. Each invocation is one unit and requires its own approval, with no retries or shared reservation. No expected returns or candidate scores are estimated."

BudgetUnits = Annotated[int, Strict(), Field(ge=0, le=10)]
CandidateId = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")]
Declaration = Annotated[str, Strict(), Field(min_length=1, max_length=500)]
Fixture = Literal["pit_ic_v1", "portfolio_v1", "pit_ic_late_v1", "weighted_difference_v1",
                  "portfolio_study_baseline_v1", "portfolio_study_candidate_v1",
                  "factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1",
                  "order_reference_v1", "order_zero_capacity_v1", "order_missing_ask_v1",
                  "optimizer_gmv_v1", "optimizer_mvo_v1", "optimizer_tight_turnover_v1",
                  "optimizer_tight_concentration_v1", "optimizer_fee_shortfall_v1",
                  "optimizer_zero_capacity_v1", "optimizer_late_quote_v1", "optimizer_infeasible_v1"]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
RunId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
AttemptNumber = Annotated[int, Field(ge=1, le=30)]
AttemptStatus = Literal["succeeded", "blocked", "failed", "interrupted", "cancelled"]
RunStatus = Literal["awaiting_approval", "queued", "running", "succeeded", "blocked", "failed", "interrupted", "cancelled"]


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Candidate(ClosedModel):
    candidate_id: CandidateId
    fixture: Fixture
    mechanism: Declaration
    falsifying_observation: Declaration

    @field_validator("mechanism", "falsifying_observation")
    @classmethod
    def nonblank_without_control_characters(cls, value: str) -> str:
        if not value.strip() or any(unicodedata.category(char) == "Cc" for char in value):
            raise ValueError("Supply a nonblank statement without control characters.")
        return value


Candidates = Annotated[list[Candidate], Field(min_length=1, max_length=3)]


class PlanRequest(ClosedModel):
    budget_units: BudgetUnits
    candidates: Candidates
    include_source_clocks: bool = False

    @model_validator(mode="after")
    def unique_candidate_ids(self):
        if len({candidate.candidate_id for candidate in self.candidates}) != len(self.candidates):
            raise ValueError("Candidate IDs must be unique.")
        return self


class BudgetSnapshot(ClosedModel):
    owner_limit_units: Literal[10]
    reserved_units: BudgetUnits
    spent_units: BudgetUnits
    owner_remaining_units: BudgetUnits
    requested_units: BudgetUnits
    available_units: BudgetUnits


class RecipeIdentity(ClosedModel):
    recipe: Digest
    inputs: Digest
    code: Digest
    environment: Digest


class AttemptRef(ClosedModel):
    attempt: AttemptNumber
    status: AttemptStatus
    manifest_sha256: Digest
    result_sha256: Digest | None


class ExistingRun(ClosedModel):
    run_id: RunId
    definition_sha256: Digest
    status: RunStatus
    same_recipe_version: bool
    active_attempt: AttemptNumber | None
    attempts: Annotated[list[AttemptRef], Field(max_length=30)]


class DuplicateCandidate(ClosedModel):
    candidate: Candidate
    action: Literal["duplicate_candidate"]
    same_recipe_as: CandidateId


class CandidateAdvice(ClosedModel):
    candidate: Candidate
    action: Literal[
        "known_late_evidence_block", "source_clock_evidence_block", "review_existing_result", "wait_for_existing_attempt",
        "review_existing_submission", "review_existing_attempts", "review_recipe_version_change",
        "insufficient_budget", "propose_submission",
    ]
    fixed_recipe_identity: RecipeIdentity
    known_block: Literal["score_received_after_decision", "source_clock_evidence_block"] | None
    existing_runs: Annotated[list[ExistingRun], Field(max_length=64)]
    invocation_units_if_approved: Annotated[int, Field(ge=1, le=1)] | None
    source_clocks: dict[str, Any] | None = None


Suggestion = Annotated[CandidateAdvice | DuplicateCandidate, Field(discriminator="action")]


class PlanDetail(ClosedModel):
    history_complete: Literal[True]
    history_run_limit: Literal[64]
    history_run_count: Annotated[int, Field(ge=0, le=64)]
    budget: BudgetSnapshot
    candidates: Annotated[list[Suggestion], Field(min_length=1, max_length=3)]
    eligible_candidate_ids: Annotated[list[CandidateId], Field(max_length=3)]


class BlockedDetail(ClosedModel):
    history_complete: Literal[False]
    history_run_limit: Literal[64]
    budget: None
    candidates: Annotated[list[CandidateAdvice], Field(max_length=0)]


class PlanEnvelope(ClosedModel):
    schema_version: Literal[1]
    scope: Literal["synthetic_research_planning"]
    policy_version: Literal["bounded-fixed-research-plan-v1", "bounded-fixed-research-plan-v2"]
    request_sha256: Digest
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]
    execution_authorized: Literal[False]
    data_or_factor_adopted: Literal[False]
    model_calls: Literal[0]
    paid_api_cost_usd: Literal[0]
    limitations: Annotated[list[str], Field(min_length=3, max_length=3)]

    @model_validator(mode="before")
    @classmethod
    def literal_types(cls, value: Any) -> Any:
        # Strict Pydantic literals alone accept True as 1 and False as 0.
        if not isinstance(value, dict) or any(
            type(value.get(name)) is not kind
            for kind, names in (
                (int, ("schema_version", "model_calls", "paid_api_cost_usd")),
                (bool, ("synthetic_only", "research_validated", "deployment_permitted",
                        "execution_authorized", "data_or_factor_adopted")),
            )
            for name in names
        ):
            raise ValueError("Invalid planning receipt literals.")
        return value


class PlannedReceipt(PlanEnvelope):
    status: Literal["planned"]
    action: Literal["review_candidate_findings", "consider_one_submission", "human_choose_one_candidate"]
    detail: PlanDetail


class BlockedReceipt(PlanEnvelope):
    status: Literal["blocked"]
    action: Literal["history_scan_limit"]
    detail: BlockedDetail


def request_bytes(submission: dict) -> bytes:
    # HTTPX 0.28.1 uses these settings for LoopbackService.receive(json=...).
    return json.dumps(submission, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def check_history(run: ExistingRun) -> bool:
    if run.active_attempt is not None:
        if run.status not in ("queued", "running") or run.active_attempt != len(run.attempts) + 1:
            return False
    elif run.attempts:
        if run.status != run.attempts[-1].status:
            return False
    elif run.status not in ("awaiting_approval", "cancelled"):
        return False
    return all(
        entry.attempt == count and (entry.result_sha256 is not None) == (entry.status in ("succeeded", "blocked"))
        for count, entry in enumerate(run.attempts, start=1)
    )


def project_receipt(
    value: Any, request: PlanRequest, raw_request: bytes,
    project_clocks: Callable[[Any, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    model = BlockedReceipt if isinstance(value, dict) and value.get("status") == "blocked" else PlannedReceipt
    receipt = model.model_validate(value)
    limitations = list(LIMITATIONS)
    study = any(candidate.fixture in ("portfolio_study_baseline_v1", "portfolio_study_candidate_v1") for candidate in request.candidates)
    grid = any(candidate.fixture in ("factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1") for candidate in request.candidates)
    if grid:
        limitations[2] = MIXED_BUDGET_LIMITATION if study else GRID_BUDGET_LIMITATION
    elif study:
        limitations[2] = STUDY_BUDGET_LIMITATION
    component_limitations = list(limitations)
    component_limitations[1] = (
        "The nine registered factor/replay recipes are this planner's entire inventory; "
        "component experiments are excluded. A proposal cannot submit, approve, spend, or retry."
    )
    expected_policy = "bounded-fixed-research-plan-v2" if request.include_source_clocks else "bounded-fixed-research-plan-v1"
    if (
        receipt.request_sha256 != hashlib.sha256(raw_request).hexdigest()
        or receipt.policy_version != expected_policy
        or receipt.limitations not in (limitations, component_limitations)
        or type(value["detail"]["history_complete"]) is not bool
        or type(value["detail"]["history_run_limit"]) is not int
    ):
        raise ValueError("Invalid planning receipt binding.")
    if isinstance(receipt, BlockedReceipt):
        return receipt.model_dump()

    budget = receipt.detail.budget
    if (
        type(value["detail"]["budget"]["owner_limit_units"]) is not int
        or budget.requested_units != request.budget_units
        or budget.reserved_units + budget.spent_units + budget.owner_remaining_units != budget.owner_limit_units
        or budget.available_units != min(budget.requested_units, budget.owner_remaining_units)
        or [row.candidate for row in receipt.detail.candidates] != request.candidates
    ):
        raise ValueError("Invalid planning request or budget binding.")
    first_by_fixture = {}
    eligible = []
    observed_run_ids = set()
    for row in receipt.detail.candidates:
        fixture = row.candidate.fixture
        if fixture in first_by_fixture:
            if not isinstance(row, DuplicateCandidate) or row.same_recipe_as != first_by_fixture[fixture]:
                raise ValueError("Invalid duplicate-candidate binding.")
            continue
        if not isinstance(row, CandidateAdvice):
            raise ValueError("Invalid candidate advice.")
        first_by_fixture[fixture] = row.candidate.candidate_id
        expected_clocks = request.include_source_clocks and fixture in ("pit_ic_v1", "pit_ic_late_v1")
        if ("source_clocks" in row.model_fields_set) != expected_clocks:
            raise ValueError("Unexpected or missing candidate source clocks.")
        if expected_clocks:
            if project_clocks is None:
                raise ValueError("Source clock validation is unavailable.")
            row.source_clocks = project_clocks(row.source_clocks, fixture)
            if row.source_clocks["inputs"]["fixture_inputs_sha256"] != row.fixed_recipe_identity.inputs:
                raise ValueError("Source clocks do not bind the selected recipe inputs.")
        block_action = None
        if expected_clocks:
            if row.source_clocks["status"] == "blocked":
                late_score = any(item["reason"] == "source_received_after_decision"
                                 for item in row.source_clocks["rows"])
                block_action = "known_late_evidence_block" if late_score else "source_clock_evidence_block"
        elif not request.include_source_clocks and fixture == "pit_ic_late_v1":
            block_action = "known_late_evidence_block"
        block_reasons = {"known_late_evidence_block": "score_received_after_decision",
                         "source_clock_evidence_block": "source_clock_evidence_block"}
        observed_block = row.action if row.action in block_reasons else None
        proposes = row.action == "propose_submission"
        ids = [run.run_id for run in row.existing_runs]
        if (
            observed_block != block_action or row.known_block != block_reasons.get(block_action)
            or (row.invocation_units_if_approved is not None) != proposes
            or (proposes and (row.existing_runs or budget.available_units == 0))
            or ids != sorted(set(ids)) or observed_run_ids.intersection(ids)
            or not all(check_history(run) for run in row.existing_runs)
        ):
            raise ValueError("Invalid candidate action or history binding.")
        observed_run_ids.update(ids)
        if proposes:
            eligible.append(row.candidate.candidate_id)
    action = "human_choose_one_candidate"
    if not eligible:
        action = "review_candidate_findings"
    elif len(eligible) == 1:
        action = "consider_one_submission"
    if (
        len(observed_run_ids) > receipt.detail.history_run_count
        or receipt.detail.eligible_candidate_ids != eligible or receipt.action != action
    ):
        raise ValueError("Invalid eligible-candidate binding.")
    return receipt.model_dump(exclude_unset=True)


def register_plan_tool(
    server: Any, transport: Any, *, loopback_error: type[Exception],
    tool_error: Callable[[str], CallToolResult],
    project_clocks: Callable[[Any, str], dict[str, Any]],
) -> None:
    """Reuse the host's bounded loopback transport and restricted research grant."""

    @server.tool(annotations=READ_ONLY)
    async def plan_research(
        budget_units: BudgetUnits, candidates: Candidates, include_source_clocks: bool = False,
    ) -> CallToolResult:
        """Review owner history and budget for up to three fixed synthetic proposals.

        Each candidate gives a unique ID, fixed fixture, mechanism and falsifying
        observation. Advice carries no execution authority or budget reservation.
        """
        try:
            request = PlanRequest(budget_units=budget_units, candidates=candidates,
                                  include_source_clocks=include_source_clocks)
            submission = request.model_dump(exclude_defaults=True)
            raw = request_bytes(submission)
            if len(raw) > MAX_REQUEST_BYTES:
                return tool_error("Synthetic planning request exceeds 8,192 UTF-8 bytes.")
        except (ValidationError, UnicodeError):
            return tool_error("Invalid synthetic planning arguments.")
        try:
            _, receipt = await transport.receive(
                "POST", PLAN_PATH, "Synthetic planning", PLAN_ERRORS, submission=submission, success_status=200,
            )
            projection = project_receipt(receipt, request, raw, project_clocks)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                structuredContent=projection,
            )
        except loopback_error as exc:
            return tool_error(str(exc))
        except (ValueError, RecursionError):
            return tool_error("Synthetic planning returned an unexpected response schema.")
