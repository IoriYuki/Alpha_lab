"""Read the archived comparison of two fixed synthetic IC components."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Annotated, Any, Literal

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError

StudyKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,108}$")]
CampaignKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Counter = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
Unit = Annotated[int, Field(ge=0, le=1)]
One = Annotated[int, Field(ge=1, le=1)]
Two = Annotated[int, Field(ge=2, le=2)]
Zero = Annotated[int, Field(ge=0, le=0)]
Metric = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]
TOLERANCE = 1e-12
PLAN_V1 = "fixed-ic-component-v1"
PLAN_V2 = "fixed-ic-component-v2"
REPORT_V2 = "fixed-ic-component-comparison-v2"
REPORT_V3 = "fixed-ic-component-comparison-v3"
WORKER_LIMITS = {"scope": "per_arm_numeric_worker", "cpu_seconds": 5, "wall_seconds": 15, "max_workers": 1}
CPU_LIMIT_US = WORKER_LIMITS["cpu_seconds"] * 1_000_000
WALL_LIMIT_NS = WORKER_LIMITS["wall_seconds"] * 1_000_000_000
LIMIT_ERRORS = ("component_cpu_limit", "component_wall_limit")
CAMPAIGN_EVIDENCE_MISMATCH = "campaign_evidence_mismatch"
PERIOD_KEYS = ((1704153600, 1704157200, 3), (1704240000, 1704243600, 3))
PANEL_SOURCE = "examples/research/qlib/ic.synthetic.json"
PANEL_SHA = "04b81fe375e48a6daf9cf2dced2f8dd132026e3f6dff98e7c96e890e63bb18e7"
ENGINE_COMMITS = {
    "baseline": "2fb9380b342556ddb50a4b24e4fe8655d548b2b8",
    "current": "8a165037314818e6d6b93dc165841e5582063a74",
}
RDAGENT_COMMIT = "484776c211e4fbbeef03e0ec00d6bbee7362a4f4"
COVERAGE_COMPONENT = "rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator"
SOURCE_PATHS = (
    "third_party/rdagent/qlib.Dockerfile", "third_party/rdagent/eva_utils.py",
    "third_party/qlib/qlib/contrib/eva/alpha.py", "third_party/qlib/LICENSE",
    "workers/qlib_ic/calc_ic.py", "workers/qlib_ic/adapter.py",
    "integrations/rdagent_baseline/compare.py", "src/research_component.rs",
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
HTTP_ERRORS = {
    400: "Component study rejected the study key.",
    401: "Component study rejected the configured credential.",
    403: "Component study denied the configured grant.",
    404: "Component study not_found.",
    409: "Component study has conflicting archived evidence.",
    429: "Component study capacity exceeded.",
    503: "Component study is unavailable.",
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


RoundNumber = Annotated[int, Field(ge=1, le=3)]
GrantedCpu = Annotated[int, Field(ge=1, le=CPU_LIMIT_US)]
GrantedWall = Annotated[int, Field(ge=1, le=WALL_LIMIT_NS)]


class CampaignAllocation(Closed):
    schema_version: One
    scope: Literal["synthetic_ic_campaign_allocation"]
    campaign_key: CampaignKey
    campaign_sha256: Digest
    study_instance_sha256: Digest
    arm: Literal["baseline", "current"]
    round: RoundNumber
    cpu_limit_us: Annotated[int, Field(ge=CPU_LIMIT_US, le=CPU_LIMIT_US)]
    wall_limit_ns: Annotated[int, Field(ge=WALL_LIMIT_NS, le=WALL_LIMIT_NS)]
    max_rounds: Annotated[int, Field(ge=3, le=3)]
    prior_spent_cpu_us: Counter
    prior_spent_wall_ns: Counter
    allocated_cpu_us: GrantedCpu
    allocated_wall_ns: GrantedWall
    prior_evidence_sha256: Digest


def check_allocation(admission: dict[str, Any], fixture: str) -> CampaignAllocation:
    binding = CampaignAllocation.model_validate(admission["component_campaign"])
    arm = "baseline" if fixture == "component_baseline_v1" else "current"
    if (fixture not in ("component_baseline_v1", "component_current_v1")
            or admission["component_plan"]["policy_version"] != PLAN_V2
            or binding.arm != arm or binding.study_instance_sha256 != admission["study_instance_sha256"]
            or binding.prior_spent_cpu_us + binding.allocated_cpu_us != CPU_LIMIT_US
            or binding.prior_spent_wall_ns + binding.allocated_wall_ns != WALL_LIMIT_NS
            or binding.round == 1 and (
                binding.prior_spent_cpu_us != 0 or binding.prior_spent_wall_ns != 0
                or binding.prior_evidence_sha256 != canonical_sha([])
            )):
        raise ValueError("component campaign allocation mismatch")
    return binding


class PeriodIdentity(Closed):
    decision_utc_s: Counter
    label_end_utc_s: Counter
    sample_size: Annotated[int, Field(ge=3, le=3)]

    def key(self) -> tuple[int, int, int]:
        return self.decision_utc_s, self.label_end_utc_s, self.sample_size


class Period(PeriodIdentity):
    pearson_ic: Metric
    rank_ic: Metric


class Runtime(Closed):
    python: Literal["3.12.14"]
    numpy: Literal["2.3.5"]
    pandas: Literal["2.2.3"]
    scipy: Literal["1.17.0"]


def canonical_sha(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def checked_digest(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("component evidence digest is malformed")
    return value


def exact_json(actual: Any, expected: Any) -> bool:
    return canonical_sha(actual) == canonical_sha(expected)


def project_definition(definition: Any) -> dict[str, Any]:
    arm = "baseline" if definition.fixture == "component_baseline_v1" else "current"
    admission = definition.execution_admission
    plan = admission["component_plan"]
    version = plan["policy_version"]
    if version not in (PLAN_V1, PLAN_V2):
        raise ValueError("unknown component plan version")
    plan_hash = checked_digest(admission["component_plan_sha256"])
    instance = checked_digest(admission["study_instance_sha256"])
    documents = definition.inputs["documents"]
    if not isinstance(documents, list) or len(documents) != 1:
        raise ValueError("component input inventory mismatch")
    panel = documents[0]
    if not isinstance(panel, dict) or not isinstance(panel.get("content"), str):
        raise ValueError("component panel is not textual")
    original = panel["content"].encode("utf-8")
    source = {"slot": "panel", "source": PANEL_SOURCE, "sha256": PANEL_SHA, "bytes": len(original)}
    if (len(original) > 65_536 or hashlib.sha256(original).hexdigest() != PANEL_SHA
            or not exact_json(panel, {**source, "embedded_source_sha256": PANEL_SHA,
                                      "encoding": "utf-8", "content": panel["content"]})
            or definition.inputs["sha256"] != canonical_sha([panel])):
        raise ValueError("component panel binding mismatch")
    executor = definition.code["manifest"]["executable"]
    if executor["kind"] != "running_linux_executable_bytes":
        raise ValueError("component executor binding mismatch")
    sources = plan["sources"]
    if not isinstance(sources, list) or len(sources) != len(SOURCE_PATHS):
        raise ValueError("component source inventory mismatch")
    for path, source_pin in zip(SOURCE_PATHS, sources, strict=True):
        if (not isinstance(source_pin, dict) or set(source_pin) != {"path", "sha256", "bytes"}
                or source_pin["path"] != path or type(source_pin["bytes"]) is not int
                or not 1 <= source_pin["bytes"] <= 65_536):
            raise ValueError("component source pin mismatch")
        checked_digest(source_pin["sha256"])
    arms = {
        name: {"fixture": f"component_{name}_v1", "engine_commit": commit,
               "worker_sha256": checked_digest(plan["arms"][name]["worker_sha256"]),
               "coverage_component": COVERAGE_COMPONENT if name == "baseline" else None}
        for name, commit in ENGINE_COMMITS.items()
    }
    expected_plan = {
        "schema_version": 1, "scope": "synthetic_ic_component_plan", "policy_version": version,
        "engine": "qlib.calc_ic", "runtime": Runtime.model_validate(plan["runtime"]).model_dump(),
        "absolute_tolerance": TOLERANCE, "comparison_fields": ["pearson_ic", "rank_ic"],
        "periods": [{"decision_utc_s": decision, "label_end_utc_s": label, "sample_size": size}
                    for decision, label, size in PERIOD_KEYS],
        "rdagent_commit": RDAGENT_COMMIT,
        "executor": {"binary_sha256": checked_digest(executor["sha256"]),
                     "method": "fixed_python.run_component" if version == PLAN_V2 else "fixed_python.run"},
        "input": source, "arms": arms, "sources": sources, "max_recipe_attempts": 2, "max_retries": 0,
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
        "full_rdagent_workflow_executed": False,
    }
    if version == PLAN_V2:
        expected_plan["worker_limits"] = WORKER_LIMITS.copy()
    manifest = definition.recipe["manifest"]
    transformation = {
        "version": 1, "kind": "pinned_ic_component", "arm": arm, "input_slot": "panel",
        "component_plan_version": version, "engine": "qlib.calc_ic",
        "engine_commit": arms[arm]["engine_commit"], "worker_sha256": arms[arm]["worker_sha256"],
        "absolute_tolerance": TOLERANCE, "full_rdagent_workflow_executed": False,
    }
    expected_manifest = {"id": definition.fixture, "version": 1, "calculator": "research_component::evaluate",
                         "inputs_sha256": definition.inputs["sha256"], "transformation": transformation}
    if (plan_hash != canonical_sha(expected_plan) or not exact_json(plan, expected_plan)
            or definition.recipe["sha256"] != canonical_sha(expected_manifest)
            or not exact_json(manifest, expected_manifest)
            or admission["scope"] != "explicit_builtin_synthetic_recipe"
            or type(admission["units_per_attempt"]) is not int or admission["units_per_attempt"] != 1):
        raise ValueError("component plan or expression binding mismatch")
    projected_admission = {
        "scope": "explicit_builtin_synthetic_recipe", "units_per_attempt": 1,
        "requires_store_approval_and_budget_reservation": True, "scientific_execution_permitted": False,
        "study_instance_sha256": instance, "component_plan_sha256": plan_hash,
    }
    if "component_campaign" in admission:
        projected_admission["component_campaign"] = check_allocation(admission, definition.fixture).model_dump()
    return {"component": transformation, "plan": expected_plan, "execution_admission": projected_admission}


class Coverage(Closed):
    component: Literal["rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator"]
    rdagent_index_jaccard: Annotated[float, Field(ge=1, le=1)]
    expected_rows: Annotated[int, Field(ge=6, le=6)]
    candidate_rows: Annotated[int, Field(ge=6, le=6)]
    expected_duplicate_rows: Zero
    candidate_duplicate_rows: Zero
    missing_keys: Zero
    extra_keys: Zero
    exact_unique_roster_match: Literal[True]


class ArmResult(Closed):
    schema_version: One
    scope: Literal["synthetic_ic_component_arm"]
    status: Literal["computed"]
    arm: Literal["baseline", "current"]
    input_sha256: Digest
    engine: Literal["qlib.calc_ic"]
    engine_commit: Commit
    worker_sha256: Digest
    runtime: Runtime
    periods: Annotated[list[Period], Field(min_length=2, max_length=2)]
    coverage: Coverage | None
    full_rdagent_workflow_executed: Literal[False]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


def project_result(value: Any, transformation: dict[str, Any]) -> dict[str, Any]:
    result = ArmResult.model_validate(value)
    flags = {"full_rdagent_workflow_executed": False, "synthetic_only": True,
             "research_validated": False, "deployment_permitted": False}
    if (any(value[key] is not expected for key, expected in flags.items())
            or result.input_sha256 != PANEL_SHA
            or any(getattr(result, name) != transformation[name] for name in ("arm", "engine", "engine_commit", "worker_sha256"))
            or tuple(period.key() for period in result.periods) != PERIOD_KEYS
            or (result.coverage is not None) != (result.arm == "baseline")
            or result.coverage is not None and value["coverage"]["exact_unique_roster_match"] is not True):
        raise ValueError("component result binding mismatch")
    return result.model_dump()


def check_attempt_evidence(definition: Any, manifest: dict[str, Any]) -> None:
    plan = definition.execution_admission["component_plan"]
    error = manifest["error"]
    if error == CAMPAIGN_EVIDENCE_MISMATCH:
        if ("component_campaign" not in definition.execution_admission
                or manifest["status"] != "failed" or manifest["work_units"] != 0
                or manifest["started_at"] is not None or manifest["result_sha256"] is not None
                or "resource_usage" in manifest):
            raise ValueError("campaign evidence mismatch requires an unstarted failed attempt")
        check_allocation(definition.execution_admission, definition.fixture)
        return
    limited = error in LIMIT_ERRORS
    succeeded = manifest["status"] == "succeeded"
    if plan["policy_version"] != PLAN_V2:
        if limited:
            raise ValueError("component limit requires a v2 plan")
        return
    if not succeeded and not limited:
        return
    if (manifest["work_units"] != 1 or manifest["started_at"] is None
            or limited and (manifest["status"] != "failed" or manifest["result_sha256"] is not None)):
        raise ValueError("component resource evidence must bind a completed charged invocation")
    usage = manifest.get("resource_usage")
    workers = usage.get("subprocesses") if isinstance(usage, dict) else None
    if (not isinstance(workers, list) or len(workers) != 1
            or usage["method"] != "linux_rusage_thread_wait4"):
        raise ValueError("component resource evidence lacks a sole reaped worker")
    role = "baseline" if definition.fixture == "component_baseline_v1" else "current"
    cpu_limit, wall_limit = CPU_LIMIT_US, WALL_LIMIT_NS
    if "component_campaign" in definition.execution_admission:
        binding = check_allocation(definition.execution_admission, definition.fixture)
        cpu_limit, wall_limit = binding.allocated_cpu_us, binding.allocated_wall_ns
    check_worker_limits(workers[0], plan["arms"][role]["worker_sha256"], error, cpu_limit, wall_limit)


def check_worker_limits(worker: dict, pin: str, error: str | None,
                        cpu_limit: int = CPU_LIMIT_US, wall_limit: int = WALL_LIMIT_NS) -> None:
    """Check one supervised numerical process. Ledger work has a separate limit."""
    if (worker["worker_sha256"] != pin or worker["sequence"] != 1
            or worker["state"] != "exited" or type(worker["exit_code"]) is not int):
        raise ValueError("component resource evidence does not bind the approved worker")
    user, system = worker["user_cpu_us"], worker["system_cpu_us"]
    cpu_us = user + system if user is not None and system is not None else None
    wall_ns = worker["wall_ns"]
    if error not in LIMIT_ERRORS and (worker["exit_code"] != 0 or cpu_us is None or cpu_us >= cpu_limit
                                      or wall_ns is None or wall_ns >= wall_limit):
        raise ValueError("component success lacks worker measurements under the approved limits")
    if ((error == "component_cpu_limit" and (cpu_us is None or cpu_us < cpu_limit))
            or (error == "component_wall_limit" and (wall_ns is None or wall_ns < wall_limit))):
        raise ValueError("component limit cause lacks matching worker measurements")


class MetricDifference(Closed):
    baseline: Metric
    current: Metric
    absolute_difference: Annotated[float, Field(ge=0, le=2, allow_inf_nan=False)]
    direction_match: bool


class PeriodDifference(PeriodIdentity):
    pearson_ic: MetricDifference
    rank_ic: MetricDifference


class ResourceUsage(Closed):
    method: Literal["linux_rusage_thread_wait4"]
    wall_ns: Counter
    total_cpu_us: Counter | None


class ArmBudget(Closed):
    limit_units: One
    reserved_units: Unit
    spent_units: Unit


ArmReason = Literal["not_submitted", "key_occupied", "awaiting_approval", "queued", "running",
                    "blocked", "failed", "interrupted", "cancelled", "approval_expired",
                    "worker_build_mismatch", "lease_expired", "worker_failed", "service_restarted",
                    "owner_cancelled", "result_contract_mismatch", "component_cpu_limit", "component_wall_limit"]


class Arm(Closed):
    fixture: Literal["component_baseline_v1", "component_current_v1"]
    status: Literal["not_submitted", "unavailable", "awaiting_approval", "queued", "running",
                    "succeeded", "blocked", "failed", "interrupted", "cancelled"]
    reason: ArmReason | None
    run_id: RunId | None
    attempt: One | None
    definition_sha256: Digest | None
    manifest_sha256: Digest | None
    result_sha256: Digest | None
    engine_commit: Commit | None
    worker_sha256: Digest | None
    budget: ArmBudget | None
    resource_usage: ResourceUsage | None
    periods: Annotated[list[Period], Field(min_length=2, max_length=2)] | None


class Arms(Closed):
    baseline: Arm
    current: Arm


class AllocatedGrant(Closed):
    cpu_us: GrantedCpu
    wall_ns: GrantedWall


class CampaignArm(Arm):
    reason: ArmReason | Literal["campaign_evidence_mismatch"] | None
    allocated_grant: AllocatedGrant | None


class CampaignArms(Closed):
    baseline: CampaignArm
    current: CampaignArm


class CampaignPair(Closed):
    schema_version: One
    scope: Literal["synthetic_ic_component_campaign_pair"]
    campaign_key: CampaignKey
    campaign_sha256: Digest
    round: RoundNumber


class StudyBudget(Closed):
    limit_units: Two
    reserved_units: Annotated[int, Field(ge=0, le=2)]
    spent_units: Annotated[int, Field(ge=0, le=2)]
    retries: Zero


class Costs(Closed):
    model_calls: Zero
    paid_api_cost_usd: Zero
    data_downloads: Zero


class WorkerLimits(Closed):
    scope: Literal["per_arm_numeric_worker"]
    cpu_seconds: Annotated[int, Field(ge=5, le=5)]
    wall_seconds: Annotated[int, Field(ge=15, le=15)]
    max_workers: One


class ComponentStudy(Closed):
    schema_version: One
    scope: Literal["synthetic_ic_component_comparison"]
    policy_version: Literal["fixed-ic-component-comparison-v1", "fixed-ic-component-comparison-v2"]
    status: Literal["matched", "mismatched", "incomplete"]
    reason: Literal["metrics_differ", "arms_incomplete"] | None
    study_key: StudyKey
    study_instance_sha256: Digest
    plan_sha256: Digest
    input_sha256: Digest
    absolute_tolerance: Literal[1e-12]
    worker_limits: WorkerLimits | None = None
    arms: Arms
    periods: Annotated[list[PeriodDifference], Field(min_length=2, max_length=2)] | None
    budget: StudyBudget
    costs: Costs
    read_only: Literal[True]
    full_rdagent_workflow_executed: Literal[False]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class ComponentCampaignStudy(ComponentStudy):
    policy_version: Literal["fixed-ic-component-comparison-v3"]
    campaign: CampaignPair
    arms: CampaignArms


def check_arm(arm: Arm, bounded: bool) -> None:
    references = (arm.attempt, arm.manifest_sha256, arm.result_sha256)
    measurements = (arm.engine_commit, arm.worker_sha256, arm.periods)
    if arm.status in ("not_submitted", "unavailable"):
        if (arm.reason != ("not_submitted" if arm.status == "not_submitted" else "key_occupied")
                or any(item is not None for item in (*references, *measurements, arm.run_id,
                                                     arm.definition_sha256, arm.resource_usage, arm.budget))):
            raise ValueError("unregistered component arm exposes evidence")
        return
    if arm.run_id is None or arm.definition_sha256 is None or arm.budget is None:
        raise ValueError("component arm lacks a run binding")
    reserved, spent = arm.budget.reserved_units, arm.budget.spent_units
    if arm.reason == CAMPAIGN_EVIDENCE_MISMATCH and (
        not isinstance(arm, CampaignArm) or arm.status != "failed" or reserved != 0 or spent != 0
        or arm.resource_usage is not None
    ):
        raise ValueError("campaign evidence mismatch requires an unstarted failed arm")
    if arm.reason in LIMIT_ERRORS and (
        not bounded or arm.status != "failed" or spent != 1 or arm.resource_usage is None
    ):
        raise ValueError("component limit requires a measured failed attempt under v2")
    fixed_budget = {
        "awaiting_approval": (0, 0), "queued": (1, 0), "running": (0, 1),
        "succeeded": (0, 1), "blocked": (0, 1), "cancelled": (0, 0),
    }
    if (reserved + spent > 1 or arm.status in fixed_budget and (reserved, spent) != fixed_budget[arm.status]
            or arm.status in ("failed", "interrupted") and reserved != 0):
        raise ValueError("component arm budget mismatch")
    if arm.status in ("awaiting_approval", "queued", "running"):
        if (arm.reason != arm.status or arm.attempt != (None if arm.status == "awaiting_approval" else 1)
                or any(item is not None for item in (*references[1:], arm.resource_usage))):
            raise ValueError("component arm exposes unfinished evidence")
    elif (arm.attempt is None and arm.status != "cancelled"
          or (arm.attempt is None) != (arm.manifest_sha256 is None)
          or (arm.status in ("succeeded", "blocked")) != (arm.result_sha256 is not None)
          or arm.resource_usage is not None and (spent != 1 or arm.status not in ("succeeded", "blocked", "failed"))):
        raise ValueError("component arm lacks terminal evidence")
    if arm.status == "succeeded" and arm.reason is None:
        role = "baseline" if arm.fixture == "component_baseline_v1" else "current"
        if (any(item is None for item in measurements)
                or arm.engine_commit != ENGINE_COMMITS[role]
                or bounded and arm.resource_usage is None
                or tuple(period.key() for period in arm.periods) != PERIOD_KEYS):
            raise ValueError("component arm lacks measured periods")
    elif any(item is not None for item in measurements) or (
        arm.status == "succeeded" and arm.reason != "result_contract_mismatch"
    ) or arm.reason is None:
        raise ValueError("component arm exposes unsupported measurements")


def project_report(study_key: str, value: Any) -> dict[str, Any]:
    model = ComponentCampaignStudy if isinstance(value, dict) and value.get("policy_version") == REPORT_V3 else ComponentStudy
    report = model.model_validate(value)
    bounded = report.policy_version in (REPORT_V2, REPORT_V3)
    if (bounded and report.worker_limits is None) or (not bounded and "worker_limits" in report.model_fields_set):
        raise ValueError("component report has limits for the wrong version")
    baseline, current = report.arms.baseline, report.arms.current
    flags = {
        "read_only": True, "full_rdagent_workflow_executed": False,
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
    }
    if (report.study_key != study_key or any(value[key] is not expected for key, expected in flags.items())
            or report.input_sha256 != PANEL_SHA
            or baseline.fixture != "component_baseline_v1" or current.fixture != "component_current_v1"
            or baseline.run_id is not None and baseline.run_id == current.run_id):
        raise ValueError("component comparison binding mismatch")
    arms = (baseline, current)
    for arm in arms:
        check_arm(arm, bounded)
    if isinstance(report, ComponentCampaignStudy):
        if study_key != f"{report.campaign.campaign_key}.r{report.campaign.round}":
            raise ValueError("component campaign pair key mismatch")
        for arm in (report.arms.baseline, report.arms.current):
            grant = arm.allocated_grant
            if (grant is None) != (arm.run_id is None):
                raise ValueError("component campaign allocation requires a registered arm")
            if grant is None:
                continue
            if report.campaign.round == 1 and (grant.cpu_us, grant.wall_ns) != (CPU_LIMIT_US, WALL_LIMIT_NS):
                raise ValueError("first component round must have the full allocation")
            usage = arm.resource_usage
            if usage is not None and (
                arm.reason == "component_cpu_limit" and usage.total_cpu_us is not None and usage.total_cpu_us < grant.cpu_us
                or arm.reason == "component_wall_limit" and usage.wall_ns < grant.wall_ns
            ):
                raise ValueError("component campaign limit is inconsistent with measured usage")
    if all(arm.status in ("not_submitted", "unavailable") for arm in arms):
        raise ValueError("component comparison lacks registered arms")
    for field in ("reserved_units", "spent_units"):
        if getattr(report.budget, field) != sum(getattr(arm.budget, field) for arm in arms if arm.budget):
            raise ValueError("component comparison budget mismatch")
    if baseline.periods is None or current.periods is None:
        if (report.status, report.reason, report.periods) != ("incomplete", "arms_incomplete", None):
            raise ValueError("incomplete component comparison cannot have differences")
    else:
        if report.periods is None or any(arm.status != "succeeded" for arm in arms):
            raise ValueError("component comparison lacks completed periods")
        matched = True
        for left, right, diff in zip(baseline.periods, current.periods, report.periods, strict=True):
            if left.key() != right.key() or diff.key() != left.key() or left.label_end_utc_s <= left.decision_utc_s:
                raise ValueError("component period identity mismatch")
            for name in ("pearson_ic", "rank_ic"):
                a, b, observed = getattr(left, name), getattr(right, name), getattr(diff, name)
                difference = abs(a - b)
                direction_match = (a > 0) == (b > 0) and (a < 0) == (b < 0)
                if (observed.baseline != a or observed.current != b or observed.direction_match != direction_match
                        or not math.isclose(observed.absolute_difference, difference, rel_tol=1e-12, abs_tol=0.0)):
                    raise ValueError("component difference mismatch")
                matched &= difference <= TOLERANCE
        if (report.status, report.reason) != (("matched", None) if matched else ("mismatched", "metrics_differ")):
            raise ValueError("component comparison outcome mismatch")
    return report.model_dump(exclude={"worker_limits"} if not bounded else None)


def register_tool(server: Any, transport: Any, *, loopback_error: type[Exception], tool_error: Any) -> None:
    @server.tool(annotations=READ_ONLY)
    async def get_component_comparison(study_key: StudyKey) -> CallToolResult:
        """Read the two archived synthetic IC component attempts owned by this grant."""
        try:
            _, value = await transport.receive(
                "POST", "/v1/workspace/research/runs/component-study", "Component study", HTTP_ERRORS,
                submission={"study_key": study_key}, success_status=200,
            )
            output = project_report(study_key, value)
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(output, ensure_ascii=False))],
                                  structuredContent=output)
        except loopback_error as error:
            return tool_error(str(error))
        except (ValidationError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            return tool_error("Component study returned invalid or unbound evidence.")
