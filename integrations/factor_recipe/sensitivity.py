"""Describe a fixed weighted-difference parameter grid on one synthetic PIT cross-section."""

from __future__ import annotations

import argparse
from fractions import Fraction
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import stat
import sys

# Use the fixed local sibling even under Python -I.
spec = spec_from_file_location("alphalab_factor_recipe", Path(__file__).with_name("cli.py"))
recipe = module_from_spec(spec)
spec.loader.exec_module(recipe)

GRID = ((1, 1), (2, 2), (1, 2))
METHOD = "fixed-weighted-difference-grid-v1"
METRICS = ("pearson_ic", "rank_ic")


def freeze(raw_path):
    pit = recipe.FIXTURES / "pit-ic"
    if raw_path is not None:
        recipe.require(stat.S_ISREG(raw_path.lstat().st_mode), "unsafe_input_file")
    originals = {
        "raw-signals.json": recipe.read(raw_path or recipe.FIXTURES / "factor-recipe/raw-signals.synthetic.json"),
        "roster.json": recipe.read(pit / "roster.synthetic.json"),
        "prices.json": recipe.read(pit / "prices.synthetic.json"),
        "base-query.json": recipe.read(pit / "query.synthetic.json"),
    }
    trust = recipe.source_trust(originals, variant=raw_path is not None)
    query = recipe.decode(originals["base-query.json"])
    roster = recipe.decode(originals["roster.json"])
    cross_section = {
        **{key: query[key] for key in (
            "universe_id", "score_period_end_utc_s", "decision_utc_s", "label_end_utc_s", "evaluation_utc_s",
        )},
        "members": sorted(roster["members"]),
        "originals_sha256": {name: recipe.sha(raw) for name, raw in originals.items()},
        "source_trust": trust,
    }
    entries = []
    for index, (left, right) in enumerate(GRID, 1):
        params = {"left_weight": left, "right_weight": right}
        entries.append({
            "id": f"attempt-{index}", "parameters": params,
            "factor_sha256": recipe.recipe(params)["factor_sha256"],
        })
    plan = {
        "schema_version": 1, "scope": "synthetic_factor_sensitivity_plan", "policy_version": METHOD,
        "cross_section": cross_section, "grid": entries,
        "engine": {"binary_sha256": recipe.binary_identity(), "worker_sha256": recipe.WORKER_SHA256,
                   "engine_commit": recipe.ENGINE_COMMIT},
        "generator_sha256": recipe.sha(recipe.HERE.read_bytes()),
        "analysis_sha256": recipe.sha(Path(__file__).read_bytes()),
        "max_recipe_attempts": len(GRID), "max_retries": 0, **recipe.FLAGS,
    }
    return originals["raw-signals.json"], plan


def unavailable_metrics(reason):
    return {name: {"value": None, "reason": reason} for name in METRICS}


def attempt(output, raw_path, entry, plan):
    directory = output / entry["id"]
    summary = {
        **entry, "status": "failed", "reason": None, "manifest": None, "verification": None,
        "runtime": None, "metrics": unavailable_metrics("attempt_unavailable"),
    }
    try:
        result = recipe.run(directory, raw_path=raw_path, parameters=entry["parameters"],
                            question="Describe a predeclared parameter setting on the fixed synthetic cross-section.")
        manifest = result["manifest"]
        summary["manifest"] = {"path": f"{entry['id']}/manifest.json", "sha256": result["manifest_sha256"]}
        summary["status"] = manifest["status"]
        summary["reason"] = manifest["error"]
        if manifest["status"] != "computed":
            return summary, None

        checked = recipe.verify(directory)
        receipt = recipe.decode(recipe.read(directory / "receipt.json"))
        section, engine = plan["cross_section"], plan["engine"]
        recipe.require(
            checked["status"] == "matched"
            and checked["manifest_sha256"] == result["manifest_sha256"]
            and checked["factor_sha256"] == entry["factor_sha256"]
            and manifest["generator_sha256"] == plan["generator_sha256"]
            and manifest["execution"]["binary_sha256"] == engine["binary_sha256"]
            and all(manifest["artifacts"].get(name) == digest for name, digest in section["originals_sha256"].items()),
            "frozen_context_mismatch",
        )
        calculation = receipt["calculation"]
        observations = receipt["worker_input"]["observations"]
        recipe.require(
            calculation["worker_sha256"] == engine["worker_sha256"]
            and calculation["engine_commit"] == engine["engine_commit"]
            and [row["instrument"] for row in observations] == section["members"]
            and all(row["decision_utc_s"] == section["decision_utc_s"]
                    and row["label_end_utc_s"] == section["label_end_utc_s"] for row in observations),
            "frozen_worker_or_cross_section_mismatch",
        )
        independent = checked["independent_verification"]
        scores = independent["scores"]
        recipe.require(len(scores) == len(section["members"]), "incomplete_exposure_panel")
        period = calculation["periods"][0]
        summary.update(status="verified", verification=checked, runtime=calculation["runtime"])
        for name, reason_key in (("pearson_ic", "pearson_reason"), ("rank_ic", "rank_reason")):
            value = independent["metrics"][name]
            summary["metrics"][name] = {
                "value": value,
                "reason": None if value is not None else (period[reason_key] or "undefined_metric"),
            }
        return summary, scores
    except (OSError, KeyError, TypeError, ValueError) as error:
        reason = str(error) if isinstance(error, recipe.Blocked) else "attempt_io_or_contract_failed"
        summary.update(status="failed", reason=reason, metrics=unavailable_metrics(reason))
        return summary, None


