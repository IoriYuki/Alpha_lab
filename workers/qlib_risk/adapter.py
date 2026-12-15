"""Use Qlib's pinned risk_analysis on fee-adjusted valuation intervals."""
import json
import sys

import numpy as np
import pandas as pd

nav = json.load(sys.stdin)
if not isinstance(nav, list) or not 3 <= len(nav) <= 10 or not all(
    type(value) is int and 0 < value < 2**53 for value in nav
):
    raise ValueError("expected a complete positive synthetic NAV path")

changes = pd.Series(nav, dtype="float64").pct_change(fill_method=None).iloc[1:]
# Use the actual intervals for the distribution. Qlib's running peak starts
# at the first supplied observation, so add initial capital for drawdown only.
anchored = pd.concat([pd.Series([0.0]), changes], ignore_index=True)
with np.errstate(divide="ignore", invalid="ignore"):
    intervals = risk_analysis(changes, N=1, freq=None, mode="product")["risk"]
    path = risk_analysis(anchored, N=1, freq=None, mode="product")["risk"]

print(json.dumps({
    "geometric_mean_per_interval": float(intervals["mean"]),
    "sample_log_return_std": float(intervals["std"]),
    "max_drawdown": abs(float(path["max_drawdown"])),
    "numpy": np.__version__,
    "pandas": pd.__version__,
}, allow_nan=False))
