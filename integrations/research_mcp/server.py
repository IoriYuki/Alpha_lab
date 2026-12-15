"""Local stdio MCP adapter for fixed replays, catalog reads, runs, and audits."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import ipaddress
import json
import math
import os
import re
import signal
import stat
import sys
import unicodedata
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, BinaryIO, Literal, Self, get_args

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import Settings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, Strict, ValidationError, model_validator


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "examples" / "research"
WEIGHTED_SOURCE_PATHS = {
    "query": "examples/research/factor-recipe/query.generated.json",
    "roster": "examples/research/pit-ic/roster.synthetic.json",
    "scores": "examples/research/factor-recipe/scores.generated.json",
    "prices": "examples/research/pit-ic/prices.synthetic.json",
    "raw_signals": "examples/research/factor-recipe/raw-signals.synthetic.json",
    "base_query": "examples/research/pit-ic/query.synthetic.json",
    "formula": "examples/research/factor-recipe/formula.generated.json",
    "lineage": "examples/research/factor-recipe/lineage.generated.json",
}
PORTFOLIO_STUDY_ARMS = {
    "portfolio_study_baseline_v1": "baseline",
    "portfolio_study_candidate_v1": "candidate",
}
PORTFOLIO_FIXTURES = {"portfolio_v1", *PORTFOLIO_STUDY_ARMS}
GRID_POINTS = {
    "factor_grid_11_v1": ("w11", {"left_weight": 1, "right_weight": 1}),
    "factor_grid_22_v1": ("w22", {"left_weight": 2, "right_weight": 2}),
    "factor_grid_12_v1": ("w12", {"left_weight": 1, "right_weight": 2}),
}
GENERATED_FACTOR_FIXTURES = {"weighted_difference_v1", *GRID_POINTS}


def weighted_source_paths(fixture: str) -> dict[str, str]:
    paths = dict(WEIGHTED_SOURCE_PATHS)
    if fixture in GRID_POINTS and GRID_POINTS[fixture][0] != "w11":
        point = GRID_POINTS[fixture][0]
        for slot in ("query", "scores", "formula", "lineage"):
            paths[slot] = f"examples/research/factor-recipe/{slot}.{point}.generated.json"
    return paths


def portfolio_study_source_paths(fixture: str) -> dict[str, str]:
    directory = "examples/research/portfolio-study/"
    return {
        "query": directory + "query." + PORTFOLIO_STUDY_ARMS[fixture] + ".generated.json",
        **{slot: directory + slot + ".generated.json" for slot in
           ("roster1", "roster2", "roster3", "scores", "quotes")},
        "plan": directory + "plan.synthetic.json",
        "observations": directory + "observations.synthetic.json",
    }

MAX_QUERY_BYTES = 65_536
MAX_INPUT_BYTES = 512 * 1024
MAX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_STDERR_BYTES = 4096
COMMAND_TIMEOUT = 30
MAX_CONCURRENT_CALLS = 2
LOOPBACK_TIMEOUT = 5
MAX_LOOPBACK_BYTES = 512 * 1024
MAX_AUDIT_WIRE_BYTES = 2 * 1024 * 1024
MAX_AUDIT_ARCHIVE_BYTES = 512 * 1024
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
RESEARCH_READ_FIELDS = {
    "check_data_admission": {"input"},
    "list_datasets": set(),
    "get_backtest_results": {"run_id", "attempt"},
}
CANCEL_FIELDS = {"run_id", "definition_sha256", "expected_attempt"}
PLANNING_FIELDS = {"budget_units", "candidates"}
HISTORY_FIELDS = {
    "search_research": {"query", "fixture", "status", "limit", "cursor", "match_mode"},
    "compare_factors": {"left", "right"},
    "search_factor_history": {"anchor", "match_on", "status", "limit", "cursor"},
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
AUDIT_FIELDS = {
    "get_audit_evidence": {"review_id"},
    "verify_research_attempt": {"review_id", "definition_sha256", "manifest_sha256"},
}
REVIEWS_PATH = "/v1/workspace/research/reviews"
AUDIT_HTTP_ERRORS = {
    400: "Research audit rejected the input.",
    401: "Research audit rejected the configured credential.",
    403: "Research audit denied the configured grant.",
    404: "Research audit assignment not_found.",
    409: "Research audit evidence conflicts with the assigned review.",
    429: "Research audit capacity exceeded.",
    503: "Research audit is unavailable.",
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
AuditDigest = Annotated[str, Strict(), Field(pattern=r"^[a-f0-9]{64}$")]
RunFixture = Literal["pit_ic_v1", "portfolio_v1", "pit_ic_late_v1", "weighted_difference_v1",
                     "portfolio_study_baseline_v1", "portfolio_study_candidate_v1",
                     "factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1"]
ComponentFixture = Literal["component_baseline_v1", "component_current_v1"]
OrderFixture = Literal["order_reference_v1", "order_zero_capacity_v1", "order_missing_ask_v1"]
ORDER_FIXTURES = {"order_reference_v1", "order_zero_capacity_v1", "order_missing_ask_v1"}
OptimizerFixture = Literal["optimizer_gmv_v1", "optimizer_mvo_v1", "optimizer_tight_turnover_v1",
                           "optimizer_tight_concentration_v1", "optimizer_fee_shortfall_v1",
                           "optimizer_zero_capacity_v1", "optimizer_late_quote_v1", "optimizer_infeasible_v1"]
OPTIMIZER_FIXTURES = frozenset(get_args(OptimizerFixture))
PORTFOLIO_CASES = ORDER_FIXTURES | OPTIMIZER_FIXTURES
SyntheticRunFixture = RunFixture | ComponentFixture | OrderFixture | OptimizerFixture
COMPONENT_SUFFIX = {"component_baseline_v1": ".ic_baseline", "component_current_v1": ".ic_current"}
COMPONENT_KEY = re.compile(r"[A-Za-z0-9._:-]{1,108}")
ComponentCampaignKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]
RunBudget = Annotated[int, Strict(), Field(ge=1, le=10)]
ReadAttempt = Annotated[int, Strict(), Field(ge=1, le=30)]
RunKey = Annotated[str, Strict(), Field(pattern=r"^[A-Za-z0-9._:-]{1,120}$")]
RunQuestion = Annotated[str, Strict(), Field(min_length=1, max_length=500)]
RunStatus = Literal["awaiting_approval", "queued", "running", "succeeded", "blocked", "failed", "interrupted", "cancelled"]
AttemptStatus = Literal["succeeded", "blocked", "failed", "interrupted", "cancelled"]
HistoryQuery = Annotated[str, Strict(), Field(min_length=1, max_length=200)]
HistoryLimit = Annotated[int, Strict(), Field(ge=1, le=20)]
HistoryCursor = Annotated[str, Strict(), Field(
    pattern=r"^history-v1:[a-f0-9]{64}(?::[a-f0-9]{32}:(?:[1-9]|[12][0-9]|30)){2}$",
)]
FactorHistoryCursor = Annotated[str, Strict(), Field(
    pattern=r"^factor-history-v1:[a-f0-9]{64}(?::[a-f0-9]{32}:(?:[1-9]|[12][0-9]|30)){2}$",
)]
HistoryMatchMode = Literal["literal", "related"]
FactorMatchOn = Literal["factor_and_data", "factor"]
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


class AdmissionGate(CatalogProjection):
    id: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,80}$")]
    status: Literal["pass", "fail", "blocked"]
    message: Annotated[str, Field(min_length=1, max_length=1024)]


class AdmissionMetrics(CatalogProjection):
    net_return: None
    out_of_sample_return: None
    max_drawdown: None
    capacity: None
    factor_redundancy: None
    marginal_contribution: None


class AdmissionCompleteness(CatalogProjection):
    passed: Annotated[int, Field(ge=0, le=15)]
    total: Literal[15]
    ratio: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    scope: Literal["synthetic_assertions"]


class AdmissionF1(CatalogProjection):
    status: Literal["not_supplied", "blocked", "pass"]
    mean: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None


class AdmissionReceipt(CatalogProjection):
    schema_version: Literal[1]
    provenance: Literal["RECONSTRUCTED_FROM_CHAT"]
    scope: Literal["synthetic_contract_check"]
    policy_version: Literal["research-preflight-v1"]
    request_sha256: CatalogHash
    candidate_id: Annotated[str, Field(min_length=1, max_length=80)]
    contract_status: Literal["pass", "fail", "blocked"]
    status: Literal["research_candidate", "validation_failed", "data_blocked"]
    validated: Literal[False]
    deployment_permitted: Literal[False]
    gates: Annotated[list[AdmissionGate], Field(min_length=22, max_length=23)]
    metrics: AdmissionMetrics
    evidence_completeness: AdmissionCompleteness
    f1_adv60: AdmissionF1
    limitations: Annotated[list[Annotated[str, Field(max_length=2048)]], Field(min_length=1, max_length=20)]


SourceAdmissionTime = Annotated[int, Strict(), Field(ge=0, le=253402300799)]


class SourceAdmissionInput(CatalogProjection):
    mode: Literal["synthetic_source_admission"]
    use_at_utc_s: SourceAdmissionTime
    cutoff_utc_s: SourceAdmissionTime


class SourceAdmissionGate(CatalogProjection):
    id: Literal["source_rights", "roster_rights", "historical_membership", "pit_inputs"]
    status: Literal["pass", "blocked"]
    reason: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,128}$")] | None


class SourceAdmissionInputs(CatalogProjection):
    query_sha256: CatalogHash
    roster_sha256: CatalogHash
    snapshot_sha256: CatalogHash


class SourceAdmissionEvidence(CatalogProjection):
    rights_sha256: CatalogHash
    historical_membership_sha256: CatalogHash


class SourceAdmissionCounts(CatalogProjection):
    expected_members: Annotated[int, Strict(), Field(ge=0, le=4096)] | None
    provided_members: Annotated[int, Strict(), Field(ge=0, le=4096)] | None
    required_observations: Annotated[int, Strict(), Field(ge=0, le=8192)] | None
    selected_observations: Annotated[int, Strict(), Field(ge=0, le=8192)] | None


class SourceAdmissionReceipt(CatalogProjection):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    scope: Literal["synthetic_source_admission"]
    policy_version: Literal["synthetic-source-admission-v1"]
    status: Literal["ready", "blocked"]
    use_at_utc_s: SourceAdmissionTime
    cutoff_utc_s: SourceAdmissionTime
    gates: Annotated[list[SourceAdmissionGate], Field(min_length=4, max_length=4)]
    inputs: SourceAdmissionInputs
    evidence: SourceAdmissionEvidence
    counts: SourceAdmissionCounts
    panel_sha256: CatalogHash | None
    synthetic_only: Literal[True]
    real_data_admitted: Literal[False]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class WeightedParameters(CatalogProjection):
    left_weight: Annotated[int, Strict(), Field(ge=1, le=2)]
    right_weight: Annotated[int, Strict(), Field(ge=1, le=2)]


class StudyBudget(CatalogProjection):
    max_replay_invocations: Annotated[int, Strict(), Field(ge=2, le=2)]
    max_retries: Annotated[int, Strict(), Field(ge=0, le=0)]
    max_model_calls: Annotated[int, Strict(), Field(ge=0, le=0)]
    max_paid_api_cost_usd: Annotated[int, Strict(), Field(ge=0, le=0)]


class StudySplitEvidence(CatalogProjection):
    clock_source: Literal["declared_synthetic_clocks"]
    historical_preregistration_verified: Literal[False]
    independently_sealed_holdout_verified: Literal[False]


class DatasetDocument(CatalogProjection):
    slot: Literal["query", "roster", "roster1", "roster2", "roster3", "scores", "prices", "quotes", "raw_signals", "base_query", "formula", "lineage", "plan", "observations"]
    source: Annotated[str, Field(pattern=r"^examples/research/(?:(?:pit-ic|portfolio)/(?:query|roster|roster1|roster2|roster3|scores|prices|quotes)\.synthetic|factor-recipe/(?:raw-signals\.synthetic|(?:query|scores|formula|lineage)(?:\.w(?:22|12))?\.generated)|portfolio-study/(?:(?:plan|observations)\.synthetic|(?:query\.(?:baseline|candidate)|roster[123]|scores|quotes)\.generated))\.json$")]
    source_bytes: Annotated[int, Field(ge=1, le=MAX_INPUT_BYTES)]
    source_sha256: CatalogHash
    fixture_document_bytes: Annotated[int, Field(ge=1, le=MAX_INPUT_BYTES)]
    fixture_document_sha256: CatalogHash
    materialization: Literal["embedded_original", "embedded_generated_reference", "derived_in_memory"]


class DatasetDerivation(CatalogProjection):
    version: Literal[1]
    kind: Literal["first_score_received_after_decision"]
    base_fixture: Literal["pit_ic_v1"]
    record_index: Literal[0]
    received_at_utc_s: Annotated[int, Field(ge=0, le=253402300799)]
    serialization: Literal["single_literal_replacement_preserving_other_source_bytes"]
    query_digest_rebound: Literal[True]


class WeightedDatasetDerivation(CatalogProjection):
    version: Annotated[int, Strict(), Field(ge=1, le=1)]
    kind: Literal["weighted_raw_difference"]
    formula_version: Literal["weighted-raw-difference-v1"]
    formula_slot: Literal["formula"]
    raw_slot: Literal["raw_signals"]
    base_query_slot: Literal["base_query"]
    generated_slots: Annotated[list[Literal["query", "scores", "formula", "lineage"]], Field(min_length=4, max_length=4)]
    parameters: WeightedParameters
    factor_sha256: CatalogHash
    ast_sha256: CatalogHash
    parameters_sha256: CatalogHash
    creator_source_sha256: CatalogHash
    adapter_sha256: CatalogHash
    generator_worker_sha256: CatalogHash
    generation_input_sha256: CatalogHash
    generation_policy: Literal["recompute_after_approval_require_exact_frozen_outputs"]
    clock_semantics: Literal["synthetic_maximum_input_availability_not_historical_publication"]
    budget_units_per_attempt: Annotated[int, Strict(), Field(ge=1, le=1)]


class GridDatasetDerivation(WeightedDatasetDerivation):
    kind: Literal["fixed_grid_weighted_difference"]
    grid_member: Literal["w11", "w22", "w12"]
    grid_policy_version: Literal["fixed-weighted-difference-grid-v1"]


class StudyDatasetDerivation(CatalogProjection):
    version: Annotated[int, Strict(), Field(ge=1, le=1)]
    kind: Literal["fixed_portfolio_study_arm"]
    study_version: Literal["fixed-synthetic-portfolio-overlay-v1"]
    arm: Literal["baseline", "candidate"]
    score_field: Literal["baseline", "baseline_plus_fixed_overlay"]
    plan_slot: Literal["plan"]
    observations_slot: Literal["observations"]
    plan_sha256: CatalogHash
    observations_sha256: CatalogHash
    preparer_source: Literal["integrations/portfolio_study/compare.py"]
    preparer_source_sha256: CatalogHash
    generated_slots: Annotated[list[Literal["query", "roster1", "roster2", "roster3", "scores", "quotes"]], Field(min_length=6, max_length=6)]
    generation_policy: Literal["fixed_prepare_references_verified_against_pinned_originals"]
    replay_policy: Literal["one_selected_arm_only_no_other_arm_or_retry"]
    budget_units_per_attempt: Annotated[int, Strict(), Field(ge=1, le=1)]
    arm_limit_units: Annotated[int, Strict(), Field(ge=1, le=1)]
    study_budget: StudyBudget
    split_evidence: StudySplitEvidence


class DatasetMetadata(CatalogProjection):
    fixture: RunFixture
    kind: Literal["registered_synthetic_fixture"]
    documents: Annotated[list[DatasetDocument], Field(min_length=4, max_length=8)]
    derivation: DatasetDerivation | WeightedDatasetDerivation | GridDatasetDerivation | StudyDatasetDerivation | None
    coverage: Annotated[str, Field(min_length=1, max_length=1024)]
    real_data_rights: Literal["not_assessed"]
    real_data_coverage: None


class DatasetCatalog(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["registered_synthetic_dataset_metadata"]
    datasets: Annotated[list[DatasetMetadata], Field(min_length=3, max_length=9)]
    real_data_catalog: Literal[False]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]
    limitations: Annotated[list[Annotated[str, Field(max_length=2048)]], Field(min_length=1, max_length=20)]


class HistoryAttempt(CatalogProjection):
    run_id: RunId
    attempt: Annotated[int, Field(ge=1, le=30)]


class FactorHistoryRun(CatalogProjection):
    run_id: RunId


class FactorHistoryFixture(CatalogProjection):
    fixture: RunFixture


FactorHistoryAnchor = FactorHistoryRun | FactorHistoryFixture


class FactorHistoryInputField(CatalogProjection):
    op: Literal["input_field"]
    source_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
    field: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]


class WeightedInputField(CatalogProjection):
    op: Literal["input_field"]
    source_id: Literal["SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE"]
    field: Literal["raw_a", "raw_b"]


class WeightedTerm(CatalogProjection):
    op: Literal["multiply"]
    parameter: Literal["left_weight", "right_weight"]
    input: WeightedInputField


class WeightedAst(CatalogProjection):
    op: Literal["subtract"]
    left: WeightedTerm
    right: WeightedTerm


class WeightedFormula(CatalogProjection):
    version: Literal["weighted-raw-difference-v1"]
    ast: WeightedAst
    parameters: WeightedParameters
    ast_sha256: CatalogHash
    parameters_sha256: CatalogHash
    factor_sha256: CatalogHash


class WeightedQuery(CatalogProjection):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    mode: Literal["synthetic_pit_ic"]
    universe_id: Literal["SYNTHETIC_PIT_IC_UNIVERSE"]
    roster_source_id: Literal["SYNTHETIC_PIT_ROSTER_SOURCE"]
    roster_sha256: CatalogHash
    score_source_id: Annotated[str, Field(pattern=r"^SYNTHETIC_FACTOR_RECIPE_SCORE_[a-f0-9]{64}$")]
    score_snapshot_sha256: CatalogHash
    price_source_id: Literal["SYNTHETIC_PIT_PRICE_SOURCE"]
    price_snapshot_sha256: CatalogHash
    score_field: Literal["generated_weighted_difference"]
    score_period_end_utc_s: Annotated[int, Field(ge=0, le=253402300799)]
    decision_utc_s: Annotated[int, Field(ge=0, le=253402300799)]
    label_end_utc_s: Annotated[int, Field(ge=0, le=253402300799)]
    evaluation_utc_s: Annotated[int, Field(ge=0, le=253402300799)]


StudyTime = Annotated[int, Strict(), Field(ge=0, le=253402300799)]
StudyInteger = Annotated[int, Strict(), Field(ge=0, le=9007199254740991)]


class StudySchedule(CatalogProjection):
    score_period_end_utc_s: StudyTime
    decision_utc_s: StudyTime
    execution_utc_s: StudyTime


class StudyQueryPeriod(StudySchedule):
    roster_sha256: CatalogHash


class StudyDevelopment(CatalogProjection):
    from_utc_s: StudyTime
    until_utc_s: StudyTime
    score_period_ends_utc_s: Annotated[list[StudyTime], Field(min_length=1, max_length=8)]


class StudyHoldout(CatalogProjection):
    from_utc_s: StudyTime
    until_utc_s: StudyTime
    periods: Annotated[list[StudySchedule], Field(min_length=3, max_length=3)]
    liquidation_utc_s: StudyTime


class StudySelection(CatalogProjection):
    top_k: Annotated[int, Strict(), Field(ge=1, le=4)]
    baseline_score: Literal["baseline"]
    candidate_score: Literal["baseline_plus_fixed_overlay"]
    candidate_overlay_weight: Annotated[int, Strict(), Field(ge=1, le=1)]
    engine_ranking: Literal["score_descending_then_instrument_ascending"]


class StudyAccount(CatalogProjection):
    initial_cash_minor: Annotated[int, Strict(), Field(ge=1, le=9007199254740991)]
    lot_size: Annotated[int, Strict(), Field(ge=1, le=9007199254740991)]
    lots: Annotated[int, Strict(), Field(ge=1, le=9007199254740991)]
    buy_fee_bps: Annotated[int, Strict(), Field(ge=0, le=10000)]
    sell_fee_bps: Annotated[int, Strict(), Field(ge=0, le=10000)]
    minimum_fee_minor: StudyInteger


class StudyPlan(CatalogProjection):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    mode: Literal["synthetic_portfolio_marginal_study"]
    plan_id: Literal["fixed-synthetic-portfolio-overlay-v1"]
    observations_sha256: CatalogHash
    development: StudyDevelopment
    rules_frozen_utc_s: StudyTime
    holdout: StudyHoldout
    members: Annotated[list[Annotated[str, Field(pattern=r"^STUDY_SYNTHETIC_[A-Z0-9_]{1,32}$")]], Field(min_length=2, max_length=8)]
    selection: StudySelection
    account: StudyAccount
    budget: StudyBudget
    declared_scope: Literal["predeclared_synthetic_holdout_no_fit_or_parameter_search"]
    primary_endpoint: Literal["candidate_net_pnl_minus_baseline_net_pnl"]


class StudyQuery(StudyAccount):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    mode: Literal["synthetic_portfolio_replay"]
    universe_id: Literal["SYNTHETIC_PORTFOLIO_STUDY_UNIVERSE"]
    roster_source_id: Literal["SYNTHETIC_PORTFOLIO_STUDY_ROSTER"]
    score_source_id: Literal["SYNTHETIC_PORTFOLIO_STUDY_SCORES"]
    score_snapshot_sha256: CatalogHash
    quote_source_id: Literal["SYNTHETIC_PORTFOLIO_STUDY_QUOTES"]
    quote_snapshot_sha256: CatalogHash
    score_field: Literal["baseline", "baseline_plus_fixed_overlay"]
    top_k: Annotated[int, Strict(), Field(ge=1, le=4)]
    periods: Annotated[list[StudyQueryPeriod], Field(min_length=3, max_length=3)]
    liquidation_utc_s: StudyTime
    rule_from_utc_s: StudyTime
    rule_until_utc_s: StudyTime


class FactorHistoryDocument(CatalogProjection):
    slot: Literal["roster", "roster1", "roster2", "roster3", "scores", "prices", "quotes", "raw_signals", "plan", "observations"]
    sha256: CatalogHash


class FactorHistoryData(CatalogProjection):
    version: Literal["verified-non-query-documents-v1"]
    sha256: CatalogHash
    documents: Annotated[list[FactorHistoryDocument], Field(min_length=3, max_length=7)]


class WeightedHistoryData(CatalogProjection):
    version: Literal["weighted-difference-original-data-v1"]
    sha256: CatalogHash
    documents: Annotated[list[FactorHistoryDocument], Field(min_length=3, max_length=3)]


class FactorHistoryFingerprintBasis(CatalogProjection):
    factor_sha256: Annotated[str, Field(min_length=1, max_length=512)]
    data_version_sha256: Annotated[str, Field(min_length=1, max_length=512)]
    score_snapshot_sha256: Annotated[str, Field(min_length=1, max_length=512)]


class InputFactorHistoryIdentity(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_input_factor_identity"]
    canonicalization_version: Literal["source-qualified-input-field-v1"]
    factor_sha256: CatalogHash
    factor_ast: FactorHistoryInputField
    matching_level: Literal["source_qualified_score_input"]
    formula_status: Literal["upstream_generation_unknown"]
    data_version: FactorHistoryData
    score_snapshot_sha256: CatalogHash
    fingerprint_basis: FactorHistoryFingerprintBasis
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class WeightedFactorHistoryIdentity(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_input_factor_identity"]
    canonicalization_version: Literal["weighted-raw-difference-v1"]
    factor_sha256: CatalogHash
    factor_ast: WeightedAst
    parameters: WeightedParameters
    matching_level: Literal["source_qualified_formula_and_parameters"]
    formula_status: Literal["known_fixed_expression"]
    data_version: WeightedHistoryData
    score_snapshot_sha256: CatalogHash
    fingerprint_basis: FactorHistoryFingerprintBasis
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


FactorHistoryIdentity = Annotated[InputFactorHistoryIdentity | WeightedFactorHistoryIdentity,
                                  Field(discriminator="matching_level")]


class ComparedAttempt(HistoryAttempt):
    fixture: RunFixture
    attempt_status: AttemptStatus
    definition_sha256: CatalogHash
    manifest_sha256: CatalogHash
    result_sha256: CatalogHash | None


HistoryLabel = Annotated[str, Field(min_length=1, max_length=128)]
HistoryReason = Annotated[str, Field(min_length=1, max_length=1024)]


class ComparisonDimension(CatalogProjection):
    id: HistoryLabel
    relation: Literal["same", "different", "unknown", "not_applicable"]
    left: HistoryReason | None
    right: HistoryReason | None
    reason: HistoryReason


class ComparisonMetric(CatalogProjection):
    name: HistoryLabel
    unit: HistoryLabel
    left: int | float | None
    right: int | float | None
    comparable: bool
    reason: HistoryReason | None


class HistoryComparison(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_attempt_comparison"]
    comparison_version: Literal["fixed-recipe-comparison-v1"]
    status: Literal["comparable", "not_comparable"]
    basis: Literal["same_scope_synthetic_software_metrics_only"]
    left: ComparedAttempt
    right: ComparedAttempt
    dimensions: Annotated[list[ComparisonDimension], Field(min_length=1, max_length=48)]
    differences: Annotated[list[ComparisonDimension], Field(max_length=48)]
    metrics: Annotated[list[ComparisonMetric], Field(max_length=48)]
    ranking: None
    benchmark_comparison: None
    annualized_metrics: None
    out_of_sample_metrics: None
    limitations: Annotated[list[HistoryReason], Field(max_length=16)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class StudyPairCheck(CatalogProjection):
    id: HistoryLabel
    status: Literal["matched", "mismatch", "blocked"]
    reason: HistoryReason


class StudyArmUsage(CatalogProjection):
    run_id: RunId
    selected_attempt: ReadAttempt
    attempt_count: Annotated[int, Strict(), Field(ge=0, le=30)]
    spent_units: RunUsage
    reserved_units: RunUsage
    active_attempt: ReadAttempt | None


class StudyPairUsage(CatalogProjection):
    scope: Literal["selected_study_instance_all_attempts"]
    baseline: StudyArmUsage | None
    candidate: StudyArmUsage | None
    replay_invocations: StudyInteger | None
    retries: StudyInteger | None
    max_replay_invocations: Annotated[int, Strict(), Field(ge=2, le=2)]
    max_retries: Annotated[int, Strict(), Field(ge=0, le=0)]


class StudyArmResources(CatalogProjection):
    run_id: RunId
    attempt: ReadAttempt
    manifest_sha256: CatalogHash
    status: Literal["measured", "unknown"]
    method: Literal["linux_rusage_thread_wait4"] | None
    wall_ns: ResourceCounter | None
    total_cpu_us: ResourceCounter | None

    @model_validator(mode="after")
    def check_observation(self) -> Self:
        if self.status == "measured":
            if self.method is None or self.wall_ns is None:
                raise ValueError("measured resource usage requires a method and elapsed time")
        elif any(value is not None for value in (self.method, self.wall_ns, self.total_cpu_us)):
            raise ValueError("unknown resource usage cannot include measured values")
        return self


class StudyPairResources(CatalogProjection):
    scope: Literal["selected_archived_portfolio_attempts"]
    baseline: StudyArmResources
    candidate: StudyArmResources


class StudyArmMetrics(CatalogProjection):
    net_pnl_minor: Annotated[int, Strict(), Field(ge=-9007199254740991, le=9007199254740991)]
    gross_pnl_minor: Annotated[int, Strict(), Field(ge=-9007199254740991, le=9007199254740991)]
    fees_minor: StudyInteger
    ending_cash_minor: StudyInteger
    net_return: Annotated[float, Field(allow_inf_nan=False)]
    gross_return: Annotated[float, Field(allow_inf_nan=False)]
    max_drawdown: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    gross_traded_notional_minor: StudyInteger
    gross_turnover_of_initial_cash: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    worker_sha256: CatalogHash


class StudyPairArm(CatalogProjection):
    attempt: ComparedAttempt
    metrics: StudyArmMetrics


class StudyPairArms(CatalogProjection):
    baseline: StudyPairArm
    candidate: StudyPairArm


class StudyContribution(CatalogProjection):
    orientation: Literal["candidate_minus_baseline"]
    scope: Literal["paired_holdout_account_path_with_fixed_overlay_and_common_execution_costs"]
    net_pnl_minor: Annotated[int, Strict(), Field(ge=-9007199254740991, le=9007199254740991)]
    gross_pnl_minor: Annotated[int, Strict(), Field(ge=-9007199254740991, le=9007199254740991)]
    fees_minor: Annotated[int, Strict(), Field(ge=-9007199254740991, le=9007199254740991)]
    net_return: Annotated[float, Field(allow_inf_nan=False)]
    max_drawdown: Annotated[float, Field(allow_inf_nan=False)]
    gross_turnover_of_initial_cash: Annotated[float, Field(allow_inf_nan=False)]


class StudyPairResult(CatalogProjection):
    arms: StudyPairArms
    contribution: StudyContribution
    drawdown_observations: Literal["initial_cash_then_period_execution_marks_then_final_liquidation_cash"]
    engine_evidence: Literal["same_ledger_verified_worker_source_sha256"]
    runtime_dependency_hashes_verified: Literal[False]
    uncertainty: None


class StudyPairComparison(CatalogProjection):
    schema_version: Annotated[int, Strict(), Field(ge=1, le=1)]
    scope: Literal["synthetic_paired_portfolio_comparison"]
    comparison_version: Literal["fixed-paired-portfolio-study-v1"]
    status: Literal["comparable", "not_comparable"]
    left: ComparedAttempt
    right: ComparedAttempt
    study_instance_sha256: CatalogHash | None
    plan_sha256: CatalogHash | None
    observations_sha256: CatalogHash | None
    checks: Annotated[list[StudyPairCheck], Field(min_length=1, max_length=48)]
    usage: StudyPairUsage
    resource_usage: StudyPairResources | None = None
    comparison: StudyPairResult | None
    net_improved: bool | None
    after_cost_reversal: bool | None
    split_evidence: StudySplitEvidence
    ranking: None
    limitations: Annotated[list[HistoryReason], Field(max_length=16)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class HistoryFilters(CatalogProjection):
    query: HistoryQuery | None
    fixture: RunFixture | None
    status: AttemptStatus | None
    limit: HistoryLimit
    match_mode: HistoryMatchMode


class HistoryMatching(CatalogProjection):
    literal: HistoryReason
    related: HistoryReason
    related_chinese: HistoryReason


class HistoryTermOverlap(CatalogProjection):
    matched: Annotated[int, Field(ge=0, le=32)]
    query: Annotated[int, Field(ge=0, le=32)]
    required: Annotated[int, Field(ge=0, le=16)]


HistoryOutcomeCode = Annotated[str, Field(pattern=r"^[A-Za-z0-9_:-]{1,80}$")]


class HistoryOutcome(CatalogProjection):
    error_code: HistoryOutcomeCode | None
    block_stage: HistoryOutcomeCode | None
    block_reason: HistoryOutcomeCode | None
    message: HistoryReason


class HistoryMatchRecord(HistoryAttempt):
    status: AttemptStatus
    fixture: RunFixture
    question: RunQuestion
    definition_sha256: CatalogHash
    manifest_sha256: CatalogHash
    result_status: Literal["computed", "blocked"] | None
    finished_at: RunCounter
    work_units: Literal[0, 1]
    paid_api_cost_usd: Literal[0]
    outcome_hint: HistoryOutcome


class HistoryMatch(HistoryMatchRecord):
    reason: Annotated[list[Literal[
        "shared_question_terms", "literal_question_substring", "same_fixture", "attempt_status",
    ]], Field(min_length=1, max_length=3)]
    matched_terms: Annotated[list[Annotated[str, Field(min_length=1, max_length=600)]], Field(max_length=32)]
    term_overlap: HistoryTermOverlap


class HistoryPage(CatalogProjection):
    schema_version: Literal[1]
    attempt_scope: Literal["terminal_attempts_only"]
    order: Literal["most_recently_stored_attempt_first"]
    semantic_search: Literal[False]
    truncated: bool
    scanned_candidates: Annotated[int, Field(ge=0, le=512)]
    scan_limit: Literal[512]
    limitations: Annotated[list[HistoryReason], Field(max_length=16)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class HistorySearch(HistoryPage):
    scope: Literal["synthetic_research_history"]
    filters: HistoryFilters
    matches: Annotated[list[HistoryMatch], Field(max_length=20)]
    next_cursor: HistoryCursor | None
    matching: HistoryMatching


class FactorHistoryFilters(CatalogProjection):
    match_on: FactorMatchOn
    status: AttemptStatus | None
    limit: HistoryLimit


class FactorHistoryMatching(CatalogProjection):
    level: Literal["source_qualified_score_input", "source_qualified_formula_and_parameters"]
    formula_status: Literal["upstream_generation_unknown", "known_fixed_expression"]
    automatic_reuse: Literal[False]


class FactorHistoryMatch(HistoryMatchRecord):
    factor_identity: FactorHistoryIdentity
    same_data_version: bool
    reason: Annotated[list[Literal[
        "same_source_qualified_factor", "same_source_qualified_formula_and_parameters",
        "same_data_version", "different_data_version", "attempt_status",
    ]], Field(min_length=2, max_length=3)]


class FactorHistorySearch(HistoryPage):
    scope: Literal["synthetic_factor_history"]
    anchor: FactorHistoryAnchor
    anchor_definition_sha256: CatalogHash | None
    identity: FactorHistoryIdentity
    filters: FactorHistoryFilters
    matching: FactorHistoryMatching
    matches: Annotated[list[FactorHistoryMatch], Field(max_length=20)]
    next_cursor: FactorHistoryCursor | None
    cursor_version: Literal["factor-history-v1"]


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


ResourceCounter = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]


class ResearchThreadUsage(CatalogProjection):
    user_cpu_us: ResourceCounter | None
    system_cpu_us: ResourceCounter | None
    reason: Literal["thread_cpu_sample_failed", "thread_cpu_clock_invalid"] | None


class ResearchSubprocessUsage(CatalogProjection):
    sequence: ResourceCounter
    worker_sha256: CatalogHash
    state: Literal["not_started", "launch_failed", "exited", "wait_failed"]
    exit_code: Annotated[int, Field(ge=-(1 << 31), le=(1 << 31) - 1)] | None
    wall_ns: ResourceCounter | None
    user_cpu_us: ResourceCounter | None
    system_cpu_us: ResourceCounter | None
    reason: Literal["input_too_large", "host_path_unavailable", "process_launch_failed",
                    "process_wait_failed", "process_cpu_clock_invalid"] | None


class ResearchResourceUsage(CatalogProjection):
    schema_version: Literal[1]
    method: Literal["linux_rusage_thread_wait4"]
    wall_ns: ResourceCounter
    thread: ResearchThreadUsage
    subprocesses: list[ResearchSubprocessUsage]
    total_cpu_us: ResourceCounter | None
    total_cpu_reason: Literal["thread_cpu_unavailable", "subprocess_cpu_unavailable", "cpu_total_overflow"] | None

    @model_validator(mode="before")
    @classmethod
    def check_wire_version(cls, value: Any) -> Any:
        if isinstance(value, dict) and type(value.get("schema_version")) is not int:
            raise ValueError("resource usage requires an integer version")
        return value

    @model_validator(mode="after")
    def check_cpu_accounting(self) -> Self:
        if self.thread.reason is None:
            if self.thread.user_cpu_us is None or self.thread.system_cpu_us is None:
                raise ValueError("incomplete thread CPU measurement")
            total = self.thread.user_cpu_us + self.thread.system_cpu_us
        elif self.thread.user_cpu_us is not None or self.thread.system_cpu_us is not None:
            raise ValueError("unavailable thread CPU cannot have measurements")
        else:
            total = None
        unavailable_child = False
        for sequence, child in enumerate(self.subprocesses, start=1):
            if child.sequence != sequence:
                raise ValueError("resource worker sequence mismatch")
            cpu = (child.user_cpu_us, child.system_cpu_us)
            if child.state == "exited":
                if child.exit_code is None or child.wall_ns is None:
                    raise ValueError("incomplete exited worker usage")
                if child.reason is None and None not in cpu:
                    if total is not None:
                        total += child.user_cpu_us + child.system_cpu_us
                elif child.reason == "process_cpu_clock_invalid" and cpu == (None, None):
                    unavailable_child = True
                else:
                    raise ValueError("invalid exited worker CPU measurement")
            else:
                expected_reasons = {
                    "not_started": ("input_too_large", "host_path_unavailable"),
                    "launch_failed": ("process_launch_failed",),
                    "wait_failed": ("process_wait_failed",),
                }
                if (child.reason not in expected_reasons[child.state] or child.exit_code is not None
                        or child.wall_ns is not None or cpu != (None, None)):
                    raise ValueError("unexpected worker usage")
                if child.state != "not_started":
                    unavailable_child = True
        reason = None
        if total is None:
            reason = "thread_cpu_unavailable"
        elif unavailable_child:
            reason = "subprocess_cpu_unavailable"
        elif total > (1 << 64) - 1:
            reason = "cpu_total_overflow"
        if (self.total_cpu_us, self.total_cpu_reason) != (total if reason is None else None, reason):
            raise ValueError("inconsistent total CPU measurement")
        return self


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
    resource_usage: ResearchResourceUsage | None = None

    @model_validator(mode="after")
    def check_resource_usage(self) -> Self:
        if "resource_usage" in self.model_fields_set and (
            self.resource_usage is None or self.work_units != 1 or self.started_at is None
            or self.status not in ("succeeded", "blocked", "failed")
        ):
            raise ValueError("resource usage requires a completed execution")
        return self

    def project(self) -> dict[str, Any]:
        return self.model_dump(exclude={"resource_usage"} if self.resource_usage is None else None)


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
    fixture: SyntheticRunFixture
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


class ResearchCancellation(CatalogProjection):
    receipt: dict[str, Any]
    sha256: CatalogHash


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
    cancellation: ResearchCancellation | None = None


AuditPrincipal = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,200}$")]
AuditAttempt = Annotated[int, Field(ge=1, le=30)]
ArchiveText = Annotated[str, Field(min_length=1, max_length=MAX_AUDIT_ARCHIVE_BYTES)]


class AuditOriginals(CatalogProjection):
    definition: ArchiveText
    manifest: ArchiveText
    result: ArchiveText | None
    approval: ArchiveText


class AuditDefinition(ResearchDefinition):
    question: Annotated[str, Field(min_length=1, max_length=2000)]
    fixture: RunFixture | OrderFixture | OptimizerFixture


class AuditApproval(CatalogProjection):
    run_id: RunId
    owner: AuditPrincipal
    attempt: AuditAttempt
    retry_of: AuditAttempt | None
    definition_sha256: CatalogHash
    approved_at: RunCounter
    expires_at: RunCounter


class AuditEvidence(CatalogProjection):
    definition: AuditDefinition
    result: dict[str, Any] | None
    manifest: ResearchManifest
    approval: AuditApproval
    original_bytes: AuditOriginals
    definition_sha256: CatalogHash
    manifest_sha256: CatalogHash
    result_sha256: CatalogHash | None
    approval_sha256: CatalogHash
    input_sha256: CatalogHash


class AuditDocument(CatalogProjection):
    slot: Annotated[str, Field(min_length=1, max_length=16)]
    source: Annotated[str, Field(min_length=1, max_length=160)]
    embedded_source_sha256: CatalogHash
    sha256: CatalogHash
    bytes: Annotated[int, Field(ge=1, le=MAX_AUDIT_ARCHIVE_BYTES)]
    encoding: Literal["utf-8"]
    content: ArchiveText


class AuditBinding(CatalogProjection):
    schema_version: Literal[1]
    policy_version: Literal["independent-audit-v1"]
    review_id: RunId
    author_principal: AuditPrincipal
    reviewer_principal: AuditPrincipal
    run_id: RunId
    attempt: AuditAttempt
    definition_sha256: CatalogHash
    manifest_sha256: CatalogHash
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class AuditAssignment(AuditBinding):
    scope: Literal["synthetic_audit_assignment"]
    input_sha256: CatalogHash
    created_at: RunCounter


AuditVerdict = Literal["matched", "mismatch", "blocked"]
AuditMetricId = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,100}$")]


class AuditMetricCheck(CatalogProjection):
    id: AuditMetricId
    status: AuditVerdict
    expected: Any
    observed: Any
    message: Annotated[str, Field(max_length=512)]


class AuditTolerance(CatalogProjection):
    absolute: Literal[1e-12]
    relative: Literal[1e-12]


class AuditMetrics(CatalogProjection):
    schema_version: Literal[1]
    scope: Literal["synthetic_metric_audit"]
    verifier_version: Literal["research-audit-metrics-v1", "research-audit-metrics-v2", "research-audit-metrics-v3",
                              "research-audit-metrics-v4"]
    method: Literal["none", "independent_pit_oracle", "controlled_recomputation_same_engine", "independent_weighted_difference_pit_oracle"]
    verdict: AuditVerdict
    checks: Annotated[list[AuditMetricCheck], Field(min_length=1, max_length=64)]
    verified_metrics: Annotated[list[AuditMetricId], Field(max_length=64)]
    definition_sha256: CatalogHash
    result_sha256: CatalogHash
    numeric_tolerance: AuditTolerance
    limitations: Annotated[list[Annotated[str, Field(max_length=512)]], Field(max_length=12)]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


class AuditVerification(AuditBinding):
    scope: Literal["synthetic_independent_verification"]
    assignment_sha256: CatalogHash
    input_sha256: CatalogHash
    approval_sha256: CatalogHash
    verified_at: RunCounter
    metrics: AuditMetrics


class AuditReceipt(AuditBinding):
    scope: Literal["synthetic_independent_audit"]
    created_at: RunCounter
    verified_at: RunCounter | None
    status: Literal["assigned", "reviewed"]
    verdict: AuditVerdict | None
    assignment: AuditAssignment
    assignment_sha256: CatalogHash
    evidence: AuditEvidence
    verification: AuditVerification | None
    verification_sha256: CatalogHash | None


class ReplayError(Exception):
    """A bounded input or execution error suitable for the MCP client."""


class LoopbackError(Exception):
    """A static service diagnostic suitable for the MCP client."""


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


OptimizationCase = Literal["gmv", "mvo", "tight_turnover", "tight_concentration", "fee_shortfall",
                           "zero_capacity", "late_quote", "infeasible"]
DepthScenario = Literal["reference", "thin", "price_limit", "late_quote", "missing_clock", "expired"]


class ResearchServer(FastMCP):
    def __init__(
        self, catalog_enabled: bool = False, runs_enabled: bool = False, audit_enabled: bool = False,
        baseline_enabled: bool = False, history_enabled: bool = False, read_tools_enabled: bool = False,
        cancel_enabled: bool = False, planning_enabled: bool = False, grid_enabled: bool = False,
        baseline_plan_enabled: bool = False, component_study_enabled: bool = False,
        order_audit_enabled: bool = False, optimizer_enabled: bool = False,
        depth_enabled: bool = False,
    ) -> None:
        # Resolve the SDK's lifespan annotation before pydantic-settings reads settings.
        Settings.model_rebuild()
        instructions = "Run fixed AlphaLab synthetic replays. Omit input to run the bundled fixture."
        if optimizer_enabled:
            instructions += " Compare fixed synthetic Qlib sizing cases. Blocked results confer no executable allocation."
        if depth_enabled:
            instructions += " Inspect two-level simulated fills. Only the outer depth status describes the cash entry."
        if catalog_enabled:
            instructions += " Read definitions and stored replay evidence from the configured factor catalog."
        if runs_enabled:
            instructions += " Submit and read synthetic research runs. The owner approves each run separately."
        if history_enabled:
            instructions += " Search your synthetic research history and compare stored attempts without rerunning them."
        if audit_enabled:
            instructions += " Inspect assigned synthetic source documents before requesting a fixed independent verification."
        if baseline_enabled:
            instructions += " Compare the fixed synthetic fixture against a pinned upstream component."
        if read_tools_enabled:
            instructions += " Inspect registered synthetic dataset metadata and contract admission; read only an explicitly selected stored attempt."
        if cancel_enabled:
            instructions += " Cancel a digest-bound run only through the separate cancellation grant."
        if planning_enabled:
            instructions += " Propose bounded synthetic work from existing evidence without submitting or approving a run."
        if grid_enabled:
            instructions += " Read one owner-scoped fixed parameter grid without executing or selecting a candidate."
        if baseline_plan_enabled:
            instructions += " Check a bounded synthetic baseline plan without executing or authorizing it."
        super().__init__(
            "alphalab-research",
            instructions=instructions,
            log_level="ERROR",
        )
        self.calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        self.catalog_enabled = catalog_enabled
        self.runs_enabled = runs_enabled
        self.audit_enabled = audit_enabled
        self.baseline_enabled = baseline_enabled
        self.history_enabled = history_enabled
        self.read_tools_enabled = read_tools_enabled
        self.cancel_enabled = cancel_enabled
        self.planning_enabled = planning_enabled
        self.grid_enabled = grid_enabled
        self.baseline_plan_enabled = baseline_plan_enabled
        self.component_study_enabled = component_study_enabled
        self.order_audit_enabled = order_audit_enabled
        self.optimizer_enabled = optimizer_enabled
        self.depth_enabled = depth_enabled

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        catalog_fields = CATALOG_FIELDS.get(name) if self.catalog_enabled else None
        run_fields = RUN_FIELDS.get(name) if self.runs_enabled else None
        audit_fields = AUDIT_FIELDS.get(name) if self.audit_enabled else None
        history_fields = HISTORY_FIELDS.get(name) if self.history_enabled else None
        read_fields = RESEARCH_READ_FIELDS.get(name) if self.read_tools_enabled else None
        cancel_tool = self.cancel_enabled and name == "cancel_run"
        plan_tool = self.planning_enabled and name == "plan_research"
        grid_tool = self.grid_enabled and name in ("get_factor_grid", "get_factor_grid_outcomes")
        component_tool = self.component_study_enabled and name == "get_component_comparison"
        order_audit_tool = self.order_audit_enabled and name == "inspect_portfolio_orders"
        attempt_order_tool = self.order_audit_enabled and self.runs_enabled and name == "get_portfolio_order_evidence"
        campaign_tool = self.component_study_enabled and name == "get_component_campaign"
        baseline_plan_tool = self.baseline_plan_enabled and name == "check_baseline_plan"
        if self.depth_enabled and name == "research_portfolio_depth":
            if (not arguments.keys() <= {"case", "scenario", "capital_minor"}
                    or arguments.get("case") not in ("gmv", "mvo")
                    or arguments.get("scenario", "reference") not in get_args(DepthScenario)
                    or type(arguments.get("capital_minor", 10000)) is not int
                    or not 1 <= arguments.get("capital_minor", 10000) <= 1_000_000_000):
                return tool_error("Supply gmv or mvo, an optional fixed scenario and an integer cash budget.")
        elif self.optimizer_enabled and name == "research_portfolio_optimize":
            if (arguments.keys() not in ({"case"}, {"case", "capital_minor"})
                    or type(arguments["case"]) is not str):
                return tool_error("Supply one fixed case and optionally an integer cash budget.")
            if "capital_minor" in arguments and (
                arguments["case"] not in ("gmv", "mvo") or type(arguments["capital_minor"]) is not int
                or not 1 <= arguments["capital_minor"] <= 1_000_000_000
            ):
                return tool_error("Capital previews need gmv or mvo and 1 to 1000000000 minor units.")
        elif order_audit_tool:
            if arguments:
                return tool_error("The fixed portfolio order audit takes no arguments.")
        elif attempt_order_tool:
            if (arguments.keys() != {"run_id", "attempt"} or type(arguments.get("run_id")) is not str
                    or type(arguments.get("attempt")) is not int):
                return tool_error("Supply exactly a run ID and an integer attempt.")
        elif baseline_plan_tool:
            if arguments.keys() - {"plan"} or ("plan" in arguments and not isinstance(arguments["plan"],dict)):
                return tool_error("Supply only the optional baseline plan object.")
        elif grid_tool or component_tool:
            if arguments.keys() != {"study_key"} or type(arguments.get("study_key")) is not str:
                study = "factor grid" if grid_tool else "component comparison"
                return tool_error(f"Supply exactly one declared {study} study key.")
        elif campaign_tool:
            if arguments.keys() != {"campaign_key"} or type(arguments.get("campaign_key")) is not str:
                return tool_error("Supply exactly one component campaign key.")
        elif plan_tool:
            if (arguments.keys() - {"include_source_clocks"} != PLANNING_FIELDS
                    or ("include_source_clocks" in arguments and type(arguments["include_source_clocks"]) is not bool)
                    or type(arguments.get("budget_units")) is not int
                    or type(arguments.get("candidates")) is not list):
                return tool_error("Supply exactly the declared research planning arguments.")
        elif cancel_tool:
            if arguments.keys() != CANCEL_FIELDS or type(arguments.get("expected_attempt")) is not int:
                return tool_error("Supply exactly the declared cancellation arguments.")
        elif read_fields is not None:
            if name == "check_data_admission":
                if arguments.keys() - read_fields or ("input" in arguments and not isinstance(arguments["input"], dict)):
                    return tool_error("Supply only the optional synthetic contract input object.")
            elif arguments.keys() != read_fields:
                return tool_error("Supply exactly the declared research read arguments.")
            elif name == "get_backtest_results" and type(arguments.get("attempt")) is not int:
                return tool_error("Select one explicit integer attempt from 1 to 30.")
        elif audit_fields is not None:
            if arguments.keys() != audit_fields:
                return tool_error("Supply exactly the declared research audit arguments.")
        elif self.baseline_enabled and name == "compare_upstream_fixture":
            if (arguments.keys() - {"measure_resources"}
                    or ("measure_resources" in arguments and type(arguments["measure_resources"]) is not bool)):
                return tool_error("Supply only the optional boolean measure_resources flag.")
        elif run_fields is not None:
            optional = {"component_campaign"} if name == "submit_research" else set()
            if (arguments.keys() - optional != run_fields or "component_campaign" in arguments
                    and type(arguments["component_campaign"]) is not str):
                return tool_error("Supply exactly the declared synthetic research arguments.")
        elif history_fields is not None:
            if arguments.keys() - history_fields or any(value is None for value in arguments.values()):
                return tool_error("Supply only the declared synthetic history arguments.")
        elif catalog_fields is not None:
            if arguments.keys() - catalog_fields:
                return tool_error("Supply only the declared factor catalog arguments.")
        elif name == "research_portfolio_replay":
            data = arguments.get("input")
            if (arguments.keys() - {"input", "qlib_risk"} or type(arguments.get("qlib_risk", False)) is not bool
                    or (data is not None and not isinstance(data, dict))):
                return tool_error("Supply an optional portfolio input and boolean qlib_risk flag only.")
        else:
            data = arguments.get("input")
            if arguments.keys() - {"input"} or (data is not None and not isinstance(data, dict)):
                return tool_error("Supply only the optional input object or null.")
        if self.calls.locked():
            slots = "tool" if any((self.catalog_enabled, self.runs_enabled, self.audit_enabled, self.baseline_enabled)) else "replay"
            return tool_error(f"Both {slots} slots are busy. Retry after a call completes.")
        async with self.calls:
            try:
                return await super().call_tool(name, arguments)
            except ToolError:
                if baseline_plan_tool:
                    return tool_error("Invalid baseline plan arguments. Check the tool schema.")
                if grid_tool:
                    return tool_error("Invalid factor grid study key. Check the tool schema.")
                if component_tool:
                    return tool_error("Invalid component comparison study key. Check the tool schema.")
                if campaign_tool:
                    return tool_error("Invalid component campaign key. Check the tool schema.")
                if plan_tool:
                    return tool_error("Invalid research planning arguments. Check the tool schema.")
                if cancel_tool:
                    return tool_error("Invalid cancellation arguments. Check the tool schema.")
                if read_fields is not None:
                    return tool_error("Invalid research read arguments. Check the tool schema.")
                if attempt_order_tool:
                    return tool_error("Invalid portfolio order evidence arguments. Check the tool schema.")
                if audit_fields is not None:
                    return tool_error("Invalid research audit arguments. Check the tool schema.")
                if run_fields is not None:
                    return tool_error("Invalid synthetic research arguments. Check the tool schema.")
                if history_fields is not None:
                    return tool_error("Invalid synthetic history arguments. Check the tool schema.")
                if catalog_fields is not None:
                    return tool_error("Invalid factor catalog arguments. Check the tool schema.")
                return tool_error("Invalid tool input. Supply all required JSON text fields and no extra fields.")


class EvidenceRoleServer(FastMCP):
    """A separate, single-tool surface; ordinary tool grants cannot widen it."""

    def __init__(self, role: Literal["researcher", "reviewer"]) -> None:
        Settings.model_rebuild()
        self.tool_name, self.argument_name = (
            ("get_run_status", "run_id") if role == "researcher"
            else ("get_audit_evidence", "review_id")
        )
        super().__init__(
            "alphalab-evidence-" + role,
            instructions="Read only the assigned synthetic evidence. This server cannot submit, approve, verify, or execute work.",
            log_level="ERROR",
        )
        self.calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name != self.tool_name:
            return tool_error("This evidence role does not provide the requested tool.")
        if (not isinstance(arguments, dict) or arguments.keys() != {self.argument_name}
                or type(arguments.get(self.argument_name)) is not str):
            return tool_error("Supply only the declared evidence identifier.")
        if self.calls.locked():
            return tool_error("Both evidence read slots are busy. Retry after a call completes.")
        async with self.calls:
            try:
                return await super().call_tool(name, arguments)
            except ToolError:
                return tool_error("Invalid evidence identifier. Check the tool schema.")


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
        submission: dict[str, Any] | None = None,
        success_status: int | None = None,
        response_limit: int = MAX_LOOPBACK_BYTES,
        timeout_seconds: int = LOOPBACK_TIMEOUT,
    ) -> tuple[str, Any]:
        try:
            async with asyncio.timeout(timeout_seconds):
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout_seconds) as client:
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
                        if response.status_code != (success_status or (201 if method == "POST" else 200)):
                            raise LoopbackError(errors.get(
                                response.status_code, f"{name} returned an unsuccessful response."
                            ))
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise LoopbackError(f"{name} returned an unsupported response encoding.")
                        data = bytearray()
                        async for chunk in response.aiter_raw():
                            if len(data) + len(chunk) > response_limit:
                                raise LoopbackError(f"{name} response exceeded {response_limit // 1024} KiB.")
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

    async def backtest_result(self, run_id: str, attempt: int) -> CallToolResult:
        try:
            _, receipt = await self.receive(
                "GET", f"{RUNS_PATH}/{run_id}", "Synthetic research service", RUN_HTTP_ERRORS,
            )
            run = project_run_receipt(receipt, None, run_id)
            if run["definition"]["fixture"] in COMPONENT_SUFFIX:
                raise LoopbackError("This is a component attempt. Use get_run_status or get_component_comparison.")
            if run["definition"]["fixture"] in ORDER_FIXTURES:
                raise LoopbackError("This is an order constraint check. Use get_run_status for its intent evidence.")
            if run["definition"]["fixture"] in OPTIMIZER_FIXTURES:
                raise LoopbackError("This is a sizing check. Use get_run_status for its optimizer evidence.")
            selected = next((item for item in run["attempts"] if item["attempt"] == attempt), None)
            if selected is None:
                raise LoopbackError("Synthetic research attempt not_found; select an existing terminal attempt.")
            if canonical_metadata_sha256(selected["manifest"]) != selected["manifest_sha256"]:
                raise run_schema_error()
            projection = {
                "schema_version": 1, "scope": "synthetic_stored_backtest_result",
                "run_id": run_id, "attempt": attempt, "fixture": run["definition"]["fixture"],
                "attempt_status": selected["status"], "definition_sha256": run["definition_sha256"],
                "definition": run["definition"], "manifest": selected["manifest"],
                "manifest_sha256": selected["manifest_sha256"],
                "result_sha256": selected["manifest"]["result_sha256"],
                "result": selected["result"], "error": selected["manifest"]["error"],
                "attempt_costs": {"work_units": selected["spent_units"], "paid_api_cost_usd": 0},
                "recomputed": False, "synthetic_only": True,
                "research_validated": False, "deployment_permitted": False,
                "limitations": [
                    "Only the explicitly selected immutable synthetic attempt is returned; a later success never replaces its failure.",
                    "The full archived result digest accompanies a restricted projection, not the original result bytes or an independent recomputation.",
                    "PIT correlation and unannualized synthetic portfolio accounting have different scopes; neither establishes real-market performance or adoption.",
                ],
            }
            if "resource_usage" in selected["manifest"]:
                projection["resource_usage"] = selected["manifest"]["resource_usage"]
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                                  structuredContent=projection)
        except LoopbackError as exc:
            return tool_error(str(exc))

    async def attempt_orders(self, run_id: str, attempt: int) -> CallToolResult:
        try:
            _, value = await self.receive(
                "POST", RUNS_PATH + "/attempt-orders", "Portfolio order evidence", {
                    **RUN_HTTP_ERRORS, 409: "Required archived portfolio order evidence is unavailable.",
                },
                submission={"run_id": run_id, "attempt": attempt}, success_status=200,
            )
            _, archive = await self.receive(
                "GET", f"{RUNS_PATH}/{run_id}", "Portfolio order archive", RUN_HTTP_ERRORS,
            )
            project_run_receipt(archive, None, run_id)
            projection = load_local_adapter("attempt_orders").project_receipt(value, run_id, attempt, archive)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                structuredContent=projection,
            )
        except LoopbackError as error:
            return tool_error(str(error))
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return tool_error("Portfolio order evidence returned an invalid or unbound response.")

    async def read_history(
        self, operation: Literal["search", "compare", "factor-history"], request: dict[str, Any],
    ) -> CallToolResult:
        try:
            _, receipt = await self.receive(
                "POST", f"{RUNS_PATH}/{operation}", "Synthetic research history", RUN_HTTP_ERRORS,
                submission=request, success_status=200,
            )
            if (operation == "compare" and isinstance(receipt, dict)
                    and receipt.get("scope") == "synthetic_optimizer_comparison"):
                originals = []
                for key in ("left", "right"):
                    ref = request[key]
                    _, raw = await self.receive(
                        "GET", f"{RUNS_PATH}/{ref['run_id']}", "Synthetic research service", RUN_HTTP_ERRORS,
                    )
                    run = project_run_receipt(raw, None, ref["run_id"])
                    if run["definition"]["fixture"] not in OPTIMIZER_FIXTURES or ref["attempt"] != 1:
                        raise history_schema_error()
                    originals.append(raw)
                try:
                    projection = load_local_adapter("portfolio_optimizer").compare(receipt, *originals)
                except (ValueError, TypeError, KeyError, ArithmeticError, IndexError):
                    raise history_schema_error() from None
            else:
                projection = project_history_receipt(operation, request, receipt)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                structuredContent=projection,
            )
        except LoopbackError as exc:
            return tool_error(str(exc))


class ResearchAudit(LoopbackService):
    async def call(
        self, review_id: str, verification: dict[str, str] | None = None,
    ) -> CallToolResult:
        try:
            path = f"{REVIEWS_PATH}/{review_id}"
            _, receipt = await self.receive(
                "GET" if verification is None else "POST",
                path if verification is None else path + "/verify",
                "Research audit", AUDIT_HTTP_ERRORS, submission=verification, success_status=200,
                response_limit=MAX_AUDIT_WIRE_BYTES,
                timeout_seconds=COMMAND_TIMEOUT if verification is not None else LOOPBACK_TIMEOUT,
            )
            projection = project_audit_receipt(receipt, review_id, verification)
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


def validate_weighted_ast(ast: dict[str, Any]) -> None:
    expected = {"op": "subtract"}
    for side, field in (("left", "raw_a"), ("right", "raw_b")):
        expected[side] = {"op": "multiply", "parameter": side + "_weight", "input": {
            "op": "input_field", "source_id": "SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE", "field": field,
        }}
    if ast != expected:
        raise run_schema_error()


def weighted_inputs(definition: ResearchDefinition) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    try:
        return _weighted_inputs(definition)
    except (ValidationError, ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise run_schema_error() from None


def _weighted_inputs(definition: ResearchDefinition) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Validate frozen, source-bound metadata; never regenerate or execute a formula."""
    documents = definition.inputs.get("documents")
    paths = weighted_source_paths(definition.fixture)
    if not isinstance(documents, list) or len(documents) != len(paths):
        raise run_schema_error()
    checked, bodies, total = [], {}, 0
    for (slot, source), item in zip(paths.items(), documents, strict=True):
        doc = AuditDocument.model_validate(item)
        raw = doc.content.encode("utf-8")
        total += len(raw)
        if (doc.slot != slot or doc.source != source or len(raw) != doc.bytes
                or utf8_sha256(raw) != doc.sha256 or doc.sha256 != doc.embedded_source_sha256
                or total > MAX_AUDIT_ARCHIVE_BYTES):
            raise run_schema_error()
        checked.append(doc.model_dump())
        bodies[slot] = archive_json(doc.content)
    if canonical_metadata_sha256(documents) != definition.inputs.get("sha256"):
        raise run_schema_error()
    formula = WeightedFormula.model_validate(bodies["formula"]).model_dump()
    expected_parameters = GRID_POINTS[definition.fixture][1] if definition.fixture in GRID_POINTS else {"left_weight":1,"right_weight":1}
    if formula["parameters"] != expected_parameters:
        raise run_schema_error()
    validate_weighted_ast(formula["ast"])
    for name, payload in (("ast_sha256", formula["ast"]), ("parameters_sha256", formula["parameters"]),
                          ("factor_sha256", {key: formula[key] for key in ("version", "ast", "parameters")})):
        if canonical_metadata_sha256(payload) != formula[name]:
            raise run_schema_error()
    query = WeightedQuery.model_validate(bodies["query"]).model_dump()
    by_slot = {doc["slot"]: doc for doc in checked}
    for slot, digest_field, source_field, mode in (
        ("roster", "roster_sha256", "roster_source_id", "synthetic_full_roster"),
        ("scores", "score_snapshot_sha256", "score_source_id", "synthetic_asof"),
        ("prices", "price_snapshot_sha256", "price_source_id", "synthetic_asof"),
    ):
        body = bodies[slot]
        if (not isinstance(body, dict) or type(body.get("schema_version")) is not int
                or body.get("schema_version") != 1 or body.get("mode") != mode
                or body.get("source_id") != query[source_field]
                or by_slot[slot]["sha256"] != query[digest_field]):
            raise run_schema_error()
    raw, base = bodies["raw_signals"], bodies["base_query"]
    if (query["score_source_id"] != "SYNTHETIC_FACTOR_RECIPE_SCORE_" + formula["factor_sha256"]
            or not isinstance(raw, dict) or raw.get("mode") != "synthetic_asof"
            or type(raw.get("schema_version")) is not int or raw.get("schema_version") != 1
            or raw.get("source_id") != "SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE"
            or not isinstance(base, dict) or base.get("mode") != "synthetic_pit_ic"
            or type(base.get("schema_version")) is not int or base.get("schema_version") != 1
            or not isinstance(bodies["lineage"], list)):
        raise run_schema_error()
    transformation_model = GridDatasetDerivation if definition.fixture in GRID_POINTS else WeightedDatasetDerivation
    transformation = transformation_model.model_validate(definition.recipe.get("manifest", {}).get("transformation"))
    if (transformation.generated_slots != ["query", "scores", "formula", "lineage"]
            or transformation.parameters.model_dump() != formula["parameters"]
            or any(getattr(transformation, key) != formula[key]
                   for key in ("factor_sha256", "ast_sha256", "parameters_sha256"))):
        raise run_schema_error()
    if definition.fixture in GRID_POINTS:
        admission = definition.execution_admission
        if (type(admission.get("study_instance_sha256")) is not str
                or not HEX_DIGEST.fullmatch(admission["study_instance_sha256"])
                or type(admission.get("grid_plan_sha256")) is not str
                or not HEX_DIGEST.fullmatch(admission["grid_plan_sha256"])
                or definition.budget_units != 1 or transformation.grid_member != GRID_POINTS[definition.fixture][0]):
            raise run_schema_error()
        plan = load_local_adapter("grid").validate_plan(admission.get("grid_plan"), admission["grid_plan_sha256"])
        section = plan["cross_section"]
        source_manifest = definition.code.get("manifest", {}).get("embedded_source_manifest", [])
        analysis_sources = [item.get("sha256") for item in source_manifest
                            if isinstance(item, dict) and item.get("path") == "integrations/factor_recipe/sensitivity.py"]
        if (plan["engine"]["binary_sha256"] != definition.code.get("manifest", {}).get("executable", {}).get("sha256")
                or plan["generator_sha256"] != transformation.creator_source_sha256
                or analysis_sources != [plan["analysis_sha256"]]
                or plan["engine"]["engine_commit"] != definition.environment.get("qlib_commit")
                or section["members"] != sorted(bodies["roster"].get("members", []))
                or any(section[key] != query[key] for key in
                       ("universe_id", "score_period_end_utc_s", "decision_utc_s", "label_end_utc_s", "evaluation_utc_s"))):
            raise run_schema_error()
        for original, slot in (("base-query.json", "base_query"), ("prices.json", "prices"),
                               ("raw-signals.json", "raw_signals"), ("roster.json", "roster")):
            if section["originals_sha256"][original] != by_slot[slot]["sha256"]:
                raise run_schema_error()
    return checked, formula, query


