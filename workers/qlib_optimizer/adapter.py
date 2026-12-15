"""Run a fixed Qlib solver once. Never accept a failed solve's last iterate."""
import json
import sys

import scipy


def solve(job):
    method = job["method"]
    model = job["model"]
    if method not in ("gmv", "mvo") or job["nav_minor"] <= 0:
        raise ValueError("unsupported job")
    covariance = np.diag(np.asarray(model["covariance_diagonal"], dtype=float))
    current = np.asarray(job["positions_minor"], dtype=float) / job["nav_minor"]
    signal = np.asarray(job["scores"], dtype=float) if method == "mvo" else None
    optimizer = PortfolioOptimizer(
        method=method, lamb=model["mvo_lambda"], scale_return=model["scale_return"],
        delta=job["turnover_limit_bps"] / 10_000, tol=model["solver_tolerance"],
    )
    # Qlib warns and returns sol.x even when scipy reports success=False.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        try:
            weights = optimizer(covariance, r=signal, w0=current)
        except Warning:
            return None
    return weights.tolist()


if __name__ == "__main__":
    print(json.dumps({
        "weights": solve(json.load(sys.stdin)),
        "runtime": {
            "python": ".".join(map(str, sys.version_info[:3])),
            "numpy": np.__version__, "pandas": pd.__version__, "scipy": scipy.__version__,
        },
    }, allow_nan=False))
