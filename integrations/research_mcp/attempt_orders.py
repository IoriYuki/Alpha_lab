"""Strict MCP projection of persisted, owner-scoped portfolio order evidence."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Attempt = Annotated[int, Field(ge=1, le=30)]
Count = Annotated[int, Field(ge=0, le=64)]
Ordinal = Annotated[int, Field(ge=1, le=64)]
Period = Annotated[int, Field(ge=1, le=3)]
Clock = Annotated[int, Field(ge=0, le=253402300799)]
Amount = Annotated[int, Field(ge=0, le=(1 << 53) - 1)]
PositiveAmount = Annotated[int, Field(ge=1, le=(1 << 53) - 1)]
Instrument = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
BlockReason = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")]
Fixture = Literal["portfolio_v1", "portfolio_study_baseline_v1", "portfolio_study_candidate_v1"]
FIXTURE_PINS = {
    "portfolio_v1": (
        "5b64d4846384d8f2129b13bc6460babe7e674edb4cf4ba92c3b110a486293389",
        "76a7d822d48df1ad7ff4d2a26a8faecdc1543f29460fc6933d7b662f12e42b2d",
    ),
    "portfolio_study_baseline_v1": (
        "4612593da3afcea2c241fe9bc2d6334fadaa93c1dde1be9708bd32339ec2a0e1",
        "f2de469b10ddb959db1d9e85225a0cef3c79d1b925200e3c5aab8e362de78d7d",
    ),
    "portfolio_study_candidate_v1": (
        "44cda9c27ff1103e5b3a153f8454db8a96795c5c7391f706a89ffa7e1b1115a9",
        "07e25d840420ea9d5a6d167cd02549e15703b857511a64b06d935f73000b495f",
    ),
}
ERRORS_BY_STATUS = {
    "failed": {"worker_failed", "approval_expired", "lease_expired", "worker_build_mismatch"},
    "interrupted": {"service_restarted"},
    "cancelled": {"owner_cancelled"},
}
TRADE_BLOCKS = {"insufficient_sellable_quantity", "incomplete_panel", "invalid_price", "invalid_capacity", "insufficient_liquidity",
                "notional_out_of_range", "insufficient_cash", "cash_out_of_range", "fees_out_of_range"}
BLOCK_REASONS = {
    "settlement": {"settlement_document_missing", "calendar_coverage_missing", "outside_trading_session",
                   "settlement_rule_not_effective"},
    "rules": {"outside_rule_window"},
    "roster": {"outside_effective_window", "not_yet_available", "unknown_clock"},
    "score": {"incomplete_panel", "unrepresentable_score", "insufficient_members"},
    "mark": {"incomplete_panel", "invalid_mark", "nav_out_of_range"},
    "buy": TRADE_BLOCKS,
    "sell": TRADE_BLOCKS,
    "liquidation": TRADE_BLOCKS,
    "accounting": {"gross_pnl_out_of_range"},
    "worker": {"input_too_large"},
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ArchivedOrder(Closed):
    ordinal: Ordinal
    period: Period | None
    tick_utc_s: Clock
    instrument: Instrument
    side: Literal["buy", "sell"]
    quantity: PositiveAmount
    price_minor: PositiveAmount
    fee_minor: Amount
    cash_after_minor: Amount
    execution_sha256: Digest


class Ledger(Closed):
    engine: Literal["qlib.backtest.position.Position.update_order"]
    engine_commit: Literal["8a165037314818e6d6b93dc165841e5582063a74"]
    worker_sha256: Digest
    input_sha256: Digest
    fill_count: Count


class Block(Closed):
    stage: Literal["settlement", "rules", "roster", "score", "mark", "buy", "sell", "liquidation", "accounting", "worker"]
    reason: BlockReason
    period: Period | None
    tick_utc_s: Clock
    instrument: Instrument | None
    block_sha256: Digest


class Receipt(Closed):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    scope: Literal["synthetic_archived_portfolio_orders"]
    run_id: RunId
    attempt: Attempt
    fixture: Fixture
    attempt_status: Literal["succeeded", "blocked", "failed", "interrupted", "cancelled"]
    definition_sha256: Digest
    approval_sha256: Digest
    manifest_sha256: Digest
    result_sha256: Digest | None
    inputs_sha256: Digest
    query_sha256: Digest
    coverage: Literal["archived_fills", "archived_block", "no_archived_result"]
    orders: Annotated[list[ArchivedOrder], Field(max_length=64)]
    ledger: Ledger | None
    block: Block | None
    error: Literal["worker_failed", "approval_expired", "worker_build_mismatch",
                   "lease_expired", "service_restarted", "owner_cancelled"] | None
    archived_fill_count: Count | None
    predeclared_intent_count: None
    unreached_count: None
    fully_known_fill_rate: None
    recomputed: Literal[False]
    synthetic_only: Literal[True]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


def canonical_sha(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


ORDER_PAYLOAD = ("period", "instrument", "side", "quantity", "price_minor", "fee_minor", "cash_after_minor")
EXECUTION_FIELDS = {*ORDER_PAYLOAD, "execution_utc_s", "available_lots", "filled_lots", "notional_minor", "selection_sha256"}
LEDGER_FIELDS = ("engine", "engine_commit", "worker_sha256", "input_sha256")
BLOCK_FIELDS = ("stage", "reason", "period", "tick_utc_s", "instrument")


def check_fill_archive(receipt: Receipt, raw_result: dict[str, Any]) -> None:
    result = raw_result["result"]
    rows = result["executions"]
    if (not isinstance(rows, list) or len(rows) != len(receipt.orders)
            or receipt.archived_fill_count != len(rows) or result["ledger_verified"] is not True):
        raise ValueError("Archived order selection does not contain the complete verified fill list.")
    expected_ledger = {key: result[key] for key in LEDGER_FIELDS}
    expected_ledger["fill_count"] = len(rows)
    if receipt.ledger is None or receipt.ledger.model_dump() != expected_ledger:
        raise ValueError("Order receipt does not bind the archived ledger.")
    for number, (row, original) in enumerate(zip(receipt.orders, rows, strict=True), 1):
        if not isinstance(original, dict) or set(original) != EXECUTION_FIELDS:
            raise ValueError("Unknown original execution format.")
        projected = {key: original[key] for key in ORDER_PAYLOAD}
        projected.update(ordinal=number, tick_utc_s=original["execution_utc_s"],
                         execution_sha256=canonical_sha(original))
        if canonical_sha(row.model_dump()) != canonical_sha(projected):
            raise ValueError("Order receipt differs from its original execution.")


def check_block_archive(receipt: Receipt, raw_result: dict[str, Any]) -> None:
    original = raw_result["block"]
    if not isinstance(original, dict):
        raise ValueError("Archived portfolio block is unavailable.")
    projected = {key: original.get(key) for key in BLOCK_FIELDS}
    projected["block_sha256"] = canonical_sha(original)
    block = receipt.block
    if (block is None or block.reason not in BLOCK_REASONS[block.stage]
            or canonical_sha(block.model_dump()) != canonical_sha(projected)):
        raise ValueError("Order receipt differs from its original archived block.")


def project_receipt(value: Any, run_id: str, attempt: int, archive: dict[str, Any]) -> dict[str, Any]:
    """Bind the compact response to the already schema-validated same-owner run archive."""
    receipt = Receipt.model_validate(value)
    flags = {"recomputed": False, "synthetic_only": True, "research_validated": False, "deployment_permitted": False}
    if (receipt.run_id != run_id or receipt.attempt != attempt
            or (receipt.query_sha256, receipt.inputs_sha256) != FIXTURE_PINS[receipt.fixture]
            or any(value[key] is not verdict for key, verdict in flags.items())):
        raise ValueError("Archived portfolio order scope, request or source binding mismatch.")
    status = receipt.attempt_status
    coverage = {"succeeded": "archived_fills", "blocked": "archived_block"}.get(status, "no_archived_result")
    if (receipt.coverage != coverage or (receipt.result_sha256 is not None) != (status in ("succeeded", "blocked"))
            or (receipt.block is not None) != (status == "blocked")
            or (status != "succeeded" and (receipt.orders or receipt.ledger is not None or receipt.archived_fill_count is not None))
            or (coverage == "no_archived_result" and receipt.error not in ERRORS_BY_STATUS[status])
            or (coverage != "no_archived_result" and receipt.error is not None)):
        raise ValueError("Archived portfolio evidence is inconsistent with its terminal outcome.")
    if archive["run_id"] != run_id or archive["definition"]["fixture"] != receipt.fixture:
        raise ValueError("Order receipt does not match the owned run archive.")
    if archive["definition"]["inputs"]["sha256"] != receipt.inputs_sha256:
        raise ValueError("Order receipt input digest differs from the owned run archive.")
    if (archive["definition_sha256"] != receipt.definition_sha256
            or canonical_sha(archive["definition"]) != receipt.definition_sha256):
        raise ValueError("Order receipt does not bind the archived definition.")
    selected = next((item for item in archive["attempts"] if item["attempt"] == attempt), None)
    if selected is None or selected["status"] != status:
        raise ValueError("Order receipt does not bind an owned terminal attempt.")
    manifest = selected["manifest"]
    if (selected["manifest_sha256"] != receipt.manifest_sha256
            or canonical_sha(manifest) != receipt.manifest_sha256
            or manifest["approval_sha256"] != receipt.approval_sha256
            or manifest["result_sha256"] != receipt.result_sha256 or manifest["error"] != receipt.error):
        raise ValueError("Order receipt hashes do not bind the selected attempt evidence.")
    raw_result = selected["result"]
    if status in ("succeeded", "blocked"):
        if (raw_result["query_sha256"] != receipt.query_sha256
                or canonical_sha(raw_result) != receipt.result_sha256):
            raise ValueError("Order receipt does not bind the archived result.")
        if status == "succeeded":
            check_fill_archive(receipt, raw_result)
        else:
            check_block_archive(receipt, raw_result)
    elif raw_result is not None:
        raise ValueError("A result-free order receipt contradicts its archived attempt.")
    return receipt.model_dump()