def study_inputs(definition: ResearchDefinition) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Check the two frozen arms without executing the preparation or replay."""
    try:
        paths = portfolio_study_source_paths(definition.fixture)
        documents = definition.inputs.get("documents")
        if not isinstance(documents, list) or len(documents) != len(paths):
            raise run_schema_error()
        checked, bodies, total = [], {}, 0
        for (slot, source), item in zip(paths.items(), documents, strict=True):
            doc = AuditDocument.model_validate(item)
            raw = doc.content.encode("utf-8")
            total += len(raw)
            if (doc.slot != slot or doc.source != source or len(raw) != doc.bytes
                    or utf8_sha256(raw) != doc.sha256 or doc.sha256 != doc.embedded_source_sha256
                    or total > MAX_AUDIT_ARCHIVE_BYTES):
                raise run_schema_error()
            checked.append(doc.model_dump())
            bodies[slot] = archive_json(doc.content)
        if canonical_metadata_sha256(documents) != definition.inputs.get("sha256"):
            raise run_schema_error()
        by_slot = {doc["slot"]: doc for doc in checked}
        plan = StudyPlan.model_validate(bodies["plan"]).model_dump()
        query = StudyQuery.model_validate(bodies["query"]).model_dump()
        field = "baseline" if PORTFOLIO_STUDY_ARMS[definition.fixture] == "baseline" else "baseline_plus_fixed_overlay"
        if (plan["observations_sha256"] != by_slot["observations"]["sha256"]
                or query["score_field"] != field or query["top_k"] != plan["selection"]["top_k"]
                or query["liquidation_utc_s"] != plan["holdout"]["liquidation_utc_s"]
                or query["rule_from_utc_s"] != plan["rules_frozen_utc_s"]
                or query["rule_until_utc_s"] != plan["holdout"]["until_utc_s"]
                or any(query[key] != item for key, item in plan["account"].items())
                or not (plan["development"]["from_utc_s"] < plan["development"]["until_utc_s"]
                        <= plan["rules_frozen_utc_s"] < plan["holdout"]["from_utc_s"] < plan["holdout"]["until_utc_s"])
                or plan["members"] != sorted(set(plan["members"]))):
            raise run_schema_error()
        for slot, mode, source in (
            ("scores", "synthetic_asof", query["score_source_id"]),
            ("quotes", "synthetic_asof", query["quote_source_id"]),
            *(("roster" + str(index), "synthetic_full_roster", query["roster_source_id"]) for index in range(1,4)),
            ("observations", "synthetic_portfolio_study_observations", None),
        ):
            body = bodies[slot]
            if (not isinstance(body, dict) or type(body.get("schema_version")) is not int
                    or body.get("schema_version") != 1 or body.get("mode") != mode
                    or (source is not None and body.get("source_id") != source)):
                raise run_schema_error()
        if (query["score_snapshot_sha256"] != by_slot["scores"]["sha256"]
                or query["quote_snapshot_sha256"] != by_slot["quotes"]["sha256"]):
            raise run_schema_error()
        for index, (period, declared) in enumerate(zip(query["periods"], plan["holdout"]["periods"], strict=True), 1):
            if ({key: item for key, item in period.items() if key != "roster_sha256"} != declared
                    or period["roster_sha256"] != by_slot["roster" + str(index)]["sha256"]):
                raise run_schema_error()
        transformation = StudyDatasetDerivation.model_validate(definition.recipe.get("manifest", {}).get("transformation"))
        if (transformation.arm != PORTFOLIO_STUDY_ARMS[definition.fixture]
                or transformation.score_field != field
                or transformation.generated_slots != list(paths)[:6]
                or transformation.plan_sha256 != by_slot["plan"]["sha256"]
                or transformation.observations_sha256 != by_slot["observations"]["sha256"]
                or transformation.study_budget.model_dump() != plan["budget"]):
            raise run_schema_error()
        return checked, plan, query
    except (ValidationError, ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        raise run_schema_error() from None


def project_run_calculation(value: Any, fixture: SyntheticRunFixture, status: str,
                            definition: ResearchDefinition | None = None) -> Any:
    if value is None:
        if status in ("succeeded", "blocked"):
            raise run_schema_error()
        return None
    if fixture in COMPONENT_SUFFIX:
        if status != "succeeded" or definition is None:
            raise run_schema_error()
        try:
            transformation = definition.recipe["manifest"]["transformation"]
            return load_local_adapter("component_study").project_result(value, transformation)
        except (ValidationError, ValueError, KeyError, TypeError):
            raise run_schema_error() from None
    if fixture in PORTFOLIO_CASES:
        if status not in ("succeeded", "blocked") or definition is None:
            raise run_schema_error()
        try:
            return load_local_adapter("order_cases").project_result(
                value, definition, status, *case_adapters(fixture))
        except (ValidationError, ValueError, KeyError, TypeError, UnicodeError, IndexError, ArithmeticError):
            raise run_schema_error() from None
    scope = "synthetic_portfolio_replay" if fixture in PORTFOLIO_FIXTURES else "synthetic_pit_ic"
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
    if fixture in GENERATED_FACTOR_FIXTURES:
        if definition is None:
            raise run_schema_error()
        documents, _, bindings = weighted_inputs(definition)
        try:
            observed_bindings = WeightedQuery.model_validate(value.get("bindings")).model_dump()
        except ValidationError:
            raise run_schema_error() from None
        if (observed_bindings != bindings
                or value.get("query_sha256") != documents[0]["sha256"]):
            raise run_schema_error()
        result["bindings"] = bindings
        if fixture in GRID_POINTS and status == "succeeded":
            engine = definition.execution_admission["grid_plan"]["engine"]
            calculation = value.get("calculation")
            if (not isinstance(calculation, dict) or calculation.get("worker_sha256") != engine["worker_sha256"]
                    or calculation.get("engine_commit") != engine["engine_commit"]
                    or calculation.get("runtime") != definition.environment.get("declared_versions")):
                raise run_schema_error()
    elif fixture in PORTFOLIO_STUDY_ARMS:
        if definition is None:
            raise run_schema_error()
        documents, _, bindings = study_inputs(definition)
        try:
            observed_bindings = StudyQuery.model_validate(value.get("bindings")).model_dump()
        except ValidationError:
            raise run_schema_error() from None
        if (observed_bindings != bindings or value.get("query_sha256") != documents[0]["sha256"]
                or value.get("policy_version") != "synthetic-fixed-lots-top-k-v1"):
            raise run_schema_error()
        result["bindings"] = bindings
    if status == "blocked":
        result["block"] = result_fields(value.get("block"), "stage", "reason", "instrument", "period", "tick_utc_s")
    elif fixture in PORTFOLIO_FIXTURES:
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
    if definition.fixture in COMPONENT_SUFFIX:
        try:
            output.update(load_local_adapter("component_study").project_definition(definition))
        except (ValidationError, UnicodeError, ValueError, KeyError, TypeError):
            raise run_schema_error() from None
    elif definition.fixture in PORTFOLIO_CASES:
        try:
            output.update(load_local_adapter("order_cases").project_definition(
                definition, *case_adapters(definition.fixture)))
        except (ValidationError, UnicodeError, ValueError, KeyError, TypeError):
            raise run_schema_error() from None
    elif definition.fixture in GENERATED_FACTOR_FIXTURES:
        documents, formula, bindings = weighted_inputs(definition)
        output["formula"] = formula
        output["input_bindings"] = bindings
        output["inputs"]["documents"] = [{key: item for key, item in doc.items() if key != "content"}
                                          for doc in documents]
        if definition.fixture in GRID_POINTS:
            for key in ("study_instance_sha256", "grid_plan", "grid_plan_sha256"):
                output["execution_admission"][key] = definition.execution_admission[key]
    elif definition.fixture in PORTFOLIO_STUDY_ARMS:
        documents, plan, bindings = study_inputs(definition)
        instance = definition.execution_admission.get("study_instance_sha256")
        if type(instance) is not str or not HEX_DIGEST.fullmatch(instance) or definition.budget_units != 1:
            raise run_schema_error()
        output["execution_admission"]["study_instance_sha256"] = instance
        output["plan"] = plan
        output["input_bindings"] = bindings
        output["inputs"]["documents"] = [{key: item for key, item in doc.items() if key != "content"}
                                          for doc in documents]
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


def load_local_adapter(name: Literal["cancellation", "planning", "grid", "baseline_plan",
                                     "component_study", "component_campaign", "panel_clocks", "order_audit",
                                     "attempt_orders", "order_cases", "portfolio_optimizer", "portfolio_depth"]) -> Any:
    module_name = "alphalab_research_mcp_" + name
    if module_name in sys.modules:
        return sys.modules[module_name]
    specification = importlib.util.spec_from_file_location(module_name, Path(__file__).with_name(name + ".py"))
    if specification is None or specification.loader is None:
        raise RuntimeError("The configured research adapter is unavailable.")
    module = importlib.util.module_from_spec(specification)
    sys.modules[module_name] = module
    specification.loader.exec_module(module)
    return module


def case_adapters(fixture: str) -> tuple[Any, Any]:
    optimizer = load_local_adapter("portfolio_optimizer") if fixture in OPTIMIZER_FIXTURES else None
    return load_local_adapter("order_audit"), optimizer


def project_run_receipt(
    value: Any, submission: dict[str, str | int] | None, run_id: str | None,
) -> dict[str, Any]:
    try:
        run = ResearchRunReceipt.model_validate(value)
    except ValidationError:
        raise run_schema_error() from None
    definition = run.definition
    single_use = definition.fixture in COMPONENT_SUFFIX or definition.fixture in PORTFOLIO_CASES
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
    if single_use and (
        run.attempt_number > 1 or run.budget.limit_units != 1
        or canonical_metadata_sha256(value["definition"]) != run.definition_sha256
    ):
        raise run_schema_error()
    if definition.fixture not in COMPONENT_SUFFIX and "component_campaign" in definition.execution_admission:
        raise run_schema_error()
    if definition.fixture in PORTFOLIO_CASES:
        try:
            load_local_adapter("order_cases").check_attempt(run, *case_adapters(definition.fixture))
        except (TypeError, ValueError, KeyError):
            raise run_schema_error() from None
    if run.attempts:
        latest = run.attempts[-1]
        if (
            run.manifest != latest.manifest or run.manifest_sha256 != latest.manifest_sha256
            or run.error != latest.manifest.error or run.result != latest.result
        ):
            raise run_schema_error()
        if (latest.manifest.resource_usage is not None or single_use) and (
            canonical_metadata_sha256(value["manifest"]) != run.manifest_sha256
        ):
            raise run_schema_error()
    elif any(item is not None for item in (run.manifest, run.manifest_sha256, run.error, run.result)):
        raise run_schema_error()
    if run.status == "cancelled":
        if run.cancellation is None or run.active_attempt is not None or run.budget.reserved_units != 0:
            raise run_schema_error()
        try:
            cancellation = load_local_adapter("cancellation").project_cancellation_receipt(
                {**run.cancellation.receipt, "cancellation_sha256":run.cancellation.sha256},
                run.run_id, run.definition_sha256, run.attempt_number,
            )
        except ValueError:
            raise run_schema_error() from None
        if run.attempt_number == 0:
            if run.attempts or run.error is not None:
                raise run_schema_error()
        elif (not run.attempts or run.attempts[-1].status != "cancelled"
              or run.attempts[-1].spent_units != 0 or run.attempts[-1].started_at is not None
              or run.attempts[-1].manifest.error != "owner_cancelled"):
            raise run_schema_error()
    elif "cancellation" in value:
        raise run_schema_error()
    projected = run.model_dump(exclude={"definition", "result", "attempts", "cancellation"})
    if run.manifest is not None:
        projected["manifest"] = run.manifest.project()
    if run.cancellation is not None:
        projected["cancellation"] = {"receipt":{key:item for key,item in cancellation.items() if key != "cancellation_sha256"},
                                     "sha256":run.cancellation.sha256}
    projected["definition"] = project_run_definition(definition)
    if submission is not None:
        binding = projected["definition"]["execution_admission"].get("component_campaign")
        requested_campaign = submission.get("component_campaign")
        if ((binding is None) != (requested_campaign is None)
                or binding is not None and (
                    binding["campaign_key"] != requested_campaign
                    or submission["idempotency_key"] != (
                        f"{requested_campaign}.r{binding['round']}{COMPONENT_SUFFIX[definition.fixture]}"
                    )
                )):
            raise run_schema_error()
    projected["result"] = project_run_calculation(
        run.result, definition.fixture, run.manifest.status if run.manifest else run.status, definition,
    )
    projected["attempts"] = []
    for number, (attempt, original) in enumerate(zip(run.attempts, value["attempts"], strict=True), start=1):
        if attempt.attempt != number or not matches_run_manifest(run, attempt):
            raise run_schema_error()
        rendered = attempt.model_dump(exclude={"result", "manifest"})
        manifest = attempt.manifest.project()
        if single_use and (
            canonical_metadata_sha256(original["manifest"]) != attempt.manifest_sha256
            or (canonical_metadata_sha256(attempt.result) if attempt.result is not None else None)
            != attempt.manifest.result_sha256
        ):
            raise run_schema_error()
        if attempt.manifest.resource_usage is not None and (
            canonical_metadata_sha256(original["manifest"]) != attempt.manifest_sha256
            or canonical_metadata_sha256(manifest) != attempt.manifest_sha256
        ):
            raise run_schema_error()
        if definition.fixture in COMPONENT_SUFFIX:
            try:
                load_local_adapter("component_study").check_attempt_evidence(definition, manifest)
            except (TypeError, ValueError, KeyError):
                raise run_schema_error() from None
        elif definition.fixture in OPTIMIZER_FIXTURES:
            try:
                load_local_adapter("portfolio_optimizer").check_limits(
                    definition.fixture, attempt.manifest, load_local_adapter("component_study"))
            except (TypeError, ValueError, KeyError):
                raise run_schema_error() from None
        elif attempt.manifest.error in ("component_cpu_limit", "component_wall_limit", "campaign_evidence_mismatch"):
            raise run_schema_error()
        rendered["manifest"] = manifest
        rendered["result"] = project_run_calculation(attempt.result, definition.fixture, attempt.status, definition)
        projected["attempts"].append(rendered)
    return projected


def history_schema_error() -> LoopbackError:
    return LoopbackError("Synthetic research history returned an unexpected or unbound response.")


def validate_factor_identity(identity: FactorHistoryIdentity, original: dict[str, Any], fixture: str | None = None) -> None:
    data = identity.data_version
    documents = [item.model_dump() for item in data.documents]
    slots = [item.slot for item in data.documents]
    weighted = isinstance(identity, WeightedFactorHistoryIdentity)
    factor = {"version": identity.canonicalization_version, "ast": identity.factor_ast.model_dump()}
    if weighted:
        validate_weighted_ast(factor["ast"])
        factor["parameters"] = identity.parameters.model_dump()
        allowed_parameters = [point[1] for point in GRID_POINTS.values()]
        expected = GRID_POINTS[fixture][1] if fixture in GRID_POINTS else {"left_weight":1,"right_weight":1}
        if factor["parameters"] not in allowed_parameters or (fixture is not None and factor["parameters"] != expected):
            raise history_schema_error()
    study_slots = ["observations", "plan", "quotes", "roster1", "roster2", "roster3", "scores"]
    study = slots == study_slots
    if study:
        expected_field = {"portfolio_study_baseline_v1": "baseline", "portfolio_study_candidate_v1": "baseline_plus_fixed_overlay"}.get(fixture)
        if (weighted or identity.factor_ast.source_id != "SYNTHETIC_PORTFOLIO_STUDY_SCORES"
                or identity.factor_ast.field not in ("baseline", "baseline_plus_fixed_overlay")
                or (expected_field is not None and identity.factor_ast.field != expected_field)):
            raise history_schema_error()
    if (
        not audit_wire_flags(original)
        or (weighted and slots != ["prices", "raw_signals", "roster"])
        or (not weighted and (slots not in (["prices", "roster", "scores"], ["quotes", "roster1", "roster2", "roster3", "scores"], study_slots)
                              or data.documents[-1].sha256 != identity.score_snapshot_sha256))
        or (fixture is not None and (fixture in PORTFOLIO_STUDY_ARMS) != study)
        or canonical_metadata_sha256({"version": data.version, "documents": documents}) != data.sha256
        or canonical_metadata_sha256(factor) != identity.factor_sha256
    ):
        raise history_schema_error()


def validate_history_page(search: HistorySearch | FactorHistorySearch, request: dict[str, Any], value: dict[str, Any]) -> None:
    if (
        not audit_wire_flags(value) or value["semantic_search"] is not False
        or len({(item.run_id, item.attempt) for item in search.matches}) != len(search.matches)
        or len(search.matches) > min(search.filters.limit, search.scanned_candidates)
        or search.truncated != (search.next_cursor is not None)
    ):
        raise history_schema_error()
    if search.next_cursor is not None and "cursor" in request:
        previous = request["cursor"].split(":")
        upcoming = search.next_cursor.split(":")
        if upcoming[:4] != previous[:4] or upcoming[4:] == previous[4:]:
            raise history_schema_error()


def project_factor_history(request: dict[str, Any], value: Any) -> dict[str, Any]:
    page = FactorHistorySearch.model_validate(value)
    validate_history_page(page, request, value)
    anchor = request["anchor"]
    mode = request.get("match_on", "factor_and_data")
    status = request.get("status")
    if (
        page.anchor.model_dump() != anchor
        or ("run_id" in anchor) != (page.anchor_definition_sha256 is not None)
        or page.filters.model_dump() != {"match_on": mode, "status": status, "limit": request.get("limit", 10)}
        or value["matching"]["automatic_reuse"] is not False
    ):
        raise history_schema_error()
    validate_factor_identity(page.identity, value["identity"], anchor.get("fixture"))
    if (page.matching.level != page.identity.matching_level
            or page.matching.formula_status != page.identity.formula_status
            or ("fixture" in anchor and (anchor["fixture"] in GENERATED_FACTOR_FIXTURES)
                != isinstance(page.identity, WeightedFactorHistoryIdentity))):
        raise history_schema_error()
    for row, raw in zip(page.matches, value["matches"], strict=True):
        identity = row.factor_identity
        validate_factor_identity(identity, raw["factor_identity"], row.fixture)
        same_data = identity.data_version.sha256 == page.identity.data_version.sha256
        reasons = ["same_source_qualified_formula_and_parameters" if isinstance(identity, WeightedFactorHistoryIdentity)
                   else "same_source_qualified_factor", "same_data_version" if same_data else "different_data_version"]
        if status is not None:
            reasons.append("attempt_status")
        if (
            identity.factor_sha256 != page.identity.factor_sha256
            or (row.fixture in GENERATED_FACTOR_FIXTURES) != isinstance(identity, WeightedFactorHistoryIdentity)
            or row.same_data_version != same_data or (mode == "factor_and_data" and not same_data)
            or row.reason != reasons or (status is not None and row.status != status)
            or row.result_status != {"succeeded": "computed", "blocked": "blocked"}.get(row.status)
            or type(raw["paid_api_cost_usd"]) is not int or type(raw["work_units"]) is not int
            or (row.run_id == anchor.get("run_id") and
                (row.definition_sha256 != page.anchor_definition_sha256 or identity != page.identity))
            or (row.fixture == anchor.get("fixture") and identity != page.identity)
        ):
            raise history_schema_error()
    return page.model_dump()


def project_history_search(request: dict[str, Any], value: Any) -> dict[str, Any]:
    search = HistorySearch.model_validate(value)
    query = request.get("query")
    fixture = request.get("fixture")
    status = request.get("status")
    mode = request.get("match_mode", "literal")
    limit = request.get("limit", 10)
    validate_history_page(search, request, value)
    if search.filters.model_dump() != {"query": query, "fixture": fixture, "status": status,
                                       "limit": limit, "match_mode": mode}:
        raise history_schema_error()
    reasons = []
    if query is not None:
        reasons.append("shared_question_terms" if mode == "related" else "literal_question_substring")
    if fixture is not None:
        reasons.append("same_fixture")
    if status is not None:
        reasons.append("attempt_status")
    for item, original in zip(search.matches, value["matches"], strict=True):
        overlap = item.term_overlap
        if (
            not item.question.strip() or any(unicodedata.category(char) == "Cc" for char in item.question)
            or (fixture is not None and item.fixture != fixture) or (status is not None and item.status != status)
            or item.reason != reasons
            or item.result_status != {"succeeded": "computed", "blocked": "blocked"}.get(item.status)
            or type(original["paid_api_cost_usd"]) is not int or type(original["work_units"]) is not int
            or list(sorted(set(item.matched_terms))) != item.matched_terms
            or overlap.matched != len(item.matched_terms) or overlap.matched > overlap.query
            or overlap.required != (overlap.query + 1) // 2
        ):
            raise history_schema_error()
        if mode == "literal":
            if overlap.query != 0 or (query is not None and query not in item.question):
                raise history_schema_error()
        elif overlap.query < 1 or overlap.matched < overlap.required:
            raise history_schema_error()
    return search.model_dump()


def project_history_receipt(operation: str, request: dict[str, Any], value: Any) -> dict[str, Any]:
    try:
        if operation == "search":
            return project_history_search(request, value)
        if operation == "factor-history":
            return project_factor_history(request, value)
        if isinstance(value, dict) and value.get("scope") == "synthetic_paired_portfolio_comparison":
            return project_study_comparison(request, value)
        comparison = HistoryComparison.model_validate(value)
        if comparison.left.fixture in PORTFOLIO_STUDY_ARMS or comparison.right.fixture in PORTFOLIO_STUDY_ARMS:
            raise history_schema_error()
        if not audit_wire_flags(value):
            raise history_schema_error()
        for side in ("left", "right"):
            attempt = getattr(comparison, side)
            reference = request[side]
            if (
                attempt.run_id != reference["run_id"] or attempt.attempt != reference["attempt"]
                or (attempt.attempt_status in ("succeeded", "blocked")) != (attempt.result_sha256 is not None)
            ):
                raise history_schema_error()
        if len({item.id for item in comparison.dimensions}) != len(comparison.dimensions):
            raise history_schema_error()
        differences = [item for item in comparison.dimensions if item.relation in ("different", "unknown")]
        if (
            comparison.differences != differences
            or len({item.name for item in comparison.metrics}) != len(comparison.metrics)
            or (comparison.status == "comparable") != (not differences)
        ):
            raise history_schema_error()
        if comparison.status == "comparable" and (
            comparison.left.attempt_status != "succeeded" or comparison.right.attempt_status != "succeeded"
            or comparison.left.fixture != comparison.right.fixture or comparison.differences
        ):
            raise history_schema_error()
        for metric in comparison.metrics:
            if metric.comparable:
                if (
                    comparison.status != "comparable" or metric.left is None or metric.right is None
                    or not math.isfinite(metric.left) or not math.isfinite(metric.right) or metric.reason is not None
                ):
                    raise history_schema_error()
            elif metric.reason not in (
                "comparison_basis_mismatch", "left_metric_unavailable",
                "right_metric_unavailable", "both_metrics_unavailable",
            ) or any(value is not None and not math.isfinite(value) for value in (metric.left, metric.right)):
                raise history_schema_error()
        return comparison.model_dump()
    except (ValidationError, TypeError, ValueError, RecursionError, OverflowError):
        raise history_schema_error() from None


def project_study_comparison(request: dict[str, Any], value: Any) -> dict[str, Any]:
    pair = StudyPairComparison.model_validate(value)
    required_checks = [
        "opposite_fixed_arms", "registered_originals", "study_instance", "study_question",
        "shared_plan_and_observations", "common_query", "frozen_code", "execution_policy",
        "declared_environment", "study_budget", "completed_attempts", "receipt_bindings",
        "ledger_accounting", "worker_identity",
    ]
    if (not audit_wire_flags(value) or [check.id for check in pair.checks] != required_checks
            or not any(side.fixture in PORTFOLIO_STUDY_ARMS for side in (pair.left, pair.right))):
        raise history_schema_error()
    for name in ("left", "right"):
        side = getattr(pair, name)
        if (side.run_id != request[name]["run_id"] or side.attempt != request[name]["attempt"]
                or (side.attempt_status in ("succeeded", "blocked")) != (side.result_sha256 is not None)):
            raise history_schema_error()
    if "resource_usage" in pair.model_fields_set:
        resources = pair.resource_usage
        if (resources is None or pair.study_instance_sha256 is None or pair.left.run_id == pair.right.run_id
                or {pair.left.fixture, pair.right.fixture} != set(PORTFOLIO_STUDY_ARMS)
                or pair.checks[0].status != "matched" or pair.checks[2].status != "matched"
                or resources.baseline.status == resources.candidate.status == "unknown"):
            raise history_schema_error()
        for side in (pair.left, pair.right):
            observation = getattr(resources, PORTFOLIO_STUDY_ARMS[side.fixture])
            if (observation.run_id != side.run_id or observation.attempt != side.attempt
                    or observation.manifest_sha256 != side.manifest_sha256
                    or (observation.status == "measured"
                        and side.attempt_status not in ("succeeded", "blocked", "failed"))):
                raise history_schema_error()
    if pair.status == "not_comparable":
        if (pair.comparison is not None or pair.net_improved is not None or pair.after_cost_reversal is not None
                or all(check.status == "matched" for check in pair.checks)):
            raise history_schema_error()
        return pair.model_dump(exclude_unset=True)
    if (pair.comparison is None or pair.study_instance_sha256 is None or pair.plan_sha256 is None
            or pair.observations_sha256 is None or any(check.status != "matched" for check in pair.checks)
            or pair.usage.replay_invocations != 2 or pair.usage.retries != 0
            or pair.left.run_id == pair.right.run_id
            or {pair.left.fixture, pair.right.fixture} != set(PORTFOLIO_STUDY_ARMS)):
        raise history_schema_error()
    selected = {PORTFOLIO_STUDY_ARMS[side.fixture]: side for side in (pair.left, pair.right)}
    metrics = {}
    capitals = []
    for name in ("baseline", "candidate"):
        arm = getattr(pair.comparison.arms, name)
        usage = getattr(pair.usage, name)
        if (arm.attempt != selected[name] or arm.attempt.attempt != 1 or arm.attempt.attempt_status != "succeeded"
                or usage is None or usage.run_id != arm.attempt.run_id or usage.selected_attempt != 1
                or usage.attempt_count != 1 or usage.spent_units != 1 or usage.reserved_units != 0
                or usage.active_attempt is not None):
            raise history_schema_error()
        m = arm.metrics
        capital = m.ending_cash_minor - m.net_pnl_minor
        if (capital <= 0 or m.gross_pnl_minor - m.fees_minor != m.net_pnl_minor
                or not math.isclose(m.net_return, m.net_pnl_minor / capital, rel_tol=1e-12, abs_tol=1e-12)
                or not math.isclose(m.gross_return, m.gross_pnl_minor / capital, rel_tol=1e-12, abs_tol=1e-12)
                or not math.isclose(m.gross_turnover_of_initial_cash, m.gross_traded_notional_minor / capital,
                                    rel_tol=1e-12, abs_tol=1e-12)):
            raise history_schema_error()
        capitals.append(capital)
        metrics[name] = m
    baseline, candidate = metrics["baseline"], metrics["candidate"]
    if capitals[0] != capitals[1] or baseline.worker_sha256 != candidate.worker_sha256:
        raise history_schema_error()
    contribution = pair.comparison.contribution
    for field in ("net_pnl_minor", "gross_pnl_minor", "fees_minor"):
        if getattr(contribution, field) != getattr(candidate, field) - getattr(baseline, field):
            raise history_schema_error()
    for field in ("net_return", "max_drawdown", "gross_turnover_of_initial_cash"):
        if not math.isclose(getattr(contribution, field), getattr(candidate, field) - getattr(baseline, field),
                            rel_tol=1e-12, abs_tol=1e-12):
            raise history_schema_error()
    if (pair.net_improved is not (contribution.net_pnl_minor > 0)
            or pair.after_cost_reversal is not (contribution.gross_pnl_minor > 0 and contribution.net_pnl_minor < 0)):
        raise history_schema_error()
    return pair.model_dump(exclude_unset=True)


def audit_schema_error() -> LoopbackError:
    return LoopbackError("Research audit returned an unexpected or unbound response.")


def archive_json(original: str) -> Any:
    return json.loads(original, object_pairs_hook=unique_fields,
                      parse_float=finite_number, parse_constant=finite_number)


def utf8_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical_metadata_sha256(value: Any) -> str:
    # The metadata here contains no floating point numbers.
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return utf8_sha256(raw)


def audit_wire_flags(value: dict[str, Any]) -> bool:
    return (
        type(value.get("schema_version")) is int
        and value.get("synthetic_only") is True
        and value.get("research_validated") is False
        and value.get("deployment_permitted") is False
    )


def audit_binding(value: AuditBinding) -> tuple[str, ...]:
    return (
        value.review_id, value.author_principal, value.reviewer_principal, value.run_id,
        str(value.attempt), value.definition_sha256, value.manifest_sha256, value.policy_version,
    )


def check_audit_archives(evidence: AuditEvidence, wire: dict[str, Any]) -> None:
    total = 0
    for field_name in ("definition", "manifest", "result", "approval"):
        original = getattr(evidence.original_bytes, field_name)
        expected_hash = getattr(evidence, field_name + "_sha256")
        if original is None:
            if expected_hash is not None or wire[field_name] is not None:
                raise audit_schema_error()
            continue
        raw = original.encode("utf-8")
        total += len(raw)
        if (
            total > MAX_AUDIT_ARCHIVE_BYTES
            or utf8_sha256(raw) != expected_hash
            or json.dumps(archive_json(original), sort_keys=True) != json.dumps(wire[field_name], sort_keys=True)
        ):
            raise audit_schema_error()


def project_audit_documents(definition: AuditDefinition) -> list[dict[str, Any]]:
    if definition.fixture in PORTFOLIO_CASES:
        load_local_adapter("order_cases").frozen(definition, *case_adapters(definition.fixture))
        return [{key: item for key, item in doc.items() if key != "source"}
                for doc in definition.inputs["documents"]]
    if definition.fixture in PORTFOLIO_STUDY_ARMS:
        documents, _, _ = study_inputs(definition)
        return [{key: item for key, item in doc.items() if key != "source"} for doc in documents]
    if definition.fixture in GENERATED_FACTOR_FIXTURES:
        documents, _, _ = weighted_inputs(definition)
        return [{key: item for key, item in doc.items() if key != "source"} for doc in documents]
    if definition.fixture == "portfolio_v1":
        directory = "portfolio"
        slots = {
            "query": "synthetic_portfolio_replay", "roster1": "synthetic_full_roster",
            "roster2": "synthetic_full_roster", "roster3": "synthetic_full_roster",
            "scores": "synthetic_asof", "quotes": "synthetic_asof",
        }
    else:
        directory = "pit-ic"
        slots = {
            "query": "synthetic_pit_ic", "roster": "synthetic_full_roster",
            "scores": "synthetic_asof", "prices": "synthetic_asof",
        }
    documents = definition.inputs.get("documents")
    if not isinstance(documents, list) or len(documents) != len(slots):
        raise audit_schema_error()
    output = []
    for (slot, mode), item in zip(slots.items(), documents, strict=True):
        document = AuditDocument.model_validate(item)
        raw = document.content.encode("utf-8")
        body = archive_json(document.content)
        if (
            document.slot != slot
            or document.source != f"examples/research/{directory}/{slot}.synthetic.json"
            or len(raw) != document.bytes
            or utf8_sha256(raw) != document.sha256
            or not isinstance(body, dict)
            or type(body.get("schema_version")) is not int
            or body["schema_version"] != 1
            or body.get("mode") != mode
            or ((definition.fixture != "pit_ic_late_v1" or slot not in {"query", "scores"})
                and document.embedded_source_sha256 != document.sha256)
        ):
            raise audit_schema_error()
        output.append(document.model_dump(exclude={"source"}))
    if canonical_metadata_sha256(documents) != definition.inputs.get("sha256"):
        raise audit_schema_error()
    return output


def project_audit_receipt(
    value: Any, review_id: str, verification: dict[str, str] | None,
) -> dict[str, Any]:
    try:
        receipt = AuditReceipt.model_validate(value)
        evidence = receipt.evidence
        definition, manifest, approval = evidence.definition, evidence.manifest, evidence.approval
        assignment = receipt.assignment
        if (
            receipt.review_id != review_id or receipt.author_principal == receipt.reviewer_principal
            or not audit_wire_flags(value) or not audit_wire_flags(value["assignment"])
            or audit_binding(assignment) != audit_binding(receipt)
            or assignment.input_sha256 != evidence.input_sha256 or assignment.created_at != receipt.created_at
            or canonical_metadata_sha256(value["assignment"]) != receipt.assignment_sha256
            or (verification is not None and (
                receipt.status != "reviewed"
                or receipt.definition_sha256 != verification["definition_sha256"]
                or receipt.manifest_sha256 != verification["manifest_sha256"]
            ))
            or receipt.definition_sha256 != evidence.definition_sha256
            or receipt.manifest_sha256 != evidence.manifest_sha256
            or receipt.run_id != manifest.run_id or receipt.run_id != approval.run_id
            or receipt.attempt != manifest.attempt or receipt.attempt != approval.attempt
            or approval.owner != receipt.author_principal
            or receipt.definition_sha256 != manifest.definition_sha256
            or receipt.definition_sha256 != approval.definition_sha256
            or evidence.approval_sha256 != manifest.approval_sha256
            or evidence.result_sha256 != manifest.result_sha256
            or not audit_wire_flags(value["evidence"]["definition"])
            or not audit_wire_flags(value["evidence"]["manifest"])
        ):
            raise audit_schema_error()
        verification_fields = (receipt.verification, receipt.verification_sha256, receipt.verified_at, receipt.verdict)
        if (
            receipt.status == "assigned" and any(item is not None for item in verification_fields)
            or receipt.status == "reviewed" and (
                any(item is None for item in verification_fields) or receipt.verified_at < receipt.created_at
            )
        ):
            raise audit_schema_error()
        check_audit_archives(evidence, value["evidence"])
        documents = project_audit_documents(definition)
        if definition.fixture in PORTFOLIO_CASES:
            if receipt.attempt != 1 or approval.retry_of is not None:
                raise audit_schema_error()
            if manifest.status in ("succeeded", "blocked"):
                load_local_adapter("order_cases").check_worker(
                    manifest, definition.fixture, *case_adapters(definition.fixture))
            if definition.fixture in OPTIMIZER_FIXTURES:
                load_local_adapter("portfolio_optimizer").check_limits(
                    definition.fixture, manifest, load_local_adapter("component_study"))
        output = receipt.model_dump(exclude={"evidence", "verification"})
        if receipt.verification is not None:
            checked = receipt.verification
            metrics = checked.metrics
            version = "research-audit-metrics-v1"
            if definition.fixture in PORTFOLIO_CASES:
                audit, optimizer = case_adapters(definition.fixture)
                version = "research-audit-metrics-v4" if optimizer else "research-audit-metrics-v3"
                if audit.canonical_sha(value["verification"]) != receipt.verification_sha256:
                    raise audit_schema_error()
                load_local_adapter("order_cases").check_review(metrics, evidence, audit, optimizer)
            elif definition.fixture in GENERATED_FACTOR_FIXTURES:
                version = "research-audit-metrics-v2"
            if (
                not audit_wire_flags(value["verification"]) or not audit_wire_flags(value["verification"]["metrics"])
                or audit_binding(checked) != audit_binding(receipt)
                or checked.assignment_sha256 != receipt.assignment_sha256
                or checked.input_sha256 != evidence.input_sha256
                or checked.approval_sha256 != evidence.approval_sha256
                or checked.verified_at != receipt.verified_at
                or metrics.verdict != receipt.verdict
                or metrics.definition_sha256 != evidence.definition_sha256
                or metrics.result_sha256 != (evidence.result_sha256 or utf8_sha256(b"null"))
                or metrics.verifier_version != version
                or (definition.fixture in GENERATED_FACTOR_FIXTURES
                    and metrics.method not in ("none", "independent_weighted_difference_pit_oracle"))
                or (definition.fixture in PORTFOLIO_STUDY_ARMS
                    and metrics.method not in ("none", "controlled_recomputation_same_engine"))
            ):
                raise audit_schema_error()
            checked_output = checked.model_dump(exclude={"metrics"})
            checked_output["metrics"] = metrics.model_dump(exclude={"checks"})
            # Full source documents are included separately. Summarize checks
            # without duplicating potentially large expected/observed data.
            checked_output["metrics"]["checks"] = [
                check.model_dump(include={"id", "status", "message"}) for check in metrics.checks
            ]
            output["verification"] = checked_output
        else:
            output["verification"] = None
        output["evidence"] = {
            "fixture": definition.fixture,
            "input_sha256": evidence.input_sha256,
            "approval_sha256": evidence.approval_sha256,
            "result_sha256": evidence.result_sha256,
            "manifest": manifest.project(),
            "result": project_run_calculation(evidence.result, definition.fixture, manifest.status, definition),
            "documents": documents,
        }
        return output
    except (ValidationError, UnicodeError, ValueError, RecursionError, TypeError, KeyError, LoopbackError):
        raise audit_schema_error() from None


def read_registered_source(relative: str, limit: int) -> bytes:
    """Host-owned fixed paths only; never accept an MCP-supplied file or URL."""
    descriptor = os.open(ROOT / relative, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise ReplayError("Registered synthetic source is unavailable or exceeds its bound.")
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ReplayError("Registered synthetic source exceeds its bound.")
    return raw


async def registered_datasets(binary: Path) -> CallToolResult:
    """Read the selected executable's own embedded registry without a data run."""
    try:
        with TemporaryDirectory(prefix="alphalab-datasets-mcp-") as directory:
            work = Path(directory)
            query = work / "empty-input"
            write_document(query, b"")
            with query.open("rb") as stdin:
                code, stdout, _ = await run_process([str(binary), "--state", str(work / "unused-state"), "research-datasets"], work, stdin)
            if (work / "unused-state").exists():
                raise ReplayError("Dataset inspection unexpectedly attempted to create runtime state.")
        if code != 0 or len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError("The configured Rust executable could not return bounded dataset metadata.")
        receipt = json.loads(stdout, parse_float=finite_number, parse_constant=finite_number, object_pairs_hook=unique_fields)
        parsed = DatasetCatalog.model_validate(receipt)
        if (type(receipt["schema_version"]) is not int or receipt["real_data_catalog"] is not False
                or receipt["synthetic_only"] is not True or receipt["research_validated"] is not False
                or receipt["deployment_permitted"] is not False
                or [item.fixture for item in parsed.datasets].count("weighted_difference_v1") > 1
                or {item.fixture for item in parsed.datasets} not in (
                    {"pit_ic_v1", "pit_ic_late_v1", "portfolio_v1"},
                    {"pit_ic_v1", "pit_ic_late_v1", "portfolio_v1", "weighted_difference_v1"},
                    {"pit_ic_v1", "pit_ic_late_v1", "portfolio_v1", "weighted_difference_v1", *PORTFOLIO_STUDY_ARMS},
                    {"pit_ic_v1", "pit_ic_late_v1", "portfolio_v1", "weighted_difference_v1", *PORTFOLIO_STUDY_ARMS, *GRID_POINTS})
                or len({item.fixture for item in parsed.datasets}) != len(parsed.datasets)):
            raise ReplayError("The dataset registry returned an invalid scope.")
        for item in parsed.datasets:
            if item.fixture in GENERATED_FACTOR_FIXTURES:
                paths = weighted_source_paths(item.fixture)
                if (not isinstance(item.derivation, WeightedDatasetDerivation)
                        or item.derivation.generated_slots != ["query", "scores", "formula", "lineage"]
                        or item.derivation.parameters.model_dump() != (GRID_POINTS[item.fixture][1] if item.fixture in GRID_POINTS else {"left_weight":1,"right_weight":1})
                        or (isinstance(item.derivation, GridDatasetDerivation) != (item.fixture in GRID_POINTS))
                        or (item.fixture in GRID_POINTS and item.derivation.grid_member != GRID_POINTS[item.fixture][0])):
                    raise ReplayError("The dataset registry returned inconsistent formula metadata.")
            elif item.fixture in PORTFOLIO_STUDY_ARMS:
                paths = portfolio_study_source_paths(item.fixture)
                if (not isinstance(item.derivation, StudyDatasetDerivation)
                        or item.derivation.generated_slots != list(paths)[:6]
                        or item.derivation.arm != PORTFOLIO_STUDY_ARMS[item.fixture]
                        or item.derivation.score_field != ("baseline" if item.derivation.arm == "baseline" else "baseline_plus_fixed_overlay")):
                    raise ReplayError("The dataset registry returned inconsistent study metadata.")
                by_slot = {doc.slot: doc for doc in item.documents}
                if (item.derivation.plan_sha256 != by_slot["plan"].fixture_document_sha256
                        or item.derivation.observations_sha256 != by_slot["observations"].fixture_document_sha256):
                    raise ReplayError("The dataset registry returned an unbound study source.")
            else:
                directory = "portfolio" if item.fixture == "portfolio_v1" else "pit-ic"
                slots = ["query", "roster1", "roster2", "roster3", "scores", "quotes"] if directory == "portfolio" else ["query", "roster", "scores", "prices"]
                paths = {slot: f"examples/research/{directory}/{slot}.synthetic.json" for slot in slots}
                if ((item.fixture == "pit_ic_late_v1" and not isinstance(item.derivation, DatasetDerivation))
                        or (item.fixture != "pit_ic_late_v1" and item.derivation is not None)):
                    raise ReplayError("The dataset registry returned inconsistent derivation metadata.")
            if [doc.slot for doc in item.documents] != list(paths):
                raise ReplayError("The dataset registry contains duplicate document slots.")
            for doc in item.documents:
                expected_materialization = "embedded_original"
                if item.fixture == "pit_ic_late_v1" and doc.slot in ("query", "scores"):
                    expected_materialization = "derived_in_memory"
                elif item.fixture in GENERATED_FACTOR_FIXTURES and doc.slot in ("query", "scores", "formula", "lineage"):
                    expected_materialization = "embedded_generated_reference"
                elif item.fixture in PORTFOLIO_STUDY_ARMS and doc.slot not in ("plan", "observations"):
                    expected_materialization = "embedded_generated_reference"
                if doc.source != paths[doc.slot] or doc.materialization != expected_materialization:
                    raise ReplayError("The dataset registry returned an unbound document slot.")
                if doc.materialization != "derived_in_memory" and (
                    doc.source_sha256 != doc.fixture_document_sha256 or doc.source_bytes != doc.fixture_document_bytes
                ):
                    raise ReplayError("The dataset registry returned inconsistent original metadata.")
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(receipt, ensure_ascii=False))],
                              structuredContent=receipt)
    except ReplayError as exc:
        return tool_error(str(exc))
    except (OSError, UnicodeError, ValueError, RecursionError, ValidationError, KeyError, TypeError):
        return tool_error("Registered synthetic metadata is unavailable or invalid; no dataset access was granted.")


