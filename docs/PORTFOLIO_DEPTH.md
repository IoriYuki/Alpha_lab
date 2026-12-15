# 用两档合成报价检查建仓成本

2026-12-16（Asia/Shanghai）。RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY。

## 用法

先查看方案，再按给定资金模拟。已启用可选环境时可直接执行。

```bash
target/release/alpha-lab research-portfolio-depth --plan-only
target/release/alpha-lab research-portfolio-depth --case gmv --capital-minor 4810
target/release/alpha-lab research-portfolio-depth --case mvo --capital-minor 6825
target/release/alpha-lab research-portfolio-depth --case gmv --scenario thin
```

`gmv` 对应最小方差，`mvo` 对应均值方差。合成资金按最小货币单位输入，默认 10,000，整数范围 1 至 10 亿。默认情景 `reference`。不能传入行情、路径、命令、上游地址或限额覆盖。

在通用项目 MCP 启动前设置 `ALPHALAB_PORTFOLIO_DEPTH_TOOLS=1`。调用 `research_portfolio_depth` 时可以传入以下对象。

```json
{"case":"gmv","scenario":"reference","capital_minor":4810}
```

此开关只增加一项只读工具。默认工具集不变，受限的研究员和复核者身份不继承该开关。调用不会提交研究、消耗获批运行单位、启动模型或写运行数据库。`--plan-only` 只读冻结规则。缺少运行环境或回执不一致时，工具返回错误，禁止换用估算结果。

## 如何读结果

首先查看外层 `status`、`reason` 和 `result`。`computed` 代表本次合成检查完成并满足所列约束。`blocked` 的 `result` 为空。已经完成的逐档记账仍在 `book`，可用来解释原因。`book.blocks` 保留全部已检测的阻碍。`ledger.status=verified` 仅说明逐笔现金和数量通过 Qlib 对账。

