# AlphaLab 量化与通用后端的 GitHub 复用调查

2026-12-15 采集。结论只覆盖工程复用，所有本地运行均为 RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY。

2026-12-16 进展更新。下表保留调查时的判断。已在独立可选环境接入 [OpenBB Core 2.0.1 与 NautilusTrader 1.231.0](../../PORTFOLIO_DEPTH.md)，仅校验离线最优报价、显式给定的第二档及合成买入。数据源授权和真实撮合规则仍待核验。

## 直接落地的功能

- [Qlib](../../../third_party/qlib/PROVENANCE.md#portfolio-optimization) 计算最小方差和均值方差权重。复用已有 Qlib Position 与 Rust 回放，在实际模拟记账后重新检查硬约束。保留原限额，不接受自动放宽换手约束的求解重试。
- [PyPortfolioOpt](../../../third_party/pyportfolioopt/PROVENANCE.md) 将相同目标权重换算为指定资金下的整手数量。代码与 MIT 声明按原字节留存，仅载入所需方法。使用原来的 Python、NumPy 和 pandas。无需安装额外求解器。
- [研究后端](../../RESEARCH_RUNS.md#select-and-compare-portfolio-optimizers)沿用 rusqlite、MCP Python SDK 和原有审批流程。选择方向、保存尝试、复核、重启读取与对比共用同一份原件。独立资金估算只读。正式记录和权限未迁移。
- 已有 RD-Agent 接入范围见[组件基线](../../RDAGENT_BASELINE.md)。既有候选的版本和授权缺口另见[原始调查](upstream.md)。本表不宣称接通完整 RD-Agent 循环或已经证明研究效果。

## 26 个候选

通过 GitHub 检索量化回测、投资组合、任务编排、实验追踪与数据处理项目，也加入现有依赖和少量对照。按与缺口的相关性选样。Star 与最后推送时间取自公开 [GitHub REST 仓库接口](https://docs.github.com/en/rest/repos/repos#get-a-repository) 的 `stargazers_count` 和 `pushed_at`，采样为 15:33:36–15:33:40 UTC。26 个仓库当时均未归档。Star 只用于发现项目，推送日期不能证明版本已发布、维护质量或结果可信。此表不代表 GitHub 全站排名。

16 项链接到本次核对的固定版本 README，另 3 项链接到工程使用的固定提交，其余为仓库级初筛。许可列为 API 标识，标 ¹ 的三项按固定版本的许可原文补充。引入其他组件前仍需核对具体文件、依赖和分发边界。

| 项目 | Star | 最近推送 UTC | 许可线索 | 与 AlphaLab 的关系及成本 |
| --- | ---: | --- | --- | --- |
| [fastapi/fastapi](https://github.com/fastapi/fastapi) | 105,416 | 2026-12-15 | MIT | 暂缓。已有 Rust HTTP 服务和 MCP。新增 Python 网关会增加一层鉴权和运行维护。 |
| [openbq-org/OpenBB](https://github.com/openbq-org/OpenBB/blob/97d575ea360144bafb71e986040f27f9df5d6cef/README.md) | 76,377 | 2026-11-29 | Apache-2.0¹ | 优先适配。数据提供方接口与标准化可复用，需单独保留授权、PIT、血缘及退市覆盖。 |
| [microsoft/qlib](https://github.com/microsoft/qlib/tree/8a165037314818e6d6b93dc165841e5582063a74) | 51,087 | 2026-12-09 | MIT | 已扩展。继续直接调用 IC、Position 和风险分析，本轮新增两种组合目标。 |
| [apache/airflow](https://github.com/apache/airflow/blob/17806fbe72071b396c7ca2fb720b81c9f4427f3b/README.md) | 47,935 | 2026-12-15 | Apache-2.0 | 暂缓。适合批处理 DAG，当前固定运行无需单独运维调度器和元数据库。 |
| [duckdb/duckdb](https://github.com/duckdb/duckdb/blob/84c193977392ee9700f2de423789c2ccea2d33b8/README.md) | 43,978 | 2026-12-15 | MIT | 优先适配。跨批次证据分析可用只读 SQL 读取已脱敏的列式快照，先量出规模和性能差距。 |
| [pola-rs/polars](https://github.com/pola-rs/polars/blob/1798581b83c102744c8bf7c9a6424e96e4bf573e/README.md) | 40,776 | 2026-12-15 | MIT | 可复用。若 PIT 面板增长，比较延迟扫描及按可见时间连接的内存占用和正确性。 |
| [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading/blob/6f5078ff2df5841b23921f9a1e44c44ef4806dec/README.md) | 40,092 | 2026-12-15 | MIT | 需适配。比较工具可参考，默认排名和赢家语义与不可比时留空的要求冲突。 |
| [conductor-oss/conductor](https://github.com/conductor-oss/conductor/blob/04916404a2a7c1f151e75d06eea8c5fd8f4a3a65/README.md) | 32,589 | 2026-12-15 | Apache-2.0 | 暂缓。跨语言任务编排有用，当前无需再维护工作流服务和第二套状态。 |
| [nautechsystems/nautilus_trader](https://github.com/nautechsystems/nautilus_trader/blob/2cebae707a2a66ce2770bd798ea250578ee9c19a/README.md) | 32,360 | 2026-12-15 | LGPL-3.0 | 优先适配。对照部分成交与多档深度，显式冻结撮合参数和随机性，先隔离复算。 |
| [mlflow/mlflow](https://github.com/mlflow/mlflow/blob/9b247800e470a36196c69c506c710e0eb50b275e/README.md) | 29,236 | 2026-12-15 | Apache-2.0 | 需适配。只导出获准的运行摘要与指标，保留原审计记录和权限。暂未连接追踪服务器。 |
| [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) | 25,164 | 2026-12-14 | MIT | 沿用。MCP 工具发布和鉴权后读取复用 SDK，受限角色保持最少工具。 |
| [temporalio/temporal](https://github.com/temporalio/temporal/blob/e9b03a9b4817f721872136ce72eebe5c1b1116fe/README.md) | 25,084 | 2026-12-15 | MIT | 需适配。多机长任务优先评估持久工作流，外部活动重试须与计费幂等键绑定。 |
| [PrefectHQ/prefect](https://github.com/PrefectHQ/prefect/blob/5030ad1878b8007302748cf82ce11764d91a42ee/README.md) | 24,329 | 2026-12-14 | Apache-2.0 | 可复用。Python 批量研究流候选，先验证工作池与 Rust 审批、取消和重复提交的对应关系。 |
| [mementum/backtrader](https://github.com/mementum/backtrader) | 23,922 | 2024-08-19 | GPL-3.0 | 暂缓。事件回测候选，推送较早。另评 GPL 与重现成本。 |
| [QuantConnect/Lean](https://github.com/QuantConnect/Lean) | 23,039 | 2026-12-15 | Apache-2.0 | 需适配。多市场事件回测对照，先统一数据、时区、手续费和 .NET 隔离成本。 |
| [optuna/optuna](https://github.com/optuna/optuna/blob/9fa7c90e431008144a828c90b4e09c5a347df06e/README.md) | 15,178 | 2026-12-11 | MIT | 可复用。搜索参数须先冻结试验预算，落库全部失败及剪枝记录，控制多重检验。 |
| [OpenByteInc/QuantDinger](https://github.com/OpenByteInc/QuantDinger/blob/b7a259ae01dd63de1a8812fe527ef266343bffc1/README.md) | 14,409 | 2026-12-15 | Apache-2.0 | 可参考。关注后端研究流程和接口。无需引入其整套鉴权、前端或实盘通道。 |
| [polakowo/vectorbt](https://github.com/polakowo/vectorbt/blob/16eae937db92ce990db544af5ac9434b1b1f4226/README.md) | 10,170 | 2026-11-28 | Apache-2.0 + Commons Clause¹ | 暂缓。向量化回测和参数扫描很强，附加条款涉及有偿服务，另需逐笔撮合对照。 |
| [ricequant/rqalpha](https://github.com/ricequant/rqalpha/blob/4384c20ad791a2b72491eff3b8abfeefefb13b1f/README.rst) | 6,932 | 2026-12-10 | 定制条款¹ | 许可阻塞。中国市场规则相关，使用范围先按原文核实，不引入代码。 |
| [aimhubio/aim](https://github.com/aimhubio/aim) | 6,306 | 2026-11-07 | Apache-2.0 | 暂缓。实验可视化候选，与 MLflow 导出重复，增加存储副本。 |
| [PyPortfolio/PyPortfolioOpt](https://github.com/PyPortfolio/PyPortfolioOpt/tree/a6638d2e06dae6f444fd022cfd4b3c528902a85b) | 6,233 | 2026-07-07 | MIT | 已接入。直接用贪心法按资金分整手，保留原许可，复用现有数值依赖。 |
| [dcajasn/Riskfolio-Lib](https://github.com/dcajasn/Riskfolio-Lib/blob/344b899eb72e5636330647f08e3c5d88a8f71a84/README.md) | 4,665 | 2026-11-04 | BSD-3-Clause | 可复用。多风险度量与风险平价有价值，须先准备足够的收益序列和求解器基线。 |
| [rusqlite/rusqlite](https://github.com/rusqlite/rusqlite/tree/499cc7bb986e04cc66e6ed762522f7ea449178d1) | 4,617 | 2026-12-14 | MIT | 沿用。复用已有 SQLite 事务做审批与归档，避免迁移现有记录。 |
| [skfolio/skfolio](https://github.com/skfolio/skfolio/blob/189002002b56e8f8c17e665d335f2c6249ebe779/README.rst) | 2,774 | 2026-12-15 | BSD-3-Clause | 可复用。滚动验证和组合模型选择适合样本外阶段，当前单截面无法检验。 |
| [gradio-app/trackio](https://github.com/gradio-app/trackio) | 1,828 | 2026-12-10 | MIT | 暂缓。轻量追踪候选。需先确定本地记录和外部同步的权限边界。 |
| [cvxgrp/cvxportfolio](https://github.com/cvxgrp/cvxportfolio) | 1,338 | 2026-04-27 | GPL-3.0 | 暂缓。多期凸优化可作对照，先核许可、求解器及多期输入的额外成本。 |

## 影响集成的源码证据

1. **数据获取。** [OpenBB Fetcher](https://github.com/openbq-org/OpenBB/blob/97d575ea360144bafb71e986040f27f9df5d6cef/openbb_platform/core/openbb_core/provider/abstract/fetcher.py#L94-L108) 将查询转换、提取和结果转换分开。可先用冻结响应检查字段映射。对任一数据源，缺授权、发布时间、接收时间或证券覆盖证据时仍阻塞。[该提交的 LICENSE](https://github.com/openbq-org/OpenBB/blob/97d575ea360144bafb71e986040f27f9df5d6cef/LICENSE) 写明 Apache 2.0，行情再分发权限取决于各数据源。
2. **撮合。** [NautilusTrader SizeAwareFillModel](https://github.com/nautechsystems/nautilus_trader/blob/2cebae707a2a66ce2770bd798ea250578ee9c19a/crates/execution/src/models/fill.rs#L992-L1094) 的数量阈值为 10，小单使用 50 的一档数量，大单分档。直接套用这些默认值会改变合成报价中的容量。下一步先冻结两档数量、最小交易单位与费用，针对相同订单比对部分成交、余单和现金。避免引入券商连接。
3. **候选比较。** [Vibe-Trading 的工具](https://github.com/HKUDS/Vibe-Trading/blob/6f5078ff2df5841b23921f9a1e44c44ef4806dec/agent/src/tools/alpha_compare_tool.py#L50-L124) 调用 `compare_alphas`，按 IC 或 IR 排序并返回胜者。[MIT 声明](https://github.com/HKUDS/Vibe-Trading/blob/6f5078ff2df5841b23921f9a1e44c44ef4806dec/LICENSE)可核验。使用前先核对样本、成分历史、费用和多重检验。AlphaLab 当前保留成对差值和不可比原因，不选胜者。
4. **事务。** [rusqlite 0.32.1 的事务实现](https://github.com/rusqlite/rusqlite/blob/499cc7bb986e04cc66e6ed762522f7ea449178d1/src/transaction.rs)已提供本地事务能力。后续若跨主机执行，再以杀进程后恢复、重复投递以及预算只扣一次来评价 Temporal 或 Prefect。任何编排器都不能代替所有者批准。
5. **许可。** [vectorbt](https://github.com/polakowo/vectorbt/blob/16eae937db92ce990db544af5ac9434b1b1f4226/LICENSE.md) 带 Commons Clause，涉及收费分发和服务范围。[RQAlpha](https://github.com/ricequant/rqalpha/blob/4384c20ad791a2b72491eff3b8abfeefefb13b1f/LICENSE) 对商业及组织使用另有授权条款。两者均未引入。对新代码采取逐文件许可核对，不依据 Star 或包名推定可用。

## 推进顺序

先验证多档报价的成交与整手估算差异。数据提供方适配可并行做离线映射，真实接入取决于数据权利。积累足够多的实验后，用同一份脱敏快照比较 SQLite 与 DuckDB 的查询结果、内存和延迟，再决定是否需要新存储依赖。MLflow 和分布式调度后移，避免在当前单机账本外复制研究状态。[本轮回执](../../evidence/portfolio-optimizer.synthetic.json)
