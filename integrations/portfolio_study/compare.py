"""Paired, cost-adjusted holdout comparison using the fixed Rust/Qlib replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "examples/research/portfolio-study"
PLAN_SHA256 = "7819a1bed02c3e23ab60356bad5e757e7c0a153c1a029a0f7c47d7b7984e5eb8"
MODE = "synthetic_portfolio_marginal_study"
BASELINE_FIELD = "baseline"
OVERLAY_FIELD = "candidate_overlay"
CANDIDATE_FIELD = "baseline_plus_fixed_overlay"
ROSTER_SOURCE = "SYNTHETIC_PORTFOLIO_STUDY_ROSTER"
SCORE_SOURCE = "SYNTHETIC_PORTFOLIO_STUDY_SCORES"
QUOTE_SOURCE = "SYNTHETIC_PORTFOLIO_STUDY_QUOTES"
UNIVERSE = "SYNTHETIC_PORTFOLIO_STUDY_UNIVERSE"
MAX_TIME = 253_402_300_799
EXACT = (1 << 53) - 1
MAX_INPUT_BYTES = 128 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
REPLAY_TIMEOUT_SECONDS = 30
WORKER_COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
ARMS = (("baseline", BASELINE_FIELD), ("candidate", CANDIDATE_FIELD))
ACCOUNT_FIELDS = {
    "initial_cash_minor", "lot_size", "lots", "buy_fee_bps", "sell_fee_bps", "minimum_fee_minor",
}
BUDGET = {"max_replay_invocations": 2, "max_retries": 0, "max_model_calls": 0, "max_paid_api_cost_usd": 0}
PERIOD_FIELDS = {"score_period_end_utc_s", "decision_utc_s", "execution_utc_s"}
CLOCK_FIELDS = {"published_at_utc_s", "received_at_utc_s"}
QUOTE_FIELDS = {"ask_minor", "bid_minor", "mark_minor", "ask_lots", "bid_lots"}


class StudyBlocked(Exception):
    """A bounded input or replay failure that prevents the paired comparison."""


def require(condition, reason: str) -> None:
    if not condition:
        raise StudyBlocked(reason)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unique_fields(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), "duplicate_json_field")
    return value


def reject_constant(_):
    raise StudyBlocked("nonfinite_json_constant")


def decode(raw: bytes, reason: str) -> dict:
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields, parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise StudyBlocked(reason) from None
    require(isinstance(data, dict), reason)
    return data


def read_bounded(path: Path) -> bytes:
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_INPUT_BYTES + 1)
    except OSError:
        raise StudyBlocked("fixture_unavailable") from None
    require(len(raw) <= MAX_INPUT_BYTES, "fixture_too_large")
    return raw


def fields(value, names: set[str], reason: str) -> None:
    require(isinstance(value, dict) and value.keys() == names, reason)


def integer(value, low: int = 0, high: int = EXACT) -> bool:
    return type(value) is int and low <= value <= high


def check_plan(plan: dict) -> None:
    fields(plan, {
        "schema_version", "mode", "plan_id", "observations_sha256", "development", "rules_frozen_utc_s",
        "holdout", "members", "selection", "account", "budget", "declared_scope", "primary_endpoint",
    }, "invalid_plan")
    require(
        type(plan["schema_version"]) is int and plan["schema_version"] == 1
        and plan["mode"] == MODE and plan["plan_id"] == "fixed-synthetic-portfolio-overlay-v1"
        and plan["declared_scope"] == "predeclared_synthetic_holdout_no_fit_or_parameter_search"
        and plan["primary_endpoint"] == "candidate_net_pnl_minus_baseline_net_pnl",
        "invalid_plan",
    )
    fields(plan["budget"], set(BUDGET), "invalid_budget")
    require(all(type(plan["budget"][key]) is int and plan["budget"][key] == value for key, value in BUDGET.items()), "invalid_budget")
    fields(plan["account"], ACCOUNT_FIELDS, "invalid_account")
    account = plan["account"]
    require(
        all(integer(account[key], 1) for key in ("initial_cash_minor", "lot_size", "lots"))
        and all(integer(account[key], 0, 10_000) for key in ("buy_fee_bps", "sell_fee_bps"))
        and integer(account["minimum_fee_minor"]),
        "invalid_account",
    )
    members = plan["members"]
    require(
        isinstance(members, list) and 2 <= len(members) <= 8
        and all(isinstance(member, str) and re.fullmatch(r"STUDY_SYNTHETIC_[A-Z0-9_]{1,32}", member) for member in members)
        and members == sorted(set(members)),
        "invalid_universe",
    )
    selection = plan["selection"]
    fields(selection, {
        "top_k", "baseline_score", "candidate_score", "candidate_overlay_weight", "engine_ranking",
    }, "invalid_selection")
    require(
        integer(selection["top_k"], 1, min(4, len(members)))
        and selection["baseline_score"] == BASELINE_FIELD
        and selection["candidate_score"] == CANDIDATE_FIELD
        and type(selection["candidate_overlay_weight"]) is int and selection["candidate_overlay_weight"] == 1
        and selection["engine_ranking"] == "score_descending_then_instrument_ascending",
        "invalid_selection",
    )
    development, holdout = plan["development"], plan["holdout"]
    fields(development, {"from_utc_s", "until_utc_s", "score_period_ends_utc_s"}, "invalid_split")
    fields(holdout, {"from_utc_s", "until_utc_s", "periods", "liquidation_utc_s"}, "invalid_split")
    boundaries = (
        development["from_utc_s"], development["until_utc_s"], plan["rules_frozen_utc_s"],
        holdout["from_utc_s"], holdout["until_utc_s"],
    )
    require(all(integer(tick, 0, MAX_TIME) for tick in boundaries), "invalid_split")
    start, end, frozen, holdout_start, holdout_end = boundaries
    require(start < end <= frozen < holdout_start < holdout_end, "split_or_freeze_overlap")
    dev_ticks = development["score_period_ends_utc_s"]
    require(
        isinstance(dev_ticks, list) and 1 <= len(dev_ticks) <= 8
        and all(integer(tick, start, end - 1) for tick in dev_ticks)
        and dev_ticks == sorted(set(dev_ticks)),
        "invalid_development_window",
    )
    periods = holdout["periods"]
    require(isinstance(periods, list) and 1 <= len(periods) <= 8, "invalid_holdout_schedule")
    previous = holdout_start - 1
    for period in periods:
        fields(period, PERIOD_FIELDS, "invalid_holdout_schedule")
        score, decision, execution = (
            period["score_period_end_utc_s"], period["decision_utc_s"], period["execution_utc_s"],
        )
        require(
            all(integer(tick, holdout_start, holdout_end - 1) for tick in (score, decision, execution))
            and previous < score <= decision < execution,
            "invalid_holdout_schedule",
        )
        previous = execution
    require(integer(holdout["liquidation_utc_s"], previous + 1, holdout_end - 1), "invalid_liquidation_time")


def exact_grid(rows, periods: list[int], members: list[str], keys: set[str], reason: str) -> dict:
    expected = {(period, member) for period in periods for member in members}
    require(isinstance(rows, list) and len(rows) == len(expected), reason)
    actual = {}
    for row in rows:
        fields(row, keys | {"period_end_utc_s", "instrument"}, reason)
        tick, member = row["period_end_utc_s"], row["instrument"]
        require(integer(tick, 0, MAX_TIME) and isinstance(member, str) and (tick, member) in expected, reason)
        require((tick, member) not in actual, reason)
        actual[(tick, member)] = row
    return actual


def selected_clocks(row: dict, start: int, cutoff: int, reason: str) -> None:
    require(all(integer(row[name], start, cutoff) for name in CLOCK_FIELDS), reason)


def observation(tick: int, instrument: str, name: str, value: int, clocks: dict) -> dict:
    return {
        "key": {"instrument": instrument, "field": name, "period_end_utc_s": tick},
        "revision": 1, "state": "value", "value": value, **{clock: clocks[clock] for clock in CLOCK_FIELDS},
    }


def score_records(grid: dict, cutoffs: dict[int, int], *, emit: bool) -> list[dict]:
    records = []
    for (tick, instrument), row in grid.items():
        baseline, overlay = row["baseline"], row["overlay"]
        for component in (baseline, overlay):
            fields(component, CLOCK_FIELDS | {"value"}, "invalid_score_observation")
            require(integer(component["value"], -1_000_000, 1_000_000), "invalid_score_observation")
            selected_clocks(component, tick, cutoffs[tick], "score_observation_unavailable")
        if emit:
            candidate = baseline["value"] + overlay["value"]
            combined_clocks = {clock: max(baseline[clock], overlay[clock]) for clock in CLOCK_FIELDS}
            records.extend([
                observation(tick, instrument, BASELINE_FIELD, baseline["value"], baseline),
                observation(tick, instrument, OVERLAY_FIELD, overlay["value"], overlay),
                observation(tick, instrument, CANDIDATE_FIELD, candidate, combined_clocks),
            ])
    return records


def snapshot(source_id: str, records: list[dict]) -> bytes:
    return encode({"schema_version": 1, "mode": "synthetic_asof", "source_id": source_id, "records": records})


def prepare(directory: Path, expected_plan_sha256: str) -> tuple[dict, dict, list[bytes], bytes, bytes]:
    plan_raw = read_bounded(directory / "plan.synthetic.json")
    require(sha256(plan_raw) == expected_plan_sha256, "plan_sha256_mismatch")
    plan = decode(plan_raw, "invalid_plan_json")
    check_plan(plan)
    observation_raw = read_bounded(directory / "observations.synthetic.json")
    require(sha256(observation_raw) == plan["observations_sha256"], "observations_sha256_mismatch")
    data = decode(observation_raw, "invalid_observations_json")
    fields(data, {
        "schema_version", "mode", "development_scores", "holdout_scores", "holdout_quotes", "holdout_rosters",
    }, "invalid_observations")
    require(
        type(data["schema_version"]) is int and data["schema_version"] == 1
        and data["mode"] == "synthetic_portfolio_study_observations",
        "invalid_observations",
    )
    members, development, holdout = plan["members"], plan["development"], plan["holdout"]
    dev_cutoffs = {tick: development["until_utc_s"] - 1 for tick in development["score_period_ends_utc_s"]}
    dev_grid = exact_grid(data["development_scores"], list(dev_cutoffs), members, {"baseline", "overlay"}, "incomplete_development_grid")
    score_records(dev_grid, dev_cutoffs, emit=False)
    periods = holdout["periods"]
    cutoffs = {period["score_period_end_utc_s"]: period["decision_utc_s"] for period in periods}
    holdout_grid = exact_grid(data["holdout_scores"], list(cutoffs), members, {"baseline", "overlay"}, "incomplete_holdout_score_grid")
    scores = snapshot(SCORE_SOURCE, score_records(holdout_grid, cutoffs, emit=True))
    ticks = [period["execution_utc_s"] for period in periods] + [holdout["liquidation_utc_s"]]
    quote_grid = exact_grid(data["holdout_quotes"], ticks, members, QUOTE_FIELDS | CLOCK_FIELDS, "incomplete_holdout_quote_grid")
    quote_records = []
    for (tick, instrument), row in quote_grid.items():
        selected_clocks(row, tick, tick, "quote_observation_unavailable")
        require(
            all(integer(row[name], 1) for name in ("ask_minor", "bid_minor", "mark_minor"))
            and row["bid_minor"] <= row["mark_minor"] <= row["ask_minor"]
            and all(integer(row[name]) for name in ("ask_lots", "bid_lots")),
            "invalid_quote_observation",
        )
        quote_records.extend(observation(tick, instrument, name, row[name], row) for name in sorted(QUOTE_FIELDS))
    quotes = snapshot(QUOTE_SOURCE, quote_records)

    rosters = []
    roster_data = data["holdout_rosters"]
    require(isinstance(roster_data, list) and len(roster_data) == len(periods), "incomplete_holdout_roster")
    for period, roster in zip(periods, roster_data, strict=True):
        fields(roster, CLOCK_FIELDS | {"effective_from_utc_s", "effective_until_utc_s", "members"}, "invalid_holdout_roster")
        require(
            roster["members"] == members
            and integer(roster["effective_from_utc_s"], holdout["from_utc_s"], period["decision_utc_s"])
            and integer(roster["effective_until_utc_s"], period["decision_utc_s"] + 1, holdout["until_utc_s"]),
            "invalid_holdout_roster",
        )
        selected_clocks(roster, 0, period["decision_utc_s"], "roster_observation_unavailable")
        rosters.append(encode({
            "schema_version": 1, "mode": "synthetic_full_roster", "source_id": ROSTER_SOURCE,
            "universe_id": UNIVERSE, **roster,
        }))
    query = {
        "schema_version": 1, "mode": "synthetic_portfolio_replay", "universe_id": UNIVERSE,
        "roster_source_id": ROSTER_SOURCE, "score_source_id": SCORE_SOURCE, "score_snapshot_sha256": sha256(scores),
        "quote_source_id": QUOTE_SOURCE, "quote_snapshot_sha256": sha256(quotes),
        "periods": [{**period, "roster_sha256": sha256(roster)} for period, roster in zip(periods, rosters, strict=True)],
        "liquidation_utc_s": holdout["liquidation_utc_s"],
        "rule_from_utc_s": plan["rules_frozen_utc_s"], "rule_until_utc_s": holdout["until_utc_s"],
        "top_k": plan["selection"]["top_k"], **plan["account"],
    }
    return plan, query, rosters, scores, quotes


def invoke_replay(binary: Path, directory: Path, sources: list[str], query: bytes) -> bytes:
    command = [str(binary), "--state", str(directory / "unused-state"), "research-portfolio-replay", *sources]
    try:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            result = subprocess.run(
                command, cwd=directory, input=query, stdout=output, stderr=errors, check=False,
                env={"PATH": os.environ.get("PATH", os.defpath)}, timeout=REPLAY_TIMEOUT_SECONDS,
            )
            require(result.returncode == 0, "rust_replay_failed")
            output.seek(0)
            raw = output.read(MAX_OUTPUT_BYTES + 1)
    except subprocess.TimeoutExpired:
        raise StudyBlocked("rust_replay_timed_out") from None
    except OSError:
        raise StudyBlocked("rust_replay_unavailable") from None
    require(len(raw) <= MAX_OUTPUT_BYTES, "rust_replay_receipt_too_large")
    require(not (directory / "unused-state").exists(), "unexpected_replay_state")
    return raw


def amount(value) -> bool:
    return integer(value, -EXACT, EXACT)


def exact_return(value, pnl: int, capital: int) -> bool:
    return (
        type(value) in (int, float) and -EXACT <= value <= EXACT
        and math.isclose(value, pnl / capital, rel_tol=1e-15, abs_tol=1e-12)
    )


def checked_replay(receipt: dict, query: dict, query_hash: str) -> dict | None:
    require(
        receipt.get("schema_version") == 1 and receipt.get("scope") == "synthetic_portfolio_replay"
        and receipt.get("policy_version") == "synthetic-fixed-lots-top-k-v1"
        and receipt.get("query_sha256") == query_hash and receipt.get("bindings") == query
        and receipt.get("synthetic_only") is True and receipt.get("research_validated") is False
        and receipt.get("deployment_permitted") is False,
        "rust_replay_binding_mismatch",
    )
    if receipt.get("status") == "blocked":
        require(receipt.get("result") is None and isinstance(receipt.get("block"), dict), "invalid_blocked_replay_receipt")
        return None
    result = receipt.get("result")
    require(receipt.get("status") == "computed" and isinstance(result, dict), "invalid_replay_status")
    require(
        result.get("ledger_verified") is True and result.get("engine") == "qlib.backtest.position.Position.update_order"
        and result.get("engine_commit") == WORKER_COMMIT and isinstance(result.get("worker_sha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", result["worker_sha256"]),
        "unverified_replay_ledger",
    )
    gross, net, fee, ending = (result.get(key) for key in ("gross_pnl_minor", "net_pnl_minor", "total_fees_minor", "ending_cash_minor"))
    capital = query["initial_cash_minor"]
    drawdown = result.get("max_drawdown")
    require(
        amount(gross) and amount(net) and integer(fee) and integer(ending)
        and net == gross - fee == ending - capital
        and exact_return(result.get("gross_return"), gross, capital)
        and exact_return(result.get("net_return"), net, capital)
        and type(drawdown) in (int, float) and 0 <= drawdown <= 1,
        "invalid_replay_accounting",
    )
    periods, fills, ledger = (result.get(key) for key in ("periods", "executions", "ledger"))
    require(
        isinstance(periods, list) and len(periods) == len(query["periods"])
        and all(isinstance(actual, dict) and all(actual.get(key) == wanted[key] for key in ("decision_utc_s", "execution_utc_s"))
                for actual, wanted in zip(periods, query["periods"], strict=True)),
        "replay_evaluation_window_mismatch",
    )
    require(
        isinstance(fills, list) and 1 <= len(fills) <= 64 and isinstance(ledger, list) and len(ledger) == len(fills)
        and all(isinstance(fill, dict) and integer(fill.get("notional_minor"), 1) and integer(fill.get("fee_minor")) for fill in fills)
        and sum(fill["fee_minor"] for fill in fills) == fee
        and isinstance(ledger[-1], dict) and ledger[-1].get("positions") == {} and ledger[-1].get("cash") == ending,
        "invalid_replay_ledger_projection",
    )
    turnover = sum(fill["notional_minor"] for fill in fills)
    return {
        "net_pnl_minor": net, "gross_pnl_minor": gross, "fees_minor": fee, "ending_cash_minor": ending,
        "net_return": result["net_return"], "gross_return": result["gross_return"], "max_drawdown": drawdown,
        "gross_traded_notional_minor": turnover, "gross_turnover_of_initial_cash": turnover / capital,
        "worker_sha256": result["worker_sha256"],
    }


def compare(
    binary: Path, directory: Path = FIXTURES, expected_plan_sha256: str = PLAN_SHA256,
) -> dict:
    report = {
        "schema_version": 1, "scope": MODE, "status": "blocked", "provenance": "RECONSTRUCTED_FROM_CHAT",
        "synthetic_only": True, "research_validated": False, "deployment_permitted": False,
        "plan_sha256": expected_plan_sha256, "block": None, "comparison": None, "attempts": [],
        "net_improved": None, "after_cost_reversal": None,
        "split_evidence": {
            "clock_source": "declared_synthetic_clocks",
            "historical_preregistration_verified": False,
            "independently_sealed_holdout_verified": False,
        },
        "usage": {"replay_attempts": 0, "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0},
    }
    try:
        plan, query, rosters, scores, quotes = prepare(directory, expected_plan_sha256)
        binary = binary.expanduser().resolve()
        require(binary.is_file() and os.access(binary, os.X_OK), "release_binary_unavailable")
        with binary.open("rb") as executable:
            binary_hash = hashlib.file_digest(executable, "sha256").hexdigest()
    except StudyBlocked as exc:
        report["block"] = {"stage": "preflight", "reason": str(exc)}
        return report
    except (OSError, RuntimeError):
        report["block"] = {"stage": "preflight", "reason": "preflight_failed"}
        return report
    report["study"] = {
        "plan_id": plan["plan_id"], "declared_scope": plan["declared_scope"], "primary_endpoint": plan["primary_endpoint"],
        "development": {**plan["development"], "used_for_fitting": False, "excluded_from_replay": True},
        "rules_frozen_utc_s": plan["rules_frozen_utc_s"], "holdout": plan["holdout"], "members": plan["members"],
        "selection": plan["selection"], "account": plan["account"], "budget": plan["budget"],
        "same_replay_inputs_except_score_field": True,
        "input_digests": {
            "observations_sha256": plan["observations_sha256"], "holdout_scores_sha256": sha256(scores),
            "holdout_quotes_sha256": sha256(quotes), "holdout_rosters_sha256": [sha256(roster) for roster in rosters],
        },
        "rust_binary_sha256": binary_hash,
        "comparison_code_sha256": sha256(Path(__file__).read_bytes()),
    }
    successes = {}
    with tempfile.TemporaryDirectory(prefix="alphalab-portfolio-study-") as scratch:
        work = Path(scratch)
        sources = []
        for flag, name, content in [
            *[("roster", f"roster-{index}.json", roster) for index, roster in enumerate(rosters, start=1)],
            ("scores", "scores.json", scores), ("quotes", "quotes.json", quotes),
        ]:
            staged = work / name
            with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
                file.write(content)
            sources.extend((f"--{flag}", str(staged)))
        for name, field in ARMS:
            if report["usage"]["replay_attempts"] >= plan["budget"]["max_replay_invocations"]:
                report["block"] = {"stage": "budget", "reason": "replay_budget_exhausted"}
                return report
            arm_query = {**query, "score_field": field}
            query_raw = encode(arm_query)
            attempt = {"arm": name, "score_field": field, "query_sha256": sha256(query_raw)}
            report["attempts"].append(attempt)
            report["usage"]["replay_attempts"] += 1
            try:
                replay_raw = invoke_replay(binary, work, sources, query_raw)
                attempt["receipt_sha256"] = sha256(replay_raw)
                replay = decode(replay_raw, "invalid_rust_replay_receipt")
                metrics = checked_replay(replay, arm_query, attempt["query_sha256"])
                if metrics is None:
                    attempt.update(status="blocked", block=replay["block"])
                    continue
                successes[name] = {"metrics": metrics, "replay": replay}
                attempt["status"] = "computed"
            except StudyBlocked as exc:
                attempt.update(status="failed", reason=str(exc))

    if len(successes) != len(ARMS):
        report["block"] = {"stage": "replay", "reason": "paired_replay_incomplete"}
        return report
    baseline, candidate = (successes[name]["metrics"] for name, _ in ARMS)
    if baseline["worker_sha256"] != candidate["worker_sha256"]:
        report["block"] = {"stage": "replay", "reason": "worker_identity_mismatch"}
        return report
    pnl_delta = candidate["net_pnl_minor"] - baseline["net_pnl_minor"]
    gross_delta = candidate["gross_pnl_minor"] - baseline["gross_pnl_minor"]
    report["comparison"] = {
        "arms": successes,
        "contribution": {
            "orientation": "candidate_minus_baseline",
            "scope": "paired_holdout_account_path_with_fixed_overlay_and_common_execution_costs",
            "net_pnl_minor": pnl_delta,
            "net_return": pnl_delta / query["initial_cash_minor"],
            "gross_pnl_minor": gross_delta,
            "fees_minor": candidate["fees_minor"] - baseline["fees_minor"],
            "max_drawdown": candidate["max_drawdown"] - baseline["max_drawdown"],
            "gross_turnover_of_initial_cash": candidate["gross_turnover_of_initial_cash"] - baseline["gross_turnover_of_initial_cash"],
        },
        "drawdown_observations": "initial_cash_then_period_execution_marks_then_final_liquidation_cash",
        "engine_evidence": "same_ledger_verified_worker_source_sha256",
        "runtime_dependency_hashes_verified": False,
        "uncertainty": None,
    }
    report["net_improved"] = pnl_delta > 0
    report["after_cost_reversal"] = gross_delta > 0 and pnl_delta < 0
    report["status"] = "computed"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/alpha-lab", help="Trusted local Rust release executable.")
    args = parser.parse_args()
    report = compare(args.binary)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["status"] == "computed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
