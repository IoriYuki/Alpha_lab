"""Appended to the pinned DiscreteAllocation class by the Rust worker."""
import json
import math
import sys
import warnings


def main():
    payload = json.load(sys.stdin)
    instruments = payload["instruments"]
    weights = payload["weights"]
    prices_minor = payload["lot_prices_minor"]
    investable_minor = payload["investable_minor"]

    if (len(instruments) != 3 or len(set(instruments)) != 3
            or len(weights) != 3 or len(prices_minor) != 3
            or any(not isinstance(name, str) or not name for name in instruments)
            or any(not isinstance(p, int) or isinstance(p, bool) or p <= 0 for p in prices_minor)
            or not isinstance(investable_minor, int) or isinstance(investable_minor, bool)
            or not 0 <= investable_minor <= 1_000_000_000):
        raise ValueError("invalid input shape or integer bounds")
    if any(not isinstance(w, (int, float)) or isinstance(w, bool)
           or not math.isfinite(w) or w <= 0 for w in weights):
        raise ValueError("weights must be finite and positive")
    if not math.isclose(sum(weights), 1.0, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError("weights must sum to one")

    weights_by_name = dict(zip(instruments, weights))
    prices = pd.Series(dict(zip(instruments, prices_minor)), dtype=float)
    if not math.isfinite(float(prices.max())):
        raise ValueError("prices must be finite")
    # The upstream second pass normalizes the first holdings by their sum.
    if all(int(w * investable_minor / p) == 0 for w, p in zip(weights, prices_minor, strict=True)):
        result = {"lots": None, "unspent_minor": None}
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            allocator = DiscreteAllocation(
                weights_by_name, prices, total_portfolio_value=float(investable_minor)
            )
            lots, unspent = allocator.greedy_portfolio(reinvest=False, verbose=False)
        ordered = [lots.get(name, 0) for name in instruments]
        if any(not isinstance(n, (int, np.integer)) or n < 0 for n in ordered):
            raise ValueError("upstream returned invalid lot counts")
        if not math.isfinite(float(unspent)) or not float(unspent).is_integer() or unspent < 0:
            raise ValueError("upstream returned invalid remainder")
        result = {"lots": [int(n) for n in ordered], "unspent_minor": int(unspent)}
    result["runtime"] = {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__}
    json.dump(result, sys.stdout, separators=(",", ":"), allow_nan=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