def project_source_admission(receipt: Any, request: SourceAdmissionInput,
                             inputs: dict[str, str], evidence: dict[str, str]) -> dict[str, Any]:
    parsed = SourceAdmissionReceipt.model_validate(receipt)
    ready = all(gate.status == "pass" for gate in parsed.gates)
    counts = parsed.counts
    rights_reasons = {"source_not_licensed","original_bytes_not_licensed","use_outside_licensed_window"}
    reasons = {"source_rights":rights_reasons,"roster_rights":rights_reasons,
               "historical_membership":{"historical_universe_not_covered","historical_cutoff_not_covered",
                                        "historical_roster_unavailable","historical_membership_mismatch"},
               "pit_inputs":{"pit_roster_unavailable","pit_observations_unavailable"}}
    if (parsed.use_at_utc_s != request.use_at_utc_s or parsed.cutoff_utc_s != request.cutoff_utc_s
            or parsed.inputs.model_dump() != inputs or parsed.evidence.model_dump() != evidence
            or [gate.id for gate in parsed.gates] != ["source_rights", "roster_rights", "historical_membership", "pit_inputs"]
            or any((gate.status == "pass") != (gate.reason is None) for gate in parsed.gates)
            or any(gate.reason is not None and gate.reason not in reasons[gate.id] for gate in parsed.gates)
            or (parsed.status == "ready") != ready
            or (parsed.panel_sha256 is not None) != ready
            or receipt["synthetic_only"] is not True or receipt["real_data_admitted"] is not False
            or receipt["research_validated"] is not False or receipt["deployment_permitted"] is not False):
        raise ReplayError("The source admission receipt is inconsistent with its bound synthetic inputs.")
    if ready and (counts.expected_members is None or counts.expected_members < 1
                  or counts.provided_members != counts.expected_members
                  or counts.required_observations is None or counts.required_observations < 1
                  or counts.selected_observations != counts.required_observations):
        raise ReplayError("The source admission receipt has incomplete ready counts.")
    if (counts.required_observations is not None and counts.selected_observations is not None
            and counts.selected_observations > counts.required_observations):
        raise ReplayError("The source admission observation counts are inconsistent.")
    return parsed.model_dump()