def exposure_pair(left, right, scores):
    label = {"left": left, "right": right}
    if left not in scores or right not in scores:
        return {**label, "pearson": None, "rank": None, "reason": "attempt_unavailable"}
    xs, ys = (list(map(Fraction, scores[key])) for key in (left, right))
    if len(xs) != len(ys) or len(xs) < 3:
        return {**label, "pearson": None, "rank": None, "reason": "incomplete_exposure_panel"}
    pearson = recipe.correlation(xs, ys)
    rank = recipe.correlation(recipe.ranks(xs), recipe.ranks(ys))
    return {**label, "pearson": pearson, "rank": rank,
            "reason": "constant_exposure" if pearson is None or rank is None else None}


def metric_range(attempts, name):
    missing = [item["id"] for item in attempts if item["metrics"][name]["value"] is None]
    if missing:
        return {"min": None, "max": None, "span": None, "reason": "incomplete_grid_metric", "missing_attempts": missing}
    values = [item["metrics"][name]["value"] for item in attempts]
    low, high = min(values), max(values)
    return {"min": low, "max": high, "span": high - low, "reason": None, "missing_attempts": []}


def study(output: Path, raw_path: Path | None = None) -> dict:
    raw, plan = freeze(raw_path)
    output.mkdir(mode=0o700)
    if raw_path is not None:
        recipe.write(output, "raw-input.synthetic.json", raw)
        raw_path = output / "raw-input.synthetic.json"
    plan_bytes = recipe.canonical(plan)
    recipe.write(output, "plan.json", plan_bytes)

    scores, attempts = {}, []
    runtime = None
    for entry in plan["grid"]:
        summary, values = attempt(output, raw_path, entry, plan)
        if values is not None:
            if runtime is None:
                runtime = summary["runtime"]
            if summary["runtime"] != runtime:
                reason = "shared_worker_runtime_mismatch"
                summary.update(status="failed", reason=reason, metrics=unavailable_metrics(reason))
            else:
                scores[entry["id"]] = values
        attempts.append(summary)
        recipe.write(output, f"{entry['id']}.json", recipe.canonical(summary))

    ids = [entry["id"] for entry in plan["grid"]]
    exposures = [exposure_pair(left, right, scores) for index, left in enumerate(ids) for right in ids[index + 1:]]
    metrics = {name: metric_range(attempts, name) for name in METRICS}
    complete = all(row["reason"] is None for row in exposures) and all(item["reason"] is None for item in metrics.values())
    report = {
        "schema_version": 1, "scope": "synthetic_factor_parameter_sensitivity", "policy_version": METHOD,
        "status": "computed" if complete else "incomplete",
        "plan_sha256": recipe.sha(plan_bytes), "attempts": attempts, "shared_worker_runtime": runtime,
        "exposure_correlations": exposures, "metric_ranges": metrics,
        "usage": {"recipe_attempts": len(attempts), "retries": 0, "model_calls": 0, "paid_api_cost_usd": 0},
        "distinct_cross_sections": 1, "candidate_selection": None, "multiplicity_adjustment": None,
        "limitations": [
            "One fixed synthetic cross-section is reused for every parameter setting.",
            "Exposure correlation is descriptive and does not establish economic interchangeability.",
            "No independent samples, FDR estimates, out-of-sample claims, or parameter selection.",
        ],
        **recipe.FLAGS,
    }
    recipe.write(output, "report.json", recipe.canonical(report))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Fresh directory for the plan, attempts and report.")
    parser.add_argument("--raw", type=Path, help="Optional synthetic variant of the fixed raw score schema.")
    args = parser.parse_args()
    try:
        report = study(args.output, args.raw)
    except (OSError, KeyError, TypeError, ValueError) as error:
        reason = str(error) if isinstance(error, recipe.Blocked) else "study_io_or_contract_failed"
        print(json.dumps({"error": reason, **recipe.FLAGS}), file=sys.stderr)
        return 2
    print(recipe.canonical(report).decode())
    return 0 if report["status"] == "computed" else 2


if __name__ == "__main__":
    sys.exit(main())