1. [Qlib 优化和 PyPortfolioOpt 整手估算](PORTFOLIO_REPLAY.md#cash-only-lot-estimates)固定使用第 400 秒的决策信息。新账户从全现金开始。CLI 的 `basis` 包含上一步固定调仓回执和资金预估，单手调仓的持仓和成交不进入本账户。MCP 只显示 `capital_preview` 和 `basis_sha256`，避免混淆两次计算。
2. [合成数据](../examples/research/portfolio-depth/market.synthetic.json)的一档由 OpenBB 标准模型解析。价格已经是最小货币单位，数量以合成手数计，每手 10 股。第二档来自独立标记的补充报价，不能用一档数量推断。使用范围、成分名单、发布时间和接收时间均在撮合前核对。缺证场景不会启动数值进程。这里的许可时间窗是合成测试输入，未证明真实行情使用权或退市覆盖。
3. 第 410 秒按 A、B、C 固定顺序模拟买入。每个标的建立独立的 NautilusTrader 二档订单簿，至多尝试一次。限价为决策参考价加一个最小货币单位，压力场景可降至参考价。`matched` 表示价格与数量可匹配的档位，`executed` 只含资金足够且入账的档位。不能全额支付某档时，保留已执行前缀，取消该档和后续买入。仅受深度或限价影响时，取消该标的余量，继续处理下一标的。此处没有排队、延迟撮合或真实委托。
4. 每个实际入账的档位独立收取买入费用。按 10 个基点四舍五入，最低 5。以决策参考价标记持仓，滑点等于成交额减已成交持仓的参考价值。净值为现金加参考价值。复用原规则，以整数交叉相乘检查扣费后单标的 55% 上限、成交额与初始资金之比 90% 上限、持仓权重变化 90% 上限。
5. `book.versus_preview` 对比整手预估。现金差额等于未成交数量的参考价值减滑点再减费用增量。未成交留存的资金不代表节约的交易成本。`book.post_fee` 中的净值差也不代表样本外收益。

| 合成情景 | 干预 | 可观察结果 |
| --- | --- | --- |
| `reference` | 使用原始两档 | 最小方差 4,810 时按 1、3、3 手成交，费用 20，滑点 10，余 480。10,000 时成交额 9,170，超过 90% 换手限制。 |
| `thin` | B 的第二档只提供一手 | 默认资金、最小方差目标下，B 需要 7 手，成交 5 手并取消 2 手。 |
| `price_limit` | 只把 B 的限价降到参考价 | 同一目标下，B 只成交最优卖价的 4 手。 |
| `late_quote` | B 的一档在 411 秒到达 | 在 410 秒没有可见版本，停止。 |
| `missing_clock` | B 的第二档缺接收时间 | 保留时钟未知的证据，停止。 |
| `expired` | 在合成许可区间的右端点使用 | 使用窗口为左闭右开，停止。 |

[冻结协议](../examples/research/portfolio-depth/protocol.synthetic.json) · [验收记录](evidence/portfolio-depth.synthetic.json)

## 复用范围与安装

- [OpenBB Core 2.0.1 的 Fetcher](https://github.com/openbq-org/OpenBB/blob/24f12bf133eb8fa97a192fd60ec57afdab06dc8a/openbb_platform/core/openbb_core/provider/abstract/fetcher.py#L94-L108) 调用离线子类读取内存中的冻结响应，按 [EquityNBBOData](https://github.com/openbq-org/OpenBB/blob/24f12bf133eb8fa97a192fd60ec57afdab06dc8a/openbb_platform/core/openbb_core/provider/standard_models/equity_nbbo.py#L10-L47) 规范最优买卖价和手数。仅使用核心包，无须接入行情商或安装全套应用。[Apache-2.0](https://github.com/openbq-org/OpenBB/blob/24f12bf133eb8fa97a192fd60ec57afdab06dc8a/LICENSE)
- [NautilusTrader 1.231.0 的 Python 入口](https://github.com/nautechsystems/nautilus_trader/blob/27a8e54e7ac3c57d6cbf8891f0283dfbaee97317/crates/model/src/python/orderbook/book.rs#L457-L462) 调用上游 Rust 的 [订单簿](https://github.com/nautechsystems/nautilus_trader/blob/27a8e54e7ac3c57d6cbf8891f0283dfbaee97317/crates/model/src/orderbook/book.rs#L1030-L1037)与[价位遍历](https://github.com/nautechsystems/nautilus_trader/blob/27a8e54e7ac3c57d6cbf8891f0283dfbaee97317/crates/model/src/orderbook/ladder.rs#L473-L507)。显式提供实际冻结深度，避开预设流动性的成交模型。`simulate_fills` 不消耗订单簿，因此同一订单簿只模拟一笔买入。[LGPL-3.0-or-later](https://github.com/nautechsystems/nautilus_trader/blob/27a8e54e7ac3c57d6cbf8891f0283dfbaee97317/LICENSE)
- [Rust 入口](../src/asof/portfolio/optimizer/depth.rs)调用[固定适配器](../workers/portfolio_depth/adapter.py)，沿用原有 PIT 选择、费用、现金及 Qlib Position 对账。MCP 另核对固定来源、两档可见性、成交、撤销量和账本摘要。两层校验不构成独立交易系统或研究验证。

新依赖独立于原 Qlib 解释器。NautilusTrader 需要更新的 pandas，混装会破坏现有固定版本。锁文件面向 CPython 3.12、Linux x86_64、glibc 2.35 以上。此处使用 uv 创建单独的环境。源码包只带[版本和 wheel 哈希](../workers/portfolio_depth/requirements.txt)，不分发依赖二进制。复用现成环境前先运行 `uv pip check`。在新的、尚未安装过的发布目录可运行以下命令。

```bash
cargo build --release --locked
depth=target/release/market-depth
test ! -e "$depth" && uv venv --no-project --python 3.12 "$depth" &&
  uv pip install --python "$depth/bin/python" --only-binary :all: --require-hashes -r workers/portfolio_depth/requirements.txt
uv pip check --python "$depth/bin/python"
python3 -I -B tests/test_portfolio_depth.py
python3 -I -B tests/codex_mcp_smoke.py --depth
```

环境位于 `alpha-lab` 可执行文件旁的 `market-depth/`。运行时无需网络，未配置任何行情商密钥。一次完整请求沿用原优化、单手记账、整手估算，另启动一次合并的 OpenBB 与 NautilusTrader 进程、一次已成交前缀的 Qlib 对账。新增行情进程沿用 CPU 5 秒和总耗时 15 秒上限。独立 Qlib 对账沿用各自的超时。这些是分进程限制。当前未提供多日期或多标的并发撮合、卖出、交易所规则认证、持久化审批新配方、真实市场验证与部署权限。