async def check_source_admission(binary: Path, supplied: dict[str, Any]) -> CallToolResult:
    try:
        request = SourceAdmissionInput.model_validate(supplied)
        if request.use_at_utc_s < request.cutoff_utc_s:
            raise ReplayError("The synthetic use time must be at or after its historical cutoff.")
        query_raw = read_registered_source("examples/research/universe/query.synthetic.json", MAX_QUERY_BYTES)
        query = archive_json(query_raw.decode("utf-8"))
        if not isinstance(query,dict) or query.get("mode") != "synthetic_universe_asof":
            raise ReplayError("The registered synthetic universe query is unavailable or invalid.")
        if query.get("cutoff_utc_s") != request.cutoff_utc_s:
            query["cutoff_utc_s"] = request.cutoff_utc_s
            query_raw = json.dumps(query,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
        roster = read_registered_source("examples/research/universe/roster.synthetic.json", MAX_INPUT_BYTES)
        snapshot = read_registered_source("examples/research/asof/snapshot.synthetic.json", MAX_INPUT_BYTES)
        inputs = {"query_sha256":utf8_sha256(query_raw),"roster_sha256":utf8_sha256(roster),
                  "snapshot_sha256":utf8_sha256(snapshot)}
        with TemporaryDirectory(prefix="alphalab-source-admission-mcp-") as directory:
            work = Path(directory)
            for name, raw in (("query.json",query_raw),("roster.json",roster),("snapshot.json",snapshot)):
                write_document(work / name,raw)
            with (work / "query.json").open("rb") as stdin:
                code, stdout, stderr = await run_process([
                    str(binary),"--state",str(work / "unused-state"),"research-source-admission",
                    "--roster",str(work / "roster.json"),"--snapshot",str(work / "snapshot.json"),
                    "--use-at-utc-s",str(request.use_at_utc_s),
                ],work,stdin)
            if (work / "unused-state").exists():
                raise ReplayError("Source admission unexpectedly attempted to create runtime state.")
        if code != 0:
            if b"unrecognized subcommand" in stderr and b"research-source-admission" in stderr:
                raise ReplayError("Source admission is unavailable in the configured Rust executable; rebuild it with research-source-admission support.")
            raise ReplayError("The Rust source admission contract rejected the built-in synthetic scenario.")
        if len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError("The source admission receipt exceeded its bound.")
        evidence = {name + "_sha256":utf8_sha256(read_registered_source(path,MAX_INPUT_BYTES)) for name,path in (
            ("rights","examples/research/source-admission/rights.synthetic.json"),
            ("historical_membership","examples/research/source-admission/historical-membership.synthetic.json"),
        )}
        receipt = archive_json(stdout.decode("utf-8"))
        projection = project_source_admission(receipt,request,inputs,evidence)
        return CallToolResult(content=[TextContent(type="text",text=json.dumps(projection,ensure_ascii=False))],
                              structuredContent=projection)
    except ReplayError as error:
        return tool_error(str(error))
    except (OSError,UnicodeError,ValueError,RecursionError,ValidationError,KeyError,TypeError):
        return tool_error("The synthetic source admission input or receipt is invalid; no real data admission was granted.")


async def check_baseline_plan_contract(binary: Path, supplied: dict[str, Any] | None) -> CallToolResult:
    try:
        adapter = load_local_adapter("baseline_plan")
        if supplied is None:
            raw = read_registered_source("examples/research/baseline/plan.synthetic.json",MAX_QUERY_BYTES)
            supplied = archive_json(raw.decode("utf-8"))
        else:
            raw = adapter.canonical_bytes(supplied)
        if not isinstance(supplied,dict) or len(raw) > MAX_QUERY_BYTES:
            raise ReplayError("The synthetic baseline plan must be an object of at most 65,536 UTF-8 bytes.")
        adapter.validate_plan(supplied)
        with TemporaryDirectory(prefix="alphalab-baseline-plan-mcp-") as directory:
            work = Path(directory)
            query = work / "plan.json"
            write_document(query,raw)
            with query.open("rb") as stdin:
                code,stdout,stderr = await run_process([str(binary),"--state",str(work / "unused-state"),
                                                       "research-baseline-plan"],work,stdin)
            if (work / "unused-state").exists():
                raise ReplayError("Baseline planning unexpectedly attempted to create runtime state.")
        if code != 0:
            if b"unrecognized subcommand" in stderr and b"research-baseline-plan" in stderr:
                raise ReplayError("Baseline planning is unavailable in the configured Rust executable; rebuild it with research-baseline-plan support.")
            raise ReplayError("The Rust baseline plan contract rejected the input.")
        if len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError("The baseline plan receipt exceeded its bound.")
        sources = {name:read_registered_source(path,MAX_INPUT_BYTES) for name,path in adapter.SOURCE_PATHS.items()}
        projection = adapter.project_receipt(archive_json(stdout.decode("utf-8")),supplied,raw,sources)
        return CallToolResult(content=[TextContent(type="text",text=json.dumps(projection,ensure_ascii=False))],
                              structuredContent=projection)
    except ReplayError as error:
        return tool_error(str(error))
    except (OSError,UnicodeError,ValueError,RecursionError,ValidationError,KeyError,TypeError):
        return tool_error("The baseline plan input or receipt is invalid; no execution or approval was granted.")


async def check_panel_clock_admission(binary: Path, supplied: dict[str, Any]) -> CallToolResult:
    try:
        adapter = load_local_adapter("panel_clocks")
        request = adapter.PanelClockInput.model_validate(supplied)
        with TemporaryDirectory(prefix="alphalab-panel-clock-mcp-") as directory:
            work = Path(directory)
            with open(os.devnull, "rb") as stdin:
                code, stdout, stderr = await run_process([
                    str(binary), "research-panel-clocks", "--fixture", request.fixture,
                ], work, stdin)
            if any(work.iterdir()):
                raise ReplayError("Panel clock inspection unexpectedly created runtime files.")
        if code != 0:
            if b"unrecognized subcommand" in stderr and b"research-panel-clocks" in stderr:
                raise ReplayError("Panel clock inspection is unavailable in the configured Rust executable.")
            raise ReplayError("The Rust panel clock command rejected the built-in synthetic fixture.")
        if len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError("The panel clock receipt exceeded its bound.")
        projection = adapter.project_receipt(archive_json(stdout.decode("utf-8")), request.fixture)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
            structuredContent=projection,
        )
    except ReplayError as error:
        return tool_error(str(error))
    except (OSError, UnicodeError, ValueError, RecursionError, KeyError, TypeError):
        return tool_error("The synthetic panel clock input or receipt is invalid.")


