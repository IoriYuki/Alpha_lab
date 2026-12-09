"""Bounded synthetic adapter appended after the unmodified upstream calc_ic function."""

import json
import math
import sys
import warnings

import numpy as np
import scipy

ENGINE_COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
MAX_INPUT_BYTES = 65_536
MAX_OBSERVATIONS = 512
MAX_UTC_SECONDS = 253_402_300_799  # Last whole UTC second of year 9999.
ROW_FIELDS = {
    "decision_utc_s",
    "instrument",
    "score",
    "score_available_utc_s",
    "forward_return",
    "label_end_utc_s",
}


class AdapterError(ValueError):
    """Only fixed, non-sensitive validation codes are emitted by the CLI."""


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AdapterError("duplicate_key")
        result[key] = value
    return result


def _constant(_value):
    raise AdapterError("nonfinite_number")


def _fields(value, expected):
    if not isinstance(value, dict) or set(value) != expected:
        raise AdapterError("invalid_fields")


def _timestamp(value):
    if type(value) is not int or not 0 <= value <= MAX_UTC_SECONDS:
        raise AdapterError("invalid_timestamp")
    return value


def _number(value):
    if type(value) not in (int, float):
        raise AdapterError("invalid_number")
    try:
        result = float(value)
    except (OverflowError, ValueError):
        raise AdapterError("nonfinite_number") from None
    if not math.isfinite(result):
        raise AdapterError("nonfinite_number")
    return result


def parse_request(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_INPUT_BYTES:
        raise AdapterError("input_too_large")
    try:
        request = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant
        )
    except AdapterError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise AdapterError("invalid_json") from None
    _fields(request, {"schema_version", "mode", "observations"})
    if type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise AdapterError("invalid_schema")
    if request["mode"] != "synthetic_qlib_ic":
        raise AdapterError("invalid_mode")
    observations = request["observations"]
    if not isinstance(observations, list) or not 1 <= len(observations) <= MAX_OBSERVATIONS:
        raise AdapterError("invalid_observation_count")

    rows = []
    seen = set()
    period_ends = {}
    for row in observations:
        _fields(row, ROW_FIELDS)
        decision = _timestamp(row["decision_utc_s"])
        available = _timestamp(row["score_available_utc_s"])
        end = _timestamp(row["label_end_utc_s"])
        if available > decision or end <= decision:
            raise AdapterError("invalid_asof_order")
        instrument = row["instrument"]
        if (
            not isinstance(instrument, str)
            or not 1 <= len(instrument) <= 128
            or not instrument.isprintable()
            or any(character.isspace() for character in instrument)
        ):
            raise AdapterError("invalid_instrument")
        key = (decision, instrument)
        if key in seen:
            raise AdapterError("duplicate_observation")
        seen.add(key)
        if decision in period_ends and period_ends[decision] != end:
            raise AdapterError("inconsistent_label_end")
        period_ends[decision] = end
        rows.append(
            {
                "decision_utc_s": decision,
                "instrument": instrument,
                "score": _number(row["score"]),
                "forward_return": _number(row["forward_return"]),
                "label_end_utc_s": end,
            }
        )
    return sorted(rows, key=lambda row: (row["decision_utc_s"], row["instrument"]))


def _metric(value):
    result = float(value)
    if not math.isfinite(result):
        return None, "nonfinite_correlation"
    return result, None


def _pearson_range_valid(observations):
    # Upstream float64 covariance can overflow into a misleading finite correlation
    # (including zero), or lose precision through underflow. Do not rescale or alter
    # Qlib arithmetic; withhold Pearson when either sample variance is outside the
    # normal finite float64 range. Rank correlation can still be reported.
    with np.errstate(all="ignore"):
        for field in ("score", "forward_return"):
            variance = np.var(
                np.asarray([row[field] for row in observations], dtype="float64"), ddof=1
            )
            if not np.isfinite(variance) or variance < np.finfo(np.float64).tiny:
                return False
    return True


def evaluate(raw):
    rows = parse_request(raw)
    grouped = {}
    for row in rows:
        grouped.setdefault(row["decision_utc_s"], []).append(row)

    periods = []
    calculable_rows = []
    for decision, observations in grouped.items():
        reason = None
        pearson_reason = None
        if len(observations) < 2:
            reason = "insufficient_samples"
        elif len({row["score"] for row in observations}) == 1:
            reason = "constant_score"
        elif len({row["forward_return"] for row in observations}) == 1:
            reason = "constant_return"
        else:
            calculable_rows.extend(observations)
            if not _pearson_range_valid(observations):
                pearson_reason = "numerical_range"
        periods.append(
            {
                "decision_utc_s": decision,
                "label_end_utc_s": observations[0]["label_end_utc_s"],
                "sample_size": len(observations),
                "pearson_ic": None,
                "rank_ic": None,
                "pearson_reason": reason or pearson_reason,
                "rank_reason": reason,
            }
        )

    if calculable_rows:
        index = pd.MultiIndex.from_tuples(
            [(row["decision_utc_s"], row["instrument"]) for row in calculable_rows],
            names=["decision_utc_s", "instrument"],
        )
        predictions = pd.Series(
            [row["score"] for row in calculable_rows], index=index, dtype="float64"
        )
        labels = pd.Series(
            [row["forward_return"] for row in calculable_rows], index=index, dtype="float64"
        )
        # Preserve upstream arithmetic; independently withhold unsafe Pearson values
        # and report undefined results rather than emitting JSON NaN/Infinity.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            pearson, rank = calc_ic(predictions, labels, date_col="decision_utc_s", dropna=False)
        for period in periods:
            if period["rank_reason"] is None:
                decision = period["decision_utc_s"]
                if period["pearson_reason"] is None:
                    period["pearson_ic"], period["pearson_reason"] = _metric(pearson.loc[decision])
                period["rank_ic"], period["rank_reason"] = _metric(rank.loc[decision])

    return {
        "schema_version": 1,
        "engine": "qlib.calc_ic",
        "engine_commit": ENGINE_COMMIT,
        "runtime": {
            "python": sys.version.split()[0],
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "scipy": scipy.__version__,
        },
        "synthetic_only": True,
        "research_validated": False,
        "deployment_permitted": False,
        "observation_count": len(rows),
        "periods": periods,
    }


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        result = evaluate(raw)
        encoded = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except AdapterError as error:
        print(json.dumps({"error": "invalid_input", "reason": str(error)}), file=sys.stderr)
        return 2
    except Exception:
        print(json.dumps({"error": "calculation_failed"}), file=sys.stderr)
        return 2
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
