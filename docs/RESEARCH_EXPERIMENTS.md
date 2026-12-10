# 合成因子与组合对照

本轮的运行版本、测试命令、实测指标和实验摘要见[验收回执](evidence/research-workflow.synthetic.json)。

固定实验把两件事分开检验。一是能否从当时可用的原始字段复算出评分，二是增加评分项之后，同一笔资金支付交易费用后的结果如何变化。因子例子和组合例子使用各自的合成原件，不能当成同一个因子从生成到组合交易的连续业绩。

## 从原始字段复算因子

固定权重 `(1,1)` 可以通过研究 MCP 提交为 `weighted_difference_v1`。所有者批准后，Rust 服务从固化的原始字段重新生成评分，调用现有 Qlib 计算，并将结果与具体尝试一同入账。三组预设权重也可分别审批、按尝试计费，完成后按研究编号读取整个网格。[提交、审批与读回](RESEARCH_RUNS.md)

从工程根目录运行，输出目录须尚未存在。命令保存两项原始字段、时钟、名册、表达式、参数、生成的评分快照、执行回执和文件摘要。复核命令读取保存的原件。

```sh
study_dir=$(mktemp -d)
python3 -I -B integrations/factor_recipe/cli.py run --output "$study_dir/factor"
python3 -I -B integrations/factor_recipe/cli.py verify "$study_dir/factor"
```

给定固定的两项权重，由有界表达式计算 `left_weight * raw_a - right_weight * raw_b`。各原始观测必须属于该期名册，且在决策时已发布并收到。生成的分数进入已有的 Rust PIT 选择与 Qlib 的截面 IC、Rank IC 计算。已有历史运行缺失的上游公式继续记作未知。[原始字段](../examples/research/factor-recipe/raw-signals.synthetic.json) · [Qlib 版本及许可证](../third_party/qlib/PROVENANCE.md)

## 检查评分重复与参数敏感性

```sh
python3 -I -B integrations/factor_recipe/sensitivity.py --output "$study_dir/grid"
```

为核对持久化结果，在同一个 release 上运行上述离线命令，再将 `plan.json`、各点 IC、三对暴露相关和指标范围与 `get_factor_grid` 的归档结果逐项比较。未完成的组仍占原位，涉及缺失值的全组范围保留为空。[归档验收](evidence/durable-factor-grid.synthetic.json)

固定网格是 `(1,1)`、`(2,2)` 和 `(1,2)`。每组共用同一决策时点、三只合成标的、引擎和收益定义，并保留各自的原始文件和复核回执。前两组的分数成比例，暴露 Pearson 相关与秩相关均为 1。第三组与第一组的暴露 Pearson 相关约为 0.189，秩相关为 0。三组的 Rank IC 从 0 到 1。报告保留整个网格，不选择最佳参数。一个截面不足以估计多重检验的错误发现率或跨市场状态的稳定性。

## 固定两组交易条件后比较净贡献

在持久化流程中，基线组与候选组分别获批，归档后的净贡献可通过 `compare_factors` 读取。下方命令仍能从同一组原件独立启动两次回放，用于核对集成结果。[持久化运行方式](RESEARCH_RUNS.md) · [归档对照验收](evidence/durable-portfolio-pair.synthetic.json)

两条路径共用已有的输入准备程序、Rust 回放和 Qlib 逐笔记账。归档读取在 Rust 内核对两份账本、金额和观察窗口，再计算差值，因此服务重启后没有 Python worker 也能读取。验收使用离线程序逐项检查两个分支的十个指标和候选减基线的差值。

```sh
python3 -I -B integrations/portfolio_study/compare.py
```

两组从同样的 2,000 个最小货币单位开始，在相同的三个合成决策时点使用相同的名册、报价、资金约束、交易单位和费率，并在同一时点清仓。唯一的差别是候选组评分中多了一项固定权重。已有的 Rust 回放和 Qlib Position 逐笔核账。开发窗口的数据未进入回放。窗口和冻结时刻由合成夹具声明，尚无独立封存的市场样外数据。[对照计划](../examples/research/portfolio-study/plan.synthetic.json) · [Qlib Position 复用依据](../third_party/qlib/COST_PROVENANCE.md)

| 指标 | 基线 | 候选 | 候选减基线 |
| --- | ---: | ---: | ---: |
| 毛损益，最小货币单位 | 60 | 70 | +10 |
| 费用，最小货币单位 | 20 | 40 | +20 |
| 净收益率 | 2.0% | 1.5% | −0.5 个百分点 |
| 观测时点最大回撤 | 1.5% | 2.5% | +1.0 个百分点 |

回撤取初始资金、各执行时点估值以及最后清仓资金。任一组阻塞或回放失败时，报告保留尝试并将比较和净改善字段留空。这个对照检验费用反转的计算路径。完整的 RD-Agent + Qlib 系统比较另有数据、预算和封存要求。[基线协议](BASELINE_PROTOCOL.md)