async def fixed_portfolio_study(binary: Path, case: OptimizationCase | None = None,
                                capital_minor: int | None = None, scenario: DepthScenario | None = None) -> CallToolResult:
    label = "portfolio order audit" if case is None else "portfolio optimization"
    command = "research-order-audit" if case is None else "research-portfolio-optimize"
    arguments = [] if case is None else ["--case", case]
    if capital_minor is not None:
        arguments.extend(["--capital-minor", str(capital_minor)])
    if scenario is not None:
        label, command = "portfolio depth replay", "research-portfolio-depth"
        arguments.extend(["--scenario", scenario])
    try:
        with TemporaryDirectory(prefix="alphalab-portfolio-mcp-") as directory:
            work = Path(directory)
            with open(os.devnull, "rb") as stdin:
                code, stdout, stderr = await run_process([str(binary), command, *arguments], work, stdin)
            if any(work.iterdir()):
                raise ReplayError(f"{label.capitalize()} unexpectedly created runtime files.")
        if code != 0:
            if b"unrecognized subcommand" in stderr and command.encode() in stderr:
                raise ReplayError(f"{label.capitalize()} is unavailable in the configured Rust executable.")
            raise ReplayError(f"The Rust {label} could not evaluate the fixed synthetic study.")
        if len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError(f"The {label} receipt exceeded its bound.")
        raw = archive_json(stdout.decode("utf-8"))
        if scenario is not None:
            projection = load_local_adapter("portfolio_depth").project_receipt(
                raw, read_registered_source, load_local_adapter("portfolio_optimizer"), case, scenario, capital_minor)
        elif case is None:
            projection = load_local_adapter("order_audit").project_receipt(raw, read_registered_source)
        else:
            projection = load_local_adapter("portfolio_optimizer").project_receipt(
                raw, read_registered_source, case, capital_minor)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
                              structuredContent=projection)
    except ReplayError as error:
        return tool_error(str(error))
    except (OSError, UnicodeError, ValueError, RecursionError, KeyError, TypeError, ArithmeticError, IndexError):
        return tool_error(f"The synthetic {label} receipt is invalid.")


