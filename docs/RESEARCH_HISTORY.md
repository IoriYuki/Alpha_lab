# 检索已有实验与比较两次合成运行

研究者准备新实验时，可以先查自己已经执行过的尝试。记录包含失败、中断和因数据不足而阻塞的尝试。一次运行后来重试成功，原先的失败仍可用原运行 ID 和尝试编号找回。

## 连接现有工程

使用原有 Rust 研究服务、研究者主体和对应的运行凭据。在受信 MCP 客户端设置 `SYNTHETIC_RUN_URL`、`SYNTHETIC_RUN_TOKEN`，并启用 `ALPHALAB_RESEARCH_HISTORY_TOOLS=1`。这会在该会话的既有工具旁增加三个查询工具。已有运行凭据也有提交合成任务的能力；每次执行仍须由所有者另行批准。凭据配置在宿主环境中。

这三个 HTTP 查询都接受 POST JSON，成功返回 HTTP 200。服务从认证层取得属主，用 SQLite 只读连接和单次读事务查他的研究账本。查询本身无须新建运行、批准尝试或扣除预算。

| MCP 工具 | HTTP 路径 | 用途 |
| --- | --- | --- |
| `search_research` | `/v1/workspace/research/runs/search` | 查某个问题、配方或状态的已终结尝试，返回原件的引用和匹配线索。 |
| `search_factor_history` | `/v1/workspace/research/runs/factor-history` | 按评分的来源、字段与归档数据版本检索，包含重试前的历史失败。 |
| `compare_factors` | `/v1/workspace/research/runs/compare` | 比较两个具体运行尝试，给出指标口径、可比性和原因。 |

## 先找已有结果

先查原问题的关键词，再按同一配方查一遍。按状态查询可以直接找出先前的失败或数据阻塞。

```json
{"query":"momentum decision","match_mode":"related","limit":10}
```

```json
{"fixture":"pit_ic_v1","status":"failed"}
```

默认 `literal` 查原问句里区分大小写的连续子串。`related` 按 Unicode 字母和数字取词、转小写，要求至少一半不同查询词命中（向上取整），并列出实际命中的词。词序可以不同。连续中文短语作为一个词；查中文片段可选 `literal`。配方和状态筛选同时生效。

每页默认 10 条，最多 20 条，按尝试落盘时间的逆序返回。每页最多检查 512 条候选；即使当前页没有命中，只要 `truncated` 为真，就应将 `next_cursor` 作为下一次的 `cursor`，并保持相同查询和页长。

从命中行保留 `run_id`、`attempt`、`definition_sha256` 和 `manifest_sha256`，再通过 `get_run_status` 阅读原尝试。可复用的成功结果直接引用原记录；遇到失败或阻塞，先说明数据、配方或执行条件有哪些变化。问句相似只能提示进一步检查。尚未终结的任务可通过已知运行 ID 查询状态。

## 问句改名或数据修订之后找回证据

提交前可以用 `{"anchor":{"fixture":"pit_ic_v1"}}` 查询；已有运行时也可以使用自己的 `run_id`，包括尚未批准的运行。默认 `factor_and_data` 要求评分来源、字段和数据版本相同。问题文字、研究预算和尝试编号都可以不同。

若要查同一评分来源在哪些数据版本上遇到过阻塞，可使用以下请求。每条命中保留原尝试的清单摘要和阻塞原因。

```json
{"anchor":{"fixture":"pit_ic_v1"},"match_on":"factor","status":"blocked"}
```

原三种配方读取预先提供的评分。因子指纹绑定读取操作、来源和字段，数据版本指纹绑定评分、成分和价格或报价原件摘要。评分接收时间修订会改变数据版本。新增的 `weighted_difference_v1` 保存了生成表达式和两个固定权重，可以按公式和参数查找。它的数据版本绑定原始字段、成分与价格，生成的评分快照另有摘要。时间窗、预算和费用规则仍需用 `compare_factors` 核对。

旧原件没有保存产生评分的上游表达式，回执将其记录为 `upstream_generation_unknown`。这项查询支持查证和追溯；是否复用结果需要结合原运行条件判断。[跨版本验收回执](evidence/factor-lineage.synthetic.json)

## 比较前先核对口径

以下两个 ID 用现场检索得到的值替换。

```json
{
  "left":{"run_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","attempt":1},
  "right":{"run_id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","attempt":2}
}
```

`comparable` 允许在回执写明的范围内并列查看软件指标，如同一决策截面的 Pearson IC 和 Rank IC。`not_comparable` 提供影响比较的差异或缺失证据。两种状态都保留合成标志、研究验证状态和部署权限。基准超额收益、样本外表现、年化指标和因子边际贡献需要各自的证据。

对组合回放，可比较固定资金、手数和费用规则下的账面结果与指定估值时点的回撤。原组合 worker 只保留了依赖版本声明；比较结果列明这项限制。PIT 的截面相关系数没有交易费口径，不能与组合扣费后的收益直接排序。软件指标可以相同，但自比或使用同一配方得出两个相同读数，都不足以构成独立重复研究。

对固定的组合实验，传入同一实例的基线与候选尝试后，`compare_factors` 读取冻结定义和逐笔回放，按候选减基线计算毛损益、费用、净损益、净收益率、观测时点回撤和换手差异。调用方可以交换左右参数。两个来自不同实例的成功回执、失败的尝试或单臂自比都不能给出配对净贡献。[配对运行合同](RESEARCH_RUNS.md)

## 复用依据

P0-C 的 SQLite 表已经保留任务定义、所有者、原始结果、审批、失败原因、预算和尝试清单。查询复用相同的原件和校验函数。上游调查将 MLflow 定位为可选的索引导出目的地；当前的本机查询直接使用主账本，无须新服务或复制实验。原产出的 IC 和组合会计仍来自已接入的 Qlib 路径。[运行合同](RESEARCH_RUNS.md) · [外部项目调查](audit/p0-a/upstream.md) · [合成验收](evidence/research-history.synthetic.json)

## 在临时账本上复验

```sh
cargo build --release --locked --offline
python3 -I -B tests/research_history_http.py
python3 -I -B tests/research_factor_history_http.py
ALPHALAB_REAL_HISTORY_TEST=1 python3 -I -B tests/test_research_history_mcp.py
```

将 `ALPHALAB_PRIOR_RUN_BINARY` 设为本地上一版发布构建的绝对路径，可以额外检验跨版本读取。测试创建自用的临时目录。使用已有的临时测试服务时，也可以用 Codex App Server 的 `tests/codex_mcp_smoke.py --history-fixture QUERY RUN_A RUN_B BLOCKED_RUN` 验证一次真实工具发现与调用。前两个运行应有同口径成功的第一次尝试，第三个应为阻塞样例。
