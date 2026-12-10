"""Closed projection for source-clock evidence from the two bundled PIT fixtures."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Fixture = Literal["pit_ic_v1", "pit_ic_late_v1"]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Clock = Annotated[int, Field(ge=0, le=(1 << 64) - 1)]
MEMBERS = ("SYNTHETIC_A", "SYNTHETIC_B", "SYNTHETIC_C_DELISTED_AFTER_300")
# Original bytes of examples/research/source-admission/pit-score-clock-claims.synthetic.json.
CLAIMS_SHA256 = "f0a678d06e23a8841cb51dcda60b4889d4320d7c4e34c03dc69bfe5a729e067e"


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PanelClockInput(Closed):
    mode: Literal["synthetic_panel_clock_check"]
    fixture: Fixture


class ClockSource(Closed):
    source: str
    sha256: Digest
    embedded_source_sha256: Digest


class ClockInputs(Closed):
    fixture_inputs_sha256: Digest
    query: ClockSource
    roster: ClockSource
    scores: ClockSource


class ClockCounts(Closed):
    required_members: Clock | None
    claim_rows: Clock
    ready_rows: Clock
    blocked_rows: Clock


Revision = Annotated[int, Field(ge=1, le=(1 << 32) - 1)]


class ClockRow(Closed):
    instrument: Literal["SYNTHETIC_A", "SYNTHETIC_B", "SYNTHETIC_C_DELISTED_AFTER_300"]
    field: Literal["synthetic_score"]
    period_end_utc_s: Clock
    claimed_revision: Revision | None
    selected_revision: Revision | None
    claimed_available_utc_s: Clock | None
    source_published_utc_s: Clock | None
    source_received_utc_s: Clock | None
    source_available_utc_s: Clock | None
    pit_selection: Literal["selected", "no_visible_revision", "conflicting_revision", "unknown_clock", "withdrawn"]
    status: Literal["ready", "blocked"]
    reason: Literal["source_received_after_decision"] | None
    clock_relation: Literal["exact", "conservative", "early", "unknown"]


class PanelClockReceipt(Closed):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    scope: Literal["synthetic_pit_score_clock_claims"]
    policy_version: Literal["pit-score-clock-claims-v1"]
    fixture: Fixture
    status: Literal["ready", "blocked"]
    decision_utc_s: Clock
    inputs: ClockInputs
    claims_sha256: Digest
    roster_status: Literal["eligible"]
    counts: ClockCounts
    rows: Annotated[list[ClockRow], Field(min_length=3, max_length=3)]
    synthetic_only: Literal[True]
    real_data_admitted: Literal[False]
    research_validated: Literal[False]
    deployment_permitted: Literal[False]


ORIGINALS = {
    "query": "308c2a1f4658aa4fad6a2926617a73fb26e38a2a20bd9879094ce10db030ec9b",
    "roster": "647081e697bdc0ef072208a38feab83a9294dd4f96e27e8b237344474be4597b",
    "scores": "1afb3fdf292245198c883b8ec0a4be16b3567771d4eb83b0afff47cb194449b2",
}
LATE_PINS = {
    "query": "237bf891f559ef9a61dc0429dea1bc6d51483d44b04b48186e02505d72066d65",
    "scores": "8f9f7f5778e4d241db6fd5eda850fc8eb9f34cef31aa9e06759e8f03c44f49d6",
}
FIXTURE_PINS = {
    "pit_ic_v1": "e3d8cd1d2e7f2a73ff7f31d0a752dbd27bb5b32b70be0cb5ee53a21b645729fc",
    "pit_ic_late_v1": "e19d3359b047769c2a0eaa79be4808fe673832879e9fbff3fe0b246940dafe0b",
}


def project_receipt(value: Any, fixture: Fixture) -> dict[str, Any]:
    parsed = PanelClockReceipt.model_validate(value)
    late = fixture == "pit_ic_late_v1"
    flags = {"synthetic_only": True, "real_data_admitted": False,
             "research_validated": False, "deployment_permitted": False}
    expected_inputs = {"fixture_inputs_sha256": FIXTURE_PINS[fixture]}
    for slot, original in ORIGINALS.items():
        expected_inputs[slot] = {
            "source": f"examples/research/pit-ic/{slot}.synthetic.json",
            "sha256": LATE_PINS.get(slot, original) if late else original,
            "embedded_source_sha256": original,
        }
    if (parsed.fixture != fixture or parsed.decision_utc_s != 300
            or parsed.status != ("blocked" if late else "ready")
            or parsed.claims_sha256 != CLAIMS_SHA256
            or parsed.inputs.model_dump() != expected_inputs
            or any(value[key] is not expected for key, expected in flags.items())
            or parsed.counts.model_dump() != {
                "required_members": 3, "claim_rows": 3, "ready_rows": 2 if late else 3, "blocked_rows": int(late),
            }):
        raise ValueError("Panel clocks do not match the fixed fixture.")
    for member, row in zip(MEMBERS, parsed.rows, strict=True):
        blocked = late and member == "SYNTHETIC_A"
        received = 301 if blocked else 210
        expected = {
            "instrument": member, "field": "synthetic_score", "period_end_utc_s": 100,
            "claimed_revision": 1, "selected_revision": None if blocked else 1,
            "claimed_available_utc_s": 210, "source_published_utc_s": 200,
            "source_received_utc_s": received, "source_available_utc_s": received,
            "pit_selection": "no_visible_revision" if blocked else "selected",
            "status": "blocked" if blocked else "ready", "reason": "source_received_after_decision" if blocked else None,
            "clock_relation": "early" if blocked else "exact",
        }
        if row.model_dump() != expected:
            raise ValueError("Panel clock row does not match the fixed source evidence.")
    return parsed.model_dump()
