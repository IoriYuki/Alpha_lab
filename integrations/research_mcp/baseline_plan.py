"""Closed schemas and byte bindings for the read-only Rust baseline plan check."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, Strict


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Commit = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
Time = Annotated[int, Strict(), Field(ge=0, le=253402300799)]
ComparisonMode = Literal["fixed_resource", "fixed_attempts"]
Denominator = Literal["cpu_seconds", "attempts"]
SOURCE_PATHS = {
    "universe_query_sha256":"examples/research/universe/query.synthetic.json",
    "snapshot_sha256":"examples/research/asof/snapshot.synthetic.json",
    "roster_sha256":"examples/research/universe/roster.synthetic.json",
    "rdagent_dockerfile_sha256":"third_party/rdagent/qlib.Dockerfile",
    "rights_evidence_sha256":"examples/research/source-admission/rights.synthetic.json",
    "historical_membership_evidence_sha256":"examples/research/source-admission/historical-membership.synthetic.json",
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Data(Closed):
    snapshot_sha256: Digest | None = None
    roster_sha256: Digest | None = None
    cutoff_utc_s: Time | None = None
    use_at_utc_s: Time | None = None


class Engine(Closed):
    rdagent_commit: Commit | None = None
    qlib_commit: Commit | None = None
    dockerfile_sha256: Digest | None = None


class Window(Closed):
    start_utc_s: Time | None = None
    end_utc_s: Time | None = None


class Windows(Closed):
    search: Window | None = None
    validation: Window | None = None
    holdout: Window | None = None
    label_horizon_seconds: Time | None = None
    holdout_labels_until_utc_s: Time | None = None


class Budget(Closed):
    max_attempts: Annotated[int, Strict(), Field(ge=0, le=100000)] | None = None
    max_retries: Annotated[int, Strict(), Field(ge=0, le=100000)] | None = None
    max_cpu_seconds: Annotated[int, Strict(), Field(ge=0, le=31536000)] | None = None
    max_wall_seconds: Annotated[int, Strict(), Field(ge=0, le=31536000)] | None = None
    max_model_calls: Annotated[int, Strict(), Field(ge=0, le=1000000000)] | None = None
    max_paid_micro_usd: Annotated[int, Strict(), Field(ge=0, le=9007199254740991)] | None = None


class Arm(Closed):
    data: Data | None = None
    engine: Engine | None = None
    windows: Windows | None = None
    budget: Budget | None = None


class Arms(Closed):
    unmodified_rdagent: Arm | None = None
    alphalab: Arm | None = None


class Plan(Closed):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    mode: Literal["synthetic_baseline_plan"]
    comparison_mode: ComparisonMode | None = None
    primary_denominator: Denominator | None = None
    arms: Arms | None = None


class Check(Closed):
    field: Annotated[str, Field(pattern=r"^/[a-z_][a-z0-9_/]{0,159}$")]
    status: Literal["pass", "blocked"]
    reason: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,128}$")] | None


class SourceHashes(Closed):
    universe_query_sha256: Digest
    snapshot_sha256: Digest
    roster_sha256: Digest
    rdagent_dockerfile_sha256: Digest
    rights_evidence_sha256: Digest
    historical_membership_evidence_sha256: Digest


class Admission(Closed):
    status: Literal["ready", "blocked"]
    query_sha256: Digest
    panel_sha256: Digest | None


class Admissions(Closed):
    unmodified_rdagent: Admission | None
    alphalab: Admission | None


class Receipt(Closed):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    scope: Literal["synthetic_baseline_plan_check"]
    policy_version: Literal["synthetic-baseline-plan-v1"]
    status: Literal["matched", "blocked"]
    input_sha256: Digest
    plan_sha256: Digest
    comparison_mode: ComparisonMode | None
    primary_denominator: Denominator | None
    checks: Annotated[list[Check], Field(min_length=1, max_length=128)]
    source_hashes: SourceHashes
    admissions: Admissions
    limitations: Annotated[list[Annotated[str, Field(min_length=1, max_length=2048)]], Field(min_length=1, max_length=20)]
    synthetic_only: Literal[True]
    controlled_study_executed: Literal[False]
    market_holdout_sealed: Literal[False]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode("utf-8")


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def validate_plan(value: Any) -> None:
    # Validate only the closed wire types. Rust owns admission and comparison rules.
    Plan.model_validate(value)


# This is a closed wire-field inventory, not an independent policy evaluator.
# A matched receipt must carry each named check; a mere number of checks is not evidence.
SECTION_LEAVES = {
    "data": tuple(Data.model_fields),
    "engine": tuple(Engine.model_fields),
    "windows": (
        "search/start_utc_s", "search/end_utc_s",
        "validation/start_utc_s", "validation/end_utc_s",
        "holdout/start_utc_s", "holdout/end_utc_s",
        "label_horizon_seconds", "holdout_labels_until_utc_s",
    ),
    "budget": tuple(Budget.model_fields),
}
ARM_CHECKS = {
    "data/snapshot_sha256", "data/roster_sha256", "data/use_at_utc_s",
    *("data/source_admission/" + gate for gate in
      ("source_rights", "roster_rights", "historical_membership", "pit_inputs")),
    *("engine/" + leaf for leaf in Engine.model_fields),
    *("windows/" + stage for stage in ("search", "validation", "holdout")),
    *("windows/" + stage + "/historical_bounds" for stage in ("search", "validation", "holdout")),
    "windows/panel_cutoff_before_search", "windows/label_horizon_seconds",
    *("windows/" + stage + "/label_boundary" for stage in ("search", "validation", "holdout")),
    *("budget/" + leaf for leaf in Budget.model_fields),
    "budget/retry_within_attempts",
}
REQUIRED_MATCHED_FIELDS = {
    "/primary_denominator",
    *(f"/arms/{arm}/{field}" for arm in Arms.model_fields for field in ARM_CHECKS),
    *(f"/comparison/{section}" for section in SECTION_LEAVES),
}
ALLOWED_FIELDS = REQUIRED_MATCHED_FIELDS | {
    "/comparison_mode",
    *(f"/arms/{arm}" for arm in Arms.model_fields),
    *(f"/arms/{arm}/{section}" for arm in Arms.model_fields for section in SECTION_LEAVES),
    *(f"/arms/{arm}/{section}/{leaf}" for arm in Arms.model_fields
      for section, leaves in SECTION_LEAVES.items() for leaf in leaves),
    *(f"/comparison/{section}/{leaf}" for section, leaves in SECTION_LEAVES.items() for leaf in leaves),
}


def project_receipt(value: Any, plan: dict[str, Any], raw: bytes, sources: dict[str, bytes]) -> dict[str, Any]:
    receipt = Receipt.model_validate(value)
    expected_sources = {name:sha(content) for name,content in sources.items()}
    checks = receipt.checks
    fields = {check.field for check in checks}
    matched = all(check.status == "pass" for check in checks)
    if (receipt.input_sha256 != sha(raw) or receipt.plan_sha256 != sha(canonical_bytes(plan))
            or receipt.comparison_mode != plan.get("comparison_mode")
            or receipt.primary_denominator != plan.get("primary_denominator")
            or receipt.source_hashes.model_dump() != expected_sources
            or len(fields) != len(checks)
            or not fields <= ALLOWED_FIELDS
            or (matched and fields != REQUIRED_MATCHED_FIELDS)
            or any((check.status == "pass") != (check.reason is None) for check in checks)
            or (receipt.status == "matched") != matched
            or value["synthetic_only"] is not True
            or any(value[key] is not False for key in
                   ("controlled_study_executed","market_holdout_sealed","research_validated","deployment_permitted"))):
        raise ValueError("The baseline receipt is inconsistent with its input and fixed sources.")
    for name in ("unmodified_rdagent","alphalab"):
        admission = getattr(receipt.admissions,name)
        if matched and (admission is None or admission.status != "ready"):
            raise ValueError("A matched plan is missing its source admission.")
        if admission is None:
            continue
        arm = (plan.get("arms") or {}).get(name) or {}
        data = arm.get("data") or {}
        if (any(data.get(field) is None for field in ("snapshot_sha256","roster_sha256","cutoff_utc_s","use_at_utc_s"))
                or data["snapshot_sha256"] != expected_sources["snapshot_sha256"]
                or data["roster_sha256"] != expected_sources["roster_sha256"]
                or (admission.status == "ready") != (admission.panel_sha256 is not None)):
            raise ValueError("The source admission is unbound to its arm.")
        query = json.loads(sources["universe_query_sha256"])
        query["cutoff_utc_s"] = data["cutoff_utc_s"]
        if admission.query_sha256 != sha(canonical_bytes(query)):
            raise ValueError("The source admission query digest is unbound.")
    return receipt.model_dump()