async def check_admission(binary: Path, supplied: dict[str, Any] | None) -> CallToolResult:
    if isinstance(supplied, dict) and supplied.get("mode") == "synthetic_source_admission":
        return await check_source_admission(binary,supplied)
    if isinstance(supplied, dict) and supplied.get("mode") == "synthetic_panel_clock_check":
        return await check_panel_clock_admission(binary, supplied)
    try:
        if supplied is None:
            raw = read_registered_source("examples/research/draft.synthetic.json", MAX_QUERY_BYTES)
            supplied = json.loads(raw, parse_float=finite_number, parse_constant=finite_number, object_pairs_hook=unique_fields)
        else:
            raw = json.dumps(supplied, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if not isinstance(supplied, dict) or len(raw) > MAX_QUERY_BYTES:
            raise ReplayError("The synthetic admission contract must be an object of at most 65,536 UTF-8 bytes.")
        with TemporaryDirectory(prefix="alphalab-admission-mcp-") as directory:
            work = Path(directory)
            query = work / "contract.json"
            write_document(query, raw)
            with query.open("rb") as stdin:
                code, stdout, _ = await run_process([str(binary), "--state", str(work / "unused-state"), "research-evaluate"], work, stdin)
            if (work / "unused-state").exists():
                raise ReplayError("Admission unexpectedly attempted to create runtime state.")
        if code != 0:
            raise ReplayError("The Rust synthetic admission contract rejected the input.")
        if len(stdout) > MAX_QUERY_BYTES:
            raise ReplayError("The synthetic admission receipt exceeded its bound.")
        receipt = json.loads(stdout, parse_float=finite_number, parse_constant=finite_number, object_pairs_hook=unique_fields)
        parsed = AdmissionReceipt.model_validate(receipt)
        if (type(receipt["schema_version"]) is not int or receipt["validated"] is not False
                or receipt["deployment_permitted"] is not False):
            raise ReplayError("The synthetic admission receipt returned an invalid scope.")
        required = {"retail_constraints", "experiment_budget", "compute_budget", "cost_budget",
                    "code_sha256", "data_sha256", "protocol_sha256", *supplied["assertions"]}
        if supplied.get("f1_adv60") is not None:
            required.add("f1_adv60")
        gate_ids = [gate.id for gate in parsed.gates]
        gate_statuses = {gate.status for gate in parsed.gates}
        contract = "fail" if "fail" in gate_statuses else "blocked" if "blocked" in gate_statuses else "pass"
        expected_status = {"fail":"validation_failed", "blocked":"data_blocked", "pass":"research_candidate"}[contract]
        count = sum(value == "pass" for value in supplied["assertions"].values())
        if (set(gate_ids) != required or len(gate_ids) != len(required)
                or parsed.contract_status != contract or parsed.status != expected_status
                or parsed.candidate_id != supplied["candidate"]["id"]
                or parsed.evidence_completeness.passed != count
                or not math.isclose(parsed.evidence_completeness.ratio, count / 15, abs_tol=1e-12)):
            raise ReplayError("The synthetic admission receipt was inconsistent with its contract.")
        if ((parsed.f1_adv60.status == "not_supplied" and parsed.f1_adv60.mean is not None)
                or (parsed.f1_adv60.status == "pass" and (parsed.f1_adv60.mean is None or parsed.f1_adv60.mean <= 0))
                or (parsed.f1_adv60.status == "blocked" and parsed.f1_adv60.mean not in (None, 0))):
            raise ReplayError("The synthetic admission receipt returned inconsistent F1 evidence.")
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(receipt, ensure_ascii=False))],
                              structuredContent=receipt)
    except ReplayError as exc:
        return tool_error(str(exc))
    except (OSError, UnicodeError, ValueError, RecursionError, ValidationError, KeyError, TypeError):
        return tool_error("The synthetic admission input or receipt is invalid; no data access was granted.")


