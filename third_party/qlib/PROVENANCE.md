# Qlib statistical function provenance

Recorded: 2026-12-09. Scope: a fixed statistical function and synthetic engineering
fixtures, not a Qlib backtest, factor-discovery run, or research-validation decision.

## Pinned upstream and retained files

Canonical repository: [microsoft/qlib](https://github.com/microsoft/qlib).
Commit: [`8a165037314818e6d6b93dc165841e5582063a74`](https://github.com/microsoft/qlib/commit/8a165037314818e6d6b93dc165841e5582063a74).
The following files are retained verbatim. The license contains Microsoft's copyright notice.
Both local Git blob hashes were independently compared with GitHub's file response
at that exact commit and matched. SHA-256 hashes bind the local file bytes separately.

| Local path, relative to this directory | Fixed upstream file | Git blob SHA-1 | SHA-256 |
| --- | --- | --- | --- |
| `qlib/contrib/eva/alpha.py` | [alpha.py](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/eva/alpha.py) | `2c2f9ea7e182dcd89ecd3c99a3b9635131397a59` | `f8e6eb2a4647cb7b2f6ce316fec36f875dcf9125d21515790a145435f5d26229` |
| `LICENSE` | [LICENSE](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/LICENSE) | `9e841e7a26e4eb057b24511e7b92d42b257a80e5` | `c2cfccb812fe482101a8f04597dfc5a9991a6b2748266c47ac91b6a5aae15383` |

From the Rust project root, these byte checks are reproducible without importing Qlib:

```bash
git hash-object third_party/qlib/qlib/contrib/eva/alpha.py third_party/qlib/LICENSE
sha256sum third_party/qlib/qlib/contrib/eva/alpha.py third_party/qlib/LICENSE
```

License: **MIT** (`SPDX-License-Identifier: MIT`), copyright Microsoft Corporation.
The retained license permits use, modification and distribution subject to retaining
the copyright and permission notices, and supplies the software AS IS without warranty.
Keep the full license with redistributed copies or substantial portions. This license
does not grant rights to datasets, services, model outputs, or separately licensed dependencies.

## Reuse and comparison boundary

Only [`calc_ic`](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/eva/alpha.py#L160-L185)
is selected for the fixed worker. Retaining the complete original file makes the
extraction reviewable; adjacent evaluation functions are not part of this integration.
`calc_ic` constructs a pandas DataFrame, groups by `date_col`, and calculates per-group
Pearson correlation and Spearman rank correlation. `dropna` controls removal of undefined
correlations. It does not establish data availability, provenance, trading costs, capacity,
out-of-sample validity, or approval to deploy.

The source-comparison test locates `calc_ic` in both files and compares its source text,
including the signature, body and defaults. The table below gives independent numerical
expectations for the fixture.
The worker's input validation, process limits and receipt are AlphaLab adapter behavior,
not upstream Qlib functionality. Runtime and dependency versions, executed tests and their
outcomes belong in the integration receipt; this provenance record asserts no full-engine
installation, benchmark, controlled baseline result, or completed test suite.

This commit is the separately surveyed Qlib revision. It is **not** a substitute for
RD-Agent's different pinned Qlib dependency in the draft
[controlled baseline protocol](../../docs/BASELINE_PROTOCOL.md).

## Synthetic example and independent expected values

Fixture: [`examples/research/qlib/ic.synthetic.json`](../../examples/research/qlib/ic.synthetic.json).
Its three `SYN_*` identifiers, scores, returns and clocks are invented. Score availability
is 60 seconds before each decision and label end is 3,600 seconds after it. These assigned
clocks exercise the interface; they are not evidence of historical point-in-time availability.

| Decision UTC seconds | Scores (SYN_A, SYN_B, SYN_C) | Forward returns | Pearson IC | Rank IC |
| --- | --- | --- | --- | --- |
| `1704153600` | `[1, 2, 3]` | `[0, 0.01, 0.04]` | `sqrt(12/13)` = `0.9607689228305228` | `1` |
| `1704240000` | `[1, 2, 3]` | `[0.03, 0.02, 0.01]` | `-1` | `-1` |

For the first period, multiplying the returns by 100 gives `[0, 1, 4]` without changing
correlation. Centering scores and scaled returns gives sums of squared deviations `2`
and `26/3`, and sum of cross-products `4`. Pearson IC is therefore
`4 / sqrt(2 * 26/3) = sqrt(12/13)`. The ranks are identical, giving Rank IC `1` despite
the nonlinear relationship. In the second period the returns are a decreasing affine
function of score, so both correlations are `-1`.

The equal-weight arithmetic mean of the **two period correlations** is
`(sqrt(12/13) - 1) / 2 ≈ -0.0196155385847386` for IC and `0` for Rank IC.
Do not pool all six observations and call that the same statistic. A numerical tolerance
such as absolute error `1e-12` accommodates floating-point arithmetic in this fixture;
it is a software comparison tolerance, not a research acceptance threshold.

These values were derived independently using centered sums and untied ranks; they do
not use Qlib as their oracle. Six synthetic observations do not demonstrate alpha,
statistical significance, investability, or superiority over any baseline. They supply
no net-return, drawdown, capacity, cost-model, or deployment evidence.

## Portfolio risk analysis

Added 2026-12-15 at the same Qlib commit and MIT license as `calc_ic`.
The complete [upstream evaluate.py](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/evaluate.py#L26-L93)
is retained verbatim in [qlib/contrib/evaluate.py](qlib/contrib/evaluate.py).

| Artifact | Verified digest |
| --- | --- |
| Git blob SHA-1 | `d315622fcc67f8cee8c9f957c298285c16e22f6c` |
| Complete file SHA-256 | `f4440ebaab095d7f239f5ea53fc8d9f686a304262a10223afb07d93b9d1da636` |
| `risk_analysis`, lines 26–93 joined with LF and no trailing LF, SHA-256 | `858ff3db9498c8fd70e40f720525267374432ae8cde2af90da4595032e1ee909` |

The [Rust wrapper](../../src/qlib_risk.rs) checks both SHA-256 values before
starting a single supervised worker. It includes the complete MIT notice and
executes just the unchanged function with `N=1`, `freq=None`, `mode="product"`.
This branch needs no provider, exchange, calendar, or network. The
[adapter](../../workers/qlib_risk/adapter.py) uses the existing pinned NumPy
and pandas dependencies. The extra process has a 5-second CPU limit and a
15-second wall limit. Only two to nine after-fee intervals are accepted.
The [replay contract](../../docs/PORTFOLIO_REPLAY.md#optional-qlib-risk-analysis)
explains drawdown anchoring and the exclusion of annualized and holdout results.

## Portfolio optimization

On 2026-12-15 the following files were verified against Microsoft Qlib
`8a165037314818e6d6b93dc165841e5582063a74`. Both complete files are retained
under `qlib/contrib/strategy/optimizer/` with the existing [MIT notice](LICENSE).

| Upstream file | Git blob SHA-1 | File SHA-256 |
| --- | --- | --- |
| [base.py](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/strategy/optimizer/base.py) | `715fd498140ff975424355188804f3c7147b41d9` | `c299274d1343c3551306a71e1269ae2ee9c958f44d91c318262fe8dc35baa26c` |
| [optimizer.py](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/strategy/optimizer/optimizer.py) | `a5fb7631275b3badb95626f6815d30a71d999d4d` | `283cb365211731a7a92487b80a0938c5229926dac6034033838fb0759c81edb5` |

The [wrapper](../../src/asof/portfolio/optimizer.rs) checks the file hashes,
inlines the base module at its single relative import, prepends the license
and appends a [fixed adapter](../../workers/qlib_optimizer/adapter.py).
The worker uses Python 3.12.14 and the [existing pins](../../workers/qlib_ic/requirements.txt).
Qlib sends bounds and constraints to SciPy, which [chooses SLSQP](https://github.com/scipy/scipy/blob/v1.17.0/scipy/optimize/_minimize.py#L599-L602).
Its [turnover constraint and warning path](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/strategy/optimizer/optimizer.py#L220-L265)
use the full L1 change and can return the last iterate after an unsuccessful
solve. Any warning invalidates the proposal. No retry removes a limit.

One solve uses at most five CPU seconds and fifteen wall seconds under the
existing supervisor. Position reconciliation runs separately. Planning
starts neither worker. The [analytic test](../../tests/test_qlib_optimizer.py)
solves the equality-constrained diagonal problem independently and verifies
the bounds are slack. [Execution and limitations](../../docs/PORTFOLIO_REPLAY.md#check-one-optimized-rebalance)
