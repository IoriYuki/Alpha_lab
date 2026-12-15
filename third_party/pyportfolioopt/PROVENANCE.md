# PyPortfolioOpt 整手分配

[PyPortfolio/PyPortfolioOpt](https://github.com/PyPortfolio/PyPortfolioOpt/tree/a6638d2e06dae6f444fd022cfd4b3c528902a85b) 的固定版本为 `a6638d2e06dae6f444fd022cfd4b3c528902a85b`。此目录中两份上游文件按原字节保存。

| 原件 | Git blob | SHA-256 |
| --- | --- | --- |
| [MIT 许可与署名](LICENSE) | `9d1971ba64ddf933ba1572b77c1295e29ea9d225` | `0e401d63a7b31bde363ca577a2537af1c345fccbf532edc55cb589f568b2a883` |
| [离散分配模块](pypfopt/discrete_allocation.py) | `f4033e0db9ec8aa6d3c6af78eaac2e307eaddada` | `7b8204525ed2283dee7dd988f3912328b2ccd294e331652f0b28e08e4f81913f` |

[组装代码](../../src/asof/portfolio/optimizer/sizing.rs)核对原件摘要，在 MIT 声明后选用模块第 6、7、10、11 行及[第 42–285 行](https://github.com/PyPortfolio/PyPortfolioOpt/blob/a6638d2e06dae6f444fd022cfd4b3c528902a85b/pypfopt/discrete_allocation.py#L42-L285)。片段按 LF 连接，末行无换行，SHA-256 为 `ed84bbf21f41e8afc6512c4616dc0958c627e6150abcd7af7d94d9aced444fe1`。不加载 LP 求解方法、CVXPY 或整个包。未改写贪心算法。

[适配器](../../workers/pyportfolioopt/adapter.py)复用当前 Python、NumPy 和 pandas。在固定三个合成标的上按每手价格调用一次 `DiscreteAllocation.greedy_portfolio(reinvest=False, verbose=False)`。限定纯多头、正权重和预留费用后的预算。若三项首轮目标都不足一手，上游第二轮缺少可归一化头寸。此时在调用前返回 `no_initial_whole_lot`，即使单买其中一手可能足够。计算警告和错误都终止本次估算。

[资金预估](../../docs/PORTFOLIO_REPLAY.md#cash-only-lot-estimates)只用于解释资金规模和整手限制。Rust 单独核对现金、费用、数量和扣费后集中度。估算不产生提交给交易系统的订单，也不替换已审批的持仓回放。