def check_qlib_risk(receipt: dict[str, Any], query_hash: str) -> None:
    """Bind the optional Qlib measurements to this replay's actual ledger."""
    invalid = ReplayError("Unbound or malformed Qlib risk report.")
    risk = receipt.get("qlib_risk")
    commit = "8a165037314818e6d6b93dc165841e5582063a74"
    common = {
        "schema_version": 1, "scope": "synthetic_qlib_portfolio_risk", "provenance": "RECONSTRUCTED_FROM_CHAT",
        "engine": "qlib.contrib.evaluate.risk_analysis", "engine_commit": commit, "mode": "product",
        "source_sha256": "f4440ebaab095d7f239f5ea53fc8d9f686a304262a10223afb07d93b9d1da636",
        "function_sha256": "858ff3db9498c8fd70e40f720525267374432ae8cde2af90da4595032e1ee909",
        "query_sha256": query_hash, "annualized_metrics": None, "out_of_sample_metrics": None,
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
    }
    if (not isinstance(risk, dict) or not audit_wire_flags(risk)
            or receipt.get("query_sha256") != query_hash or receipt.get("provenance") != common["provenance"]):
        raise invalid
    try:
        result = receipt["result"]
        if receipt["status"] == "blocked":
            if result is not None or risk != dict(common, status="blocked", reason="portfolio_blocked", metrics=None):
                raise invalid
            return
        bindings, periods = receipt["bindings"], result["periods"]
        if (result["ledger_verified"] is not True or result["engine_commit"] != commit
                or not 1 <= len(periods) <= 8 or len(periods) != len(bindings["periods"])
                or any(row["execution_utc_s"] != point["execution_utc_s"]
                       for row, point in zip(periods, bindings["periods"]))):
            raise invalid
        nav = [bindings["initial_cash_minor"], *(row["nav_minor"] for row in periods), result["ending_cash_minor"]]
        if any(type(n) is not int or not 0 <= n < 2**53 for n in nav):
            raise invalid
        if 0 in nav:
            if risk != dict(common, status="blocked", reason="nonpositive_nav", metrics=None):
                raise invalid
            return
        metrics, runtime = risk["metrics"], risk["runtime"]
        if (risk != dict(common, status="computed", reason=None, metrics=metrics, runtime=runtime,
                         interval_count=len(nav) - 1, nav_minor=nav, input_sha256=canonical_metadata_sha256(nav),
                         valuation_basis="initial_capital_then_execution_marks_then_liquidation_after_fees",
                         worker_sha256="7c6d4726510a97495d1987323c725fbf14655456dec74d2b885eaf68f8763042")
                or not all(type(n) is int for n in risk["nav_minor"])
                or set(runtime) != {"numpy", "pandas"} or not all(type(v) is str and v for v in runtime.values())
                or set(metrics) != {"max_drawdown", "geometric_mean_per_interval", "sample_log_return_std"}
                or not all(type(v) in (float, int) and math.isfinite(v) for v in metrics.values())
                or not 0 <= metrics["max_drawdown"] <= 1 or metrics["sample_log_return_std"] < 0
                or metrics["geometric_mean_per_interval"] < -1
                or not math.isclose(metrics["max_drawdown"], result["max_drawdown"], rel_tol=0, abs_tol=1e-12)):
            raise invalid
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise invalid from error


async def replay(
    binary: Path,
    name: str,
    fixture: str,
    fixture_files: tuple[str, ...],
    supplied: tuple[str, ...] | None,
    observations: str,
    qlib_risk: bool = False,
) -> CallToolResult:
    try:
        query, *rosters, scores, snapshot = load_documents(supplied, fixture, fixture_files)
        with TemporaryDirectory(prefix="alphalab-research-mcp-") as directory:
            work = Path(directory)
            args = [str(binary), "--state", str(work / "unused-state"), name]
            if qlib_risk:
                args.append("--qlib-risk")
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
            receipt = archive_json(receipt_text)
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
        if qlib_risk:
            check_qlib_risk(receipt, utf8_sha256(query))
        elif "qlib_risk" in receipt:
            raise ReplayError("Unrequested risk report.")
        return CallToolResult(
            content=[TextContent(type="text", text=receipt_text.strip())],
            structuredContent=receipt,
        )
    except ReplayError as exc:
        return tool_error(str(exc))
    except OSError:
        return tool_error("Could not read the bundled fixture, prepare scratch files, or start the configured Rust binary.")


async def compare_upstream(binary: Path, measure_resources: bool = False) -> CallToolResult:
    adapter = ROOT / "integrations" / "rdagent_baseline" / "compare.py"
    fixture = FIXTURES / "qlib" / "ic.synthetic.json"
    message = "The pinned upstream fixture comparison could not produce a valid receipt."
    try:
        with TemporaryDirectory(prefix="alphalab-upstream-mcp-") as directory, fixture.open("rb") as source:
            raw = source.read(MAX_QUERY_BYTES + 1)
            if not raw or len(raw) > MAX_QUERY_BYTES:
                raise ValueError("invalid bundled fixture size")
            work = Path(directory)
            query = work / "fixture.json"
            write_document(query, raw)
            command = [sys.executable, "-I", "-B", str(adapter), "--binary", str(binary)]
            if measure_resources:
                command.append("--measure-resources")
            with query.open("rb") as stdin:
                code, stdout, stderr = await run_process(command, work, stdin)
        if measure_resources and code == 2:
            if stdout:
                raise ValueError("failed comparison emitted a competing receipt")
            failure = project_upstream_failure(archive_json(stderr.decode("utf-8")), utf8_sha256(raw))
            return CallToolResult(isError=True,
                content=[TextContent(type="text", text=json.dumps(failure, ensure_ascii=False))],
                structuredContent=failure)
        receipt = archive_json(stdout.decode("utf-8"))
        projection = project_upstream_comparison(receipt, utf8_sha256(raw), code)
        if measure_resources:
            projection["resource_usage"] = project_upstream_usage(receipt.get("resource_usage"), completed=True)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(projection, ensure_ascii=False))],
            structuredContent=projection,
        )
    except (ReplayError, OSError, UnicodeError, ValueError, RecursionError):
        return tool_error(message)


def project_upstream_usage(value: Any, *, completed: bool = False) -> dict[str, Any]:
    scopes = {"method": "linux_wait4", "cpu_scope": "child_and_descendants_it_reaped",
              "wall_scope": "monotonic_before_launch_through_observed_reap"}
    if (not isinstance(value, dict) or set(value) != {*scopes, "arms"}
            or any(value.get(key) != expected for key, expected in scopes.items())
            or not isinstance(value["arms"], dict) or set(value["arms"]) != {"baseline", "current"}):
        raise ValueError("invalid resource measurement scope")
    arms = {}
    times = ("wall_ns", "user_cpu_us", "system_cpu_us")
    for name, arm in value["arms"].items():
        if not isinstance(arm, dict) or set(arm) != {"state", "exit_code", *times}:
            raise ValueError("invalid resource arm")
        state = arm["state"]
        if state in ("not_started", "launch_failed"):
            if any(arm[field] is not None for field in ("exit_code", *times)):
                raise ValueError("unstarted arm has invented usage")
        elif state in ("exited", "timed_out", "output_limit", "interrupted"):
            if (type(arm["exit_code"]) is not int or not -128 <= arm["exit_code"] <= 255
                    or any(type(arm[field]) is not int or not 0 <= arm[field] <= 9_007_199_254_740_991 for field in times)):
                raise ValueError("invalid observed resource values")
        else:
            raise ValueError("unknown resource state")
        if completed and (state != "exited" or arm["exit_code"] != 0):
            raise ValueError("comparison did not complete both arms")
        arms[name] = dict(arm)
    if arms["current"]["state"] != "not_started" and (
            arms["baseline"]["state"] != "exited" or arms["baseline"]["exit_code"] != 0):
        raise ValueError("resource arms are out of sequence")
    return {**scopes, "arms": arms}


def project_upstream_failure(value: Any, input_sha256: str) -> dict[str, Any]:
    safe_errors = {
        "baseline_execution_failed", "current_execution_failed", "baseline_timed_out", "current_timed_out",
        "baseline_output_too_large", "current_output_too_large", "baseline_invalid_receipt", "current_invalid_receipt",
        "baseline_provenance_mismatch", "current_provenance_mismatch", "current_binary_unavailable",
        "comparison_execution_failed", "comparison_period_mismatch", "comparison_metric_undefined",
        "incompatible_factor_coverage", "unsupported_comparison_panel", "runtime_dependency_missing",
        "runtime_version_mismatch", "linux_wait4_unavailable",
    }
    fields = {"error", "resource_usage", "input_sha256", "synthetic_only", "controlled_baseline_study",
              "research_validated", "deployment_permitted"}
    if (not isinstance(value, dict) or set(value) != fields or type(value.get("error")) is not str
            or value["error"] not in safe_errors or value["input_sha256"] != input_sha256
            or value["synthetic_only"] is not True or value["controlled_baseline_study"] != "NOT_RUN"
            or value["research_validated"] is not False or value["deployment_permitted"] is not False):
        raise ValueError("invalid metered comparison failure")
    usage = project_upstream_usage(value["resource_usage"])
    before_current = {"incompatible_factor_coverage", "unsupported_comparison_panel", "runtime_dependency_missing"}
    if value["error"] in before_current:
        baseline = usage["arms"]["baseline"]
        if baseline["state"] != "exited" or baseline["exit_code"] == 0 or usage["arms"]["current"]["state"] != "not_started":
            raise ValueError("inconsistent baseline worker failure")
    if value["error"] in {"current_binary_unavailable", "linux_wait4_unavailable"}:
        if any(row["state"] != "not_started" for row in usage["arms"].values()):
            raise ValueError("unexpected measurements before launch")
    for arm in ("baseline", "current"):
        if value["error"] == arm + "_execution_failed" and (
                usage["arms"][arm]["state"] != "exited" or usage["arms"][arm]["exit_code"] == 0):
            raise ValueError("inconsistent failed exit")
        for suffix, state in (("timed_out", "timed_out"), ("output_too_large", "output_limit")):
            if value["error"] == arm + "_" + suffix and usage["arms"][arm]["state"] != state:
                raise ValueError("inconsistent interrupted measurement")
    return {
        "schema_version": 1, "scope": "synthetic_rdagent_pinned_qlib_ic_comparison", "status": "failed",
        "error": value["error"], "message": "The fixed component comparison failed. See each process's recorded state and usage.",
        "input_sha256": input_sha256, "resource_usage": usage,
        "full_rdagent_workflow_executed": False, "controlled_baseline_study": "NOT_RUN",
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
    }


