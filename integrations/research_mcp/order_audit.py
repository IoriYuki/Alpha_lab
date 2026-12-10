"""Close the MCP projection over the fixed synthetic portfolio order audit."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Annotated, Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0, le=18)]
Clock = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
Ordinal = Annotated[int, Field(ge=1, le=6)]
Period = Annotated[int, Field(ge=1, le=3)]
Amount = Annotated[int, Field(ge=0, le=(1 << 53) - 1)]
PositiveAmount = Annotated[int, Field(ge=1, le=(1 << 53) - 1)]
Instrument = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
Status = Literal["filled", "rejected", "unknown", "unreached", "unassessed"]
CASE_IDS = ("reference", "zero_capacity", "missing_ask")
PROTOCOL_PATH = "examples/research/order-audit/protocol.synthetic.json"
PROTOCOL_SHA256 = "2b92c774249e6ed289cd78b48146a6caab5702720885394af858e046e4efdc58"
PORTFOLIO_PATH = "examples/research/portfolio"
SOURCE_SLOTS = ("query", "scores", "quotes", "roster1", "roster2", "roster3", "settlement")
WORKER_SHA256 = "95b18a74b3537fed15dcd7c9f9ef994a640a3cfc1b692180d83603c9c35d8030"
ORDER_FIELDS = {"ordinal", "period", "tick_utc_s", "instrument", "side"}
REASONS = {"filled": None, "rejected": "insufficient_liquidity", "unknown": "incomplete_panel",
           "unreached": "earlier_order_blocked", "unassessed": "replay_unavailable"}
KNOWN_STATUSES = {
    "reference": ("filled",) * 6,
    "zero_capacity": ("filled", "filled", "filled", "rejected", "unreached", "unreached"),
    "missing_ask": ("filled", "filled", "filled", "unknown", "unreached", "unreached"),
}
# Canonical execution and failure objects for the frozen protocol, including its settlement evidence.
COMMON_PREFIX = (
    "5ac413c4e32238aaadab870ee7bf6bcc732fbe529df71b810a173424580e1a9d",
    "e8fa6c29dea33ae4bae0ced7db84227d73e529bf22243a476815ad5862d645d0",
    "3d6f3c149fc676cb21c1e1c862960237391474a2cc1b52618c51f0823b8cf4f8",
)
KNOWN_EVIDENCE = {
    "reference": COMMON_PREFIX + (
        "eb4fc9d659110880748f97db04ea6fed457623aa443b5f2c4eeb68ce870223c7",
        "696c7bc4e2c173c77eece3df5009083cd256966388dce700b61e8be39d656482",
        "b5b29bf516c1a52ef31d426fc4d34f23bb2aa73efe630bb9779ef40a62e36ddd",
    ),
    "zero_capacity": COMMON_PREFIX + ("5678f5860b991587ec9a04aae26d2533ac2fb67faae89a1c175f9c04edb15cf9", None, None),
    "missing_ask": COMMON_PREFIX + ("4ad75e14f6511a64060ae73ac31b313e592902c7391d315f79f6535b0891a11f", None, None),
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SourcePins(Closed):
    query: Digest
    scores: Digest
    quotes: Digest
    roster1: Digest
    roster2: Digest
    roster3: Digest
    settlement: Digest


class StatusCounts(Closed):
    filled: Count
    rejected: Count
    unknown: Count
    unreached: Count
    unassessed: Count


class Fraction(Closed):
    numerator: Count
    denominator: Annotated[int, Field(ge=1, le=18)]


class Summary(Closed):
    status_counts: StatusCounts
    confirmed_fill_fraction: Fraction | None
    fully_known_fill_rate: Fraction | None


class LedgerProof(Closed):
    status: Literal["verified"]
    fill_count: Annotated[int, Field(ge=0, le=6)]
    engine: Literal["qlib.backtest.position.Position.update_order"]
    engine_commit: Literal["8a165037314818e6d6b93dc165841e5582063a74"]
    input_sha256: Digest
    worker_sha256: Digest


class Order(Closed):
    ordinal: Ordinal
    period: Period | None
    tick_utc_s: Clock
    instrument: Instrument
    side: Literal["buy", "sell"]
    status: Status
    reason: Literal["insufficient_liquidity", "incomplete_panel", "earlier_order_blocked", "replay_unavailable"] | None
    evidence_sha256: Digest | None
    quantity: PositiveAmount | None
    price_minor: PositiveAmount | None
    fee_minor: Amount | None
    cash_after_minor: Amount | None


class Case(Summary):
    id: Literal["reference", "zero_capacity", "missing_ask"]
    query_sha256: Digest
    quotes_sha256: Digest
    replay_status: Literal["computed", "blocked", "unassessed"]
    ledger_proof: LedgerProof | None
    orders: Annotated[list[Order], Field(min_length=6, max_length=6)]


class OrderAuditReceipt(Closed):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    scope: Literal["synthetic_order_constraint_audit"]
    policy_version: Literal["fixed-order-denominator-v1"]
    provenance: Literal["RECONSTRUCTED_FROM_CHAT"]
    protocol_sha256: Digest
    source_sha256: SourcePins
    status: Literal["audited", "partial"]
    cases: Annotated[list[Case], Field(min_length=3, max_length=3)]
    summary: Summary
    synthetic_only: Literal[True]
    real_market_validated: Literal[False]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


def canonical_sha(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def validate_summary(summary: Summary, counts: dict[str, int], denominator: int) -> None:
    fraction = {"numerator": counts["filled"], "denominator": denominator}
    confirmed = None if counts["unassessed"] == denominator else fraction
    known = None if counts["unknown"] or counts["unreached"] or counts["unassessed"] else fraction
    observed_confirmed = summary.confirmed_fill_fraction
    observed_known = summary.fully_known_fill_rate
    if (summary.status_counts.model_dump() != counts
            or (observed_confirmed.model_dump() if observed_confirmed is not None else None) != confirmed
            or (observed_known.model_dump() if observed_known is not None else None) != known):
        raise ValueError("Order denominators and status counts do not match the frozen sequence.")


def source_documents(read_source: Callable[[str, int], bytes]) -> tuple[dict, dict, dict]:
    protocol_raw = read_source(PROTOCOL_PATH, 65_536)
    if hashlib.sha256(protocol_raw).hexdigest() != PROTOCOL_SHA256:
        raise ValueError("Order audit protocol digest mismatch.")
    protocol = json.loads(protocol_raw)
    originals = {
        slot: read_source(f"{PORTFOLIO_PATH}/{slot}.synthetic.json", 65_536) for slot in SOURCE_SLOTS
    }
    if {slot: hashlib.sha256(raw).hexdigest() for slot, raw in originals.items()} != protocol["source_sha256"]:
        raise ValueError("Order audit source bytes mismatch.")
    return protocol, json.loads(originals["query"]), json.loads(originals["quotes"])


def validate_orders(case: Case, protocol: dict, query: dict, quotes: dict) -> dict[str, int]:
    statuses = tuple(row.status for row in case.orders)
    unassessed = case.replay_status == "unassessed"
    baseline = case.id == "reference"
    if ((unassessed and statuses != ("unassessed",) * 6)
            or (not unassessed and (statuses != KNOWN_STATUSES[case.id]
                                   or case.replay_status != ("computed" if baseline else "blocked")))
            or (case.ledger_proof is None) != unassessed):
        raise ValueError("Order audit case does not preserve the frozen intent outcomes.")
    count = Counter(statuses)
    counts = {name: count[name] for name in REASONS}
    validate_summary(case, counts, 6)
    cash = query["initial_cash_minor"]
    fills = []
    evidence = (None,) * 6 if unassessed else KNOWN_EVIDENCE[case.id]
    for row, intent, digest in zip(case.orders, protocol["orders"], evidence, strict=True):
        if (row.model_dump(include=ORDER_FIELDS) != intent or row.reason != REASONS[row.status]
                or row.evidence_sha256 != digest):
            raise ValueError("Order audit changed the frozen order sequence, reason or evidence digest.")
        money = (row.quantity, row.price_minor, row.fee_minor, row.cash_after_minor)
        if row.status != "filled":
            if any(value is not None for value in money):
                raise ValueError("Unavailable orders cannot report filled amounts.")
            continue
        price_field = "ask_minor" if row.side == "buy" else "bid_minor"
        key = {"instrument": row.instrument, "field": price_field, "period_end_utc_s": row.tick_utc_s}
        original, = [quote for quote in quotes["records"] if quote["key"] == key]
        price = original["value"]
        quantity = query["lot_size"] * query["lots"]
        notional = quantity * price
        fee = max(query["minimum_fee_minor"], (notional * query[f"{row.side}_fee_bps"] + 5000) // 10_000)
        cash += notional * (1 if row.side == "sell" else -1) - fee
        if money != (quantity, price, fee, cash):
            raise ValueError("Order audit filled amounts do not match the frozen execution inputs.")
        fills.append({"instrument": row.instrument, "side": row.side, "quantity": quantity, "price": price, "fee": fee})
    proof = case.ledger_proof
    if proof is not None and (proof.fill_count != len(fills) or proof.worker_sha256 != WORKER_SHA256
            or proof.input_sha256 != canonical_sha({"initial_cash": query["initial_cash_minor"], "fills": fills})):
        raise ValueError("Order audit ledger proof does not match its reconciled fills.")
    return counts


def project_receipt(value: Any, read_source: Callable[[str, int], bytes]) -> dict[str, Any]:
    receipt = OrderAuditReceipt.model_validate(value)
    flags = {"synthetic_only": True, "real_market_validated": False,
             "research_validated": False, "deployment_permitted": False}
    protocol, query, quotes = source_documents(read_source)
    if (any(value[name] is not expected for name, expected in flags.items())
            or receipt.protocol_sha256 != PROTOCOL_SHA256 or receipt.source_sha256.model_dump() != protocol["source_sha256"]
            or tuple(case.id for case in receipt.cases) != CASE_IDS):
        raise ValueError("Order audit scope or frozen source binding mismatch.")
    totals = Counter()
    for case, scenario in zip(receipt.cases, protocol["cases"], strict=True):
        if case.model_dump(include={"id", "query_sha256", "quotes_sha256"}) != {
            name: scenario[name] for name in ("id", "query_sha256", "quotes_sha256")
        }:
            raise ValueError("Order audit case scenario binding mismatch.")
        totals.update(validate_orders(case, protocol, query, quotes))
    validate_summary(receipt.summary, {name: totals[name] for name in REASONS}, 18)
    if (receipt.status == "partial") != (totals["unassessed"] > 0):
        raise ValueError("Order audit completeness does not match the case assessments.")
    return receipt.model_dump()