def project_upstream_comparison(receipt: Any, input_sha256: str, code: int) -> dict[str, Any]:
    if (
        not isinstance(receipt, dict) or not audit_wire_flags(receipt)
        or receipt["schema_version"] != 1
        or receipt.get("scope") != "synthetic_rdagent_pinned_qlib_ic_comparison"
        or code not in (0, 1) or receipt.get("status") != ("matched" if code == 0 else "mismatched")
        or receipt.get("input_sha256") != input_sha256
        or receipt.get("full_rdagent_workflow_executed") is not False
        or receipt.get("controlled_baseline_study") != "NOT_RUN"
        or receipt.get("costs") != {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0}
    ):
        raise ValueError("invalid comparison receipt")
    source = receipt.get("source")
    coverage = receipt.get("coverage")
    periods = receipt.get("periods")
    runtime = receipt.get("runtime")
    tolerance = receipt.get("absolute_tolerance")
    commits = ("rdagent_commit", "rdagent_qlib_pin", "current_qlib_commit")
    hashes = ("extraction_sha256", "rdagent_coverage_extraction_sha256", "input_adapter_sha256", "current_worker_sha256")
    coverage_counts = ("expected_rows", "candidate_rows", "expected_duplicate_rows", "candidate_duplicate_rows",
                       "missing_keys", "extra_keys")
    if (
        not isinstance(source, dict) or source.get("shared_upstream_blob") is not True or source.get("license") != "MIT"
        or not all(isinstance(source.get(name), str) and re.fullmatch(r"[0-9a-f]{40}", source[name]) for name in commits)
        or not all(isinstance(source.get(name), str) and HEX_DIGEST.fullmatch(source[name]) for name in hashes)
        or not isinstance(coverage, dict) or coverage.get("exact_unique_roster_match") is not True
        or coverage.get("component") != "rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator"
        or type(coverage.get("rdagent_index_jaccard")) not in (int, float) or coverage["rdagent_index_jaccard"] != 1
        or not all(type(coverage.get(name)) is int and coverage[name] >= 0 for name in coverage_counts)
        or not 0 < coverage["expected_rows"] == coverage["candidate_rows"]
        or any(coverage[name] for name in coverage_counts[2:])
        or not isinstance(periods, list) or not 1 <= len(periods) <= 32
        or not isinstance(runtime, dict) or set(runtime) != {"python", "numpy", "pandas", "scipy"}
        or not all(isinstance(version, str) and re.fullmatch(r"[0-9A-Za-z.+_-]{1,40}", version) for version in runtime.values())
        or type(tolerance) not in (int, float) or not 0 < tolerance < 1
    ):
        raise ValueError("invalid comparison lineage")
    numeric_fields = ("decision_utc_s", "label_end_utc_s", "sample_size")
    metrics = ("pearson_ic", "rank_ic")
    detailed = []
    for period in periods:
        if not isinstance(period, dict) or not all(type(period.get(key)) is int and period[key] >= 0 for key in numeric_fields):
            raise ValueError("invalid comparison period")
        parsed = {key: period[key] for key in numeric_fields}
        for key in metrics:
            pair = period.get(key)
            if not isinstance(pair, dict) or set(pair) != {"baseline", "current", "absolute_difference"} or not all(
                type(number) in (int, float) and math.isfinite(number) for number in pair.values()
            ):
                raise ValueError("invalid comparison metric")
            if pair["absolute_difference"] != abs(pair["baseline"] - pair["current"]):
                raise ValueError("invalid comparison delta")
            parsed[key] = pair
        detailed.append(parsed)
    matched = all(period[key]["absolute_difference"] <= tolerance for period in detailed for key in metrics)
    if matched != (code == 0) or sum(period["sample_size"] for period in detailed) != coverage["candidate_rows"]:
        raise ValueError("invalid comparison summary")
    fields = (
        "schema_version", "scope", "status", "input_sha256", "runtime", "absolute_tolerance",
        "full_rdagent_workflow_executed", "controlled_baseline_study", "costs",
        "synthetic_only", "research_validated", "deployment_permitted",
    )
    return {
        **{name: receipt[name] for name in fields},
        "source": {name: source[name] for name in (*commits, *hashes, "shared_upstream_blob", "license")},
        "coverage": {name: coverage[name] for name in (*coverage_counts, "component",
                     "exact_unique_roster_match", "rdagent_index_jaccard")},
        "periods": detailed,
    }


def build_server(
    binary: Path, catalog: FactorCatalog | None = None, runs: SyntheticRuns | None = None,
    audit: ResearchAudit | None = None, baseline_enabled: bool = False,
    history_enabled: bool = False, read_tools_enabled: bool = False,
    cancellation: LoopbackService | None = None,
    planning_enabled: bool = False, grid_enabled: bool = False, baseline_plan_enabled: bool = False,
    component_study_enabled: bool = False,
    order_audit_enabled: bool = False, optimizer_enabled: bool = False,
    depth_enabled: bool = False,
) -> ResearchServer:
    server = ResearchServer(
        catalog_enabled=catalog is not None, runs_enabled=runs is not None, audit_enabled=audit is not None,
        baseline_enabled=baseline_enabled, history_enabled=history_enabled and runs is not None,
        read_tools_enabled=read_tools_enabled, cancel_enabled=cancellation is not None,
        planning_enabled=planning_enabled and runs is not None,
        grid_enabled=grid_enabled and runs is not None,
        baseline_plan_enabled=baseline_plan_enabled,
        component_study_enabled=component_study_enabled and runs is not None,
        order_audit_enabled=read_tools_enabled and order_audit_enabled,
        optimizer_enabled=optimizer_enabled,
        depth_enabled=depth_enabled,
    )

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
    async def research_portfolio_replay(input: PortfolioInput | None = None, qlib_risk: bool = False) -> CallToolResult:
        """Replay a synthetic portfolio. Set qlib_risk to run Qlib on after-fee NAV intervals without annualization."""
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
            supplied, "quotes", qlib_risk=qlib_risk,
        )

    if optimizer_enabled:
        @server.tool(annotations=READ_ONLY)
        async def research_portfolio_optimize(
            case: OptimizationCase, capital_minor: Annotated[int, Strict(), Field(ge=1, le=1_000_000_000)] | None = None,
        ) -> CallToolResult:
            """Check a fixed Qlib case. Optional cash sizes a separate PyPortfolioOpt estimate for gmv or mvo."""
            return await fixed_portfolio_study(binary, case, capital_minor)

    if depth_enabled:
        @server.tool(annotations=READ_ONLY)
        async def research_portfolio_depth(
            case: Literal["gmv", "mvo"], scenario: DepthScenario = "reference",
            capital_minor: Annotated[int, Strict(), Field(ge=1, le=1_000_000_000)] = 10000,
        ) -> CallToolResult:
            """Simulate an all-cash entry with frozen OpenBB quotes and NautilusTrader depth. Report blocks and unfilled lots."""
            return await fixed_portfolio_study(binary, case, capital_minor, scenario)

    if read_tools_enabled:
        if order_audit_enabled:
            @server.tool(annotations=READ_ONLY)
            async def inspect_portfolio_orders() -> CallToolResult:
                """Read the fixed synthetic portfolio order audit."""
                return await fixed_portfolio_study(binary)

        @server.tool(annotations=READ_ONLY)
        async def check_data_admission(input: dict[str, Any] | None = None) -> CallToolResult:
            """Check a synthetic contract; omit input for the bundled draft.

            For the fixed source fixture, supply exactly mode='synthetic_source_admission',
            use_at_utc_s and cutoff_utc_s. For source clocks, supply exactly
            mode='synthetic_panel_clock_check' and a fixed PIT fixture.
            """
            return await check_admission(binary, input)

        @server.tool(annotations=READ_ONLY)
        async def list_datasets() -> CallToolResult:
            """List only registered local synthetic originals and their metadata, never a real-data entitlement catalog."""
            return await registered_datasets(binary)

        if runs is not None:
            @server.tool(annotations=READ_ONLY)
            async def get_backtest_results(run_id: RunId, attempt: ReadAttempt) -> CallToolResult:
                """Read one explicit stored synthetic attempt, including its failure; never rerun or substitute the newest result."""
                return await runs.backtest_result(run_id, attempt)

            if order_audit_enabled:
                @server.tool(annotations=READ_ONLY)
                async def get_portfolio_order_evidence(run_id: RunId, attempt: ReadAttempt) -> CallToolResult:
                    """Read persisted order evidence for one owned synthetic portfolio attempt."""
                    return await runs.attempt_orders(run_id, attempt)

    if baseline_plan_enabled:
        @server.tool(annotations=READ_ONLY)
        async def check_baseline_plan(plan: dict[str, Any] | None = None) -> CallToolResult:
            """Check a synthetic baseline plan without executing or authorizing it; omit plan for the bundled example."""
            return await check_baseline_plan_contract(binary,plan)

    if cancellation is not None:
        load_local_adapter("cancellation").register_cancel_tool(server, cancellation, loopback_error=LoopbackError, tool_error=tool_error)

    if planning_enabled and runs is not None:
        load_local_adapter("planning").register_plan_tool(
            server, runs, loopback_error=LoopbackError, tool_error=tool_error,
            project_clocks=load_local_adapter("panel_clocks").project_receipt,
        )
    if grid_enabled and runs is not None:
        load_local_adapter("grid").register_grid_tool(server, runs, loopback_error=LoopbackError, tool_error=tool_error)
    if component_study_enabled and runs is not None:
        load_local_adapter("component_study").register_tool(
            server, runs, loopback_error=LoopbackError, tool_error=tool_error,
        )
        load_local_adapter("component_campaign").register_tool(
            server, runs, loopback_error=LoopbackError, tool_error=tool_error,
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
            idempotency_key: RunKey, question: RunQuestion, fixture: SyntheticRunFixture, budget_units: RunBudget,
            component_campaign: ComponentCampaignKey | None = None,
        ) -> CallToolResult:
            """Create or read one synthetic research run. Owner approval is a separate operation."""
            if not question.strip() or any(unicodedata.category(char) == "Cc" for char in question):
                return tool_error("Supply a nonblank research question without control characters.")
            if fixture in COMPONENT_SUFFIX:
                suffix = COMPONENT_SUFFIX[fixture]
                if (budget_units != 1 or not idempotency_key.endswith(suffix)
                        or not COMPONENT_KEY.fullmatch(idempotency_key.removesuffix(suffix))):
                    return tool_error("A component run requires its fixed key suffix and exactly one budget unit.")
            if fixture in ORDER_FIXTURES and budget_units != 1:
                return tool_error("A fixed order case requires exactly one budget unit.")
            if fixture in OPTIMIZER_FIXTURES and budget_units != 1:
                return tool_error("A fixed optimizer case requires exactly one budget unit.")
            if component_campaign is not None and (
                fixture not in COMPONENT_SUFFIX or idempotency_key not in {
                    f"{component_campaign}.r{repetition}{COMPONENT_SUFFIX[fixture]}" for repetition in (1, 2, 3)
                }
            ):
                return tool_error("A campaign run requires a component fixture and its canonical campaign slot key.")
            submission = {
                "idempotency_key": idempotency_key,
                "question": question,
                "fixture": fixture,
                "budget_units": budget_units,
            }
            if component_campaign is not None:
                submission["component_campaign"] = component_campaign
            return await runs.call(submission=submission)

        @server.tool(annotations=READ_ONLY)
        async def get_run_status(run_id: RunId) -> CallToolResult:
            """Read a synthetic research run and its available evidence."""
            return await runs.call(run_id=run_id)

        if history_enabled:
            @server.tool(annotations=READ_ONLY)
            async def search_research(
                query: HistoryQuery | None = None, fixture: RunFixture | None = None,
                status: AttemptStatus | None = None, limit: HistoryLimit | None = None,
                cursor: HistoryCursor | None = None, match_mode: HistoryMatchMode | None = None,
            ) -> CallToolResult:
                """Search only the configured owner's synthetic attempts. Related mode uses word overlap."""
                if query is None and fixture is None and status is None:
                    return tool_error("Supply at least one research history filter.")
                if query is not None and (not query.strip() or any(unicodedata.category(char) == "Cc" for char in query)):
                    return tool_error("Supply a research query without control characters.")
                if match_mode == "related" and query is None:
                    return tool_error("Related history search requires a query.")
                filters = {"query": query, "fixture": fixture, "status": status, "limit": limit,
                           "cursor": cursor, "match_mode": match_mode}
                return await runs.read_history(
                    "search", {name: value for name, value in filters.items() if value is not None},
                )

            @server.tool(annotations=READ_ONLY)
            async def compare_factors(left: HistoryAttempt, right: HistoryAttempt) -> CallToolResult:
                """Compare two stored synthetic attempts by reference without running either."""
                return await runs.read_history("compare", {"left": left.model_dump(), "right": right.model_dump()})

            @server.tool(annotations=READ_ONLY)
            async def search_factor_history(
                anchor: FactorHistoryAnchor, match_on: FactorMatchOn | None = None,
                status: AttemptStatus | None = None, limit: HistoryLimit | None = None,
                cursor: FactorHistoryCursor | None = None,
            ) -> CallToolResult:
                """Find terminal attempts with matching stored synthetic factor or factor and data identities."""
                fields = {"anchor": anchor.model_dump(), "match_on": match_on, "status": status,
                          "limit": limit, "cursor": cursor}
                return await runs.read_history(
                    "factor-history", {name: value for name, value in fields.items() if value is not None},
                )

    if audit is not None:
        @server.tool(annotations=READ_ONLY)
        async def get_audit_evidence(review_id: RunId) -> CallToolResult:
            """Read the assigned review's archived synthetic source and immutable evidence."""
            return await audit.call(review_id)

        @server.tool(annotations=SUBMIT_RUN)
        async def verify_research_attempt(
            review_id: RunId, definition_sha256: AuditDigest, manifest_sha256: AuditDigest,
        ) -> CallToolResult:
            """Request the immutable deterministic check for the assigned archived attempt."""
            return await audit.call(review_id, {
                "definition_sha256": definition_sha256, "manifest_sha256": manifest_sha256,
            })

    if baseline_enabled:
        @server.tool(annotations=READ_ONLY)
        async def compare_upstream_fixture(measure_resources: Annotated[bool, Strict()] = False) -> CallToolResult:
            """Compare the bundled synthetic fixture; optionally observe process CPU and wall usage."""
            return await compare_upstream(binary, measure_resources)

    return server


def build_evidence_server(
    role: Literal["researcher", "reviewer"], transport: SyntheticRuns | ResearchAudit,
) -> EvidenceRoleServer:
    server = EvidenceRoleServer(role)
    if role == "researcher":
        @server.tool(annotations=READ_ONLY)
        async def get_run_status(run_id: RunId) -> CallToolResult:
            """Read the permitted synthetic run and its archived evidence without executing work."""
            return await transport.call(run_id=run_id)
    else:
        @server.tool(annotations=READ_ONLY)
        async def get_audit_evidence(review_id: RunId) -> CallToolResult:
            """Read the permitted review's archived evidence without creating a verification."""
            return await transport.call(review_id)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-role", choices=("researcher", "reviewer"),
        help="Expose only the role's evidence read using ALPHALAB_EVIDENCE_URL and ALPHALAB_EVIDENCE_TOKEN.",
    )
    parser.add_argument(
        "--binary",
        type=Path,
        default=ROOT / "target" / "release" / "alpha-lab",
        help="Host path to the trusted AlphaLab release binary.",
    )
    args = parser.parse_args()
    if args.evidence_role is not None:
        # Do not consult the binary or any ordinary tool/grant environment in this mode.
        transport_type = SyntheticRuns if args.evidence_role == "researcher" else ResearchAudit
        try:
            transport = transport_type.configured(
                "Evidence role", "ALPHALAB_EVIDENCE_URL", "ALPHALAB_EVIDENCE_TOKEN", HEX_DIGEST,
            )
        except LoopbackError as exc:
            parser.error(str(exc))
        if transport is None:
            parser.error("Evidence role requires ALPHALAB_EVIDENCE_URL and ALPHALAB_EVIDENCE_TOKEN.")
        build_evidence_server(args.evidence_role, transport).run(transport="stdio")
        return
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
    try:
        audit = ResearchAudit.configured(
            "Research audit tools", "RESEARCH_AUDIT_URL", "RESEARCH_AUDITOR_TOKEN", HEX_DIGEST,
        )
    except LoopbackError as exc:
        print(str(exc), file=sys.stderr)
        audit = None
    baseline_enabled = (
        os.environ.get("ALPHALAB_BASELINE_TOOLS") == "1"
        and (ROOT / "integrations" / "rdagent_baseline" / "compare.py").is_file()
    )
    history_enabled = os.environ.get("ALPHALAB_RESEARCH_HISTORY_TOOLS") == "1"
    read_tools_enabled = os.environ.get("ALPHALAB_RESEARCH_READ_TOOLS") == "1"
    order_audit_enabled = os.environ.get("ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS") == "1"
    optimizer_enabled = os.environ.get("ALPHALAB_PORTFOLIO_OPTIMIZER_TOOLS") == "1"
    depth_enabled = os.environ.get("ALPHALAB_PORTFOLIO_DEPTH_TOOLS") == "1"
    cancellation = None
    if os.environ.get("ALPHALAB_RESEARCH_CANCEL_TOOLS") == "1":
        try:
            cancellation = LoopbackService.configured(
                "Research cancellation tool", "SYNTHETIC_CANCEL_URL", "SYNTHETIC_CANCEL_TOKEN", HEX_DIGEST,
            )
        except LoopbackError as exc:
            print(str(exc), file=sys.stderr)
    planning_enabled = os.environ.get("ALPHALAB_RESEARCH_PLANNING_TOOLS") == "1"
    grid_enabled = os.environ.get("ALPHALAB_RESEARCH_GRID_TOOLS") == "1"
    baseline_plan_enabled = os.environ.get("ALPHALAB_BASELINE_PLAN_TOOLS") == "1"
    component_study_enabled = os.environ.get("ALPHALAB_COMPONENT_STUDY_TOOLS") == "1"
    build_server(binary, catalog, runs, audit, baseline_enabled, history_enabled, read_tools_enabled,
                 cancellation, planning_enabled, grid_enabled, baseline_plan_enabled,
                 component_study_enabled, order_audit_enabled, optimizer_enabled, depth_enabled).run(transport="stdio")


if __name__ == "__main__":
    main()
