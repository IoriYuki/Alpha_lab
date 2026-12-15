# 独立复核一次合成研究运行

AlphaLab 的研究作者可以把某一次已经落盘的尝试交给指定复核者。复核者用独立凭据读取冻结原件并调用程序化检查。原有九个配方和三个订单场景均可在本机 Rust 服务和 MCP 客户端复核。组合对照的基线与候选分别指派。复核时只重算所指派的一臂，记录与原运行共用的 Qlib 记账方法。

`weighted_difference_v1` 的复核从两列原始观测开始。Rust 复核程序独立计算两列各乘以 1 后的差值，核对逐标的评分、发布时间、接收时间、生成记录和查询摘要，再核对截面 IC。它对这个配方签发 v2 程序回执，原三类配方沿用 v1。三个网格配方沿用逐次指派和 v2 复核，按各自固定权重从原始字段重建评分。网格汇总查询无权代替独立复核者签发回执。

## 复核订单场景

作者可按下表的指派流程，选择已归档的 `order_reference_v1`、`order_zero_capacity_v1` 或 `order_missing_ask_v1` 的第 1 次尝试。复核者调用现有 `verify_research_attempt`。v3 回执的 `controlled_recomputation_same_engine` 表示由另一身份使用原版 Rust 与 Qlib Position 复算，算法实现仍然相同。

复算核对八份输入、完整定义和可执行文件摘要。首次有效复核只重放指定场景。它会额外启动一次本地 Qlib 计算，原运行的调用额度和账本保持原样。重复请求返回保存的复核结果。可执行文件版本不一致、计算进程不可用或缺少原件时，系统不能签发匹配结论。

分别读取 `evidence.manifest.status` 与 `verdict`。原运行可以是 `blocked`，而复核结果是 `matched`，表示重放也在同一笔订单遇到同一阻碍。未知的成交率保持为空，不列入 `verified_metrics`。所有回执继续禁止部署。[合成验收](evidence/durable-order-cases.synthetic.json)

## 复核组合优化

所有者可把某次 `optimizer_{case}_v1` 的第 1 次尝试指派给不同身份的复核者。`research-audit-metrics-v4` 核对固定协议、输入、可执行文件、数值计算程序和原回执。`controlled_recomputation_same_engine` 使用相同版本的 Qlib 与 Rust 重放。重复读取已有复核无需再次执行。解析归档数值时保留原有双精度取值，避免末位舍入改变摘要。

[八项合成记录](evidence/portfolio-optimizer.synthetic.json)中两项生成组合，六项因硬约束被拦下。八项重放均为 `matched`。复核一致只说明这些事实可以重现。`blocked` 原件的 `result` 仍为空，已完成的部分记账和扣费后诊断只供查因。资金预估没有进入本次复核。独立算法、真实市场验证和部署许可仍需分别取得证据。

## 在隔离目录启动

为初次验收创建一组临时目录。需要恢复这组运行时，使用原来的三个目录。研究和审计数据库各有独立格式、凭据和锁。

```sh
cargo build --release --locked
alpha_session=$(mktemp -d)
target/release/alpha-lab workspace --cwd "$PWD" --port 8766 \
  --directory "$alpha_session/workspace" --research-state "$alpha_session/runs" \
  --research-agent-owner author --audit-state "$alpha_session/audit" --audit-reviewer reviewer
```

作者会话使用研究凭据。复核会话单独配置数值回环地址 `RESEARCH_AUDIT_URL`，以及审计目录中 `auditor-grant.json` 的 `token` 作为 `RESEARCH_AUDITOR_TOKEN`。网关凭据留在受信服务端。令牌不应写入提示词、仓库或测试回执。单独的本地服务凭据隔离应用权限；对宿主文件系统具有完整访问权的操作者仍然受信。

| 操作 | 请求和权限 |
| --- | --- |
| 取得已完成尝试 | 作者使用 [P0-C 运行接口](RESEARCH_RUNS.md) 提交、经所有者批准后查询运行。选择 `attempts` 中的尝试编号和对应的 `manifest_sha256`。 |
| 指派复核 | 作者调用 `POST /v1/workspace/research/runs/{run_id}/reviews`，提交 `reviewer_principal`、`attempt`、`definition_sha256` 和 `manifest_sha256`。服务核对所有者和预先配置的复核者，然后返回 `review_id`。 |
| 调阅原件 | 作者或被指派的复核者调用 `GET /v1/workspace/research/reviews/{review_id}`。复核 Agent 也可调用 `get_audit_evidence(review_id)`，逐份查验冻结的合成原件及其摘要。 |
| 运行检查 | 复核者调用 `POST /v1/workspace/research/reviews/{review_id}/verify`，正文只含原定义和尝试清单的两个 SHA-256。对应的 MCP 工具为 `verify_research_attempt`。服务自行产生检查结论。 |
| 重读回执 | 以相同 ID 和权限查询。对原版本的重复核证返回已签发的同一回执。追加 `--audit-read-only` 重启后仍可查询归档；写入请求返回 403。 |

审计器通过 SQLite 只读连接访问研究账本。对外放行的原件须与已登记的合成输入逐字节匹配。服务核对任务定义、输入、审批、尝试清单和结果摘要。作者、复核者、运行、尝试和核证范围全部进入持久化记录。问题文本作为数据处理。调用者无法指定检查结果、授予审批权或写正式 Register。

## 如何读结论

- 对 `pit_ic_v1`，Rust 复核器从冻结的成分、分数、价格和时间原件重建截面，独立计算 Pearson IC 和 Rank IC，再与作者结果逐项比对。
- 对 `pit_ic_late_v1`，决策时点尚不可见的分数触发数据阻断。作者若在同一输入上报出有效计算结果，将产生不一致。
- 对 `portfolio_v1`，使用已固定的同一 Rust/Qlib 引擎从原始输入受控复算。回执标明方法、核对的金额和回撤口径，以及版本兼容边界。
- `assigned` 表示等待复核。完成后状态为 `reviewed`，另读 `verdict` 区分一致（`matched`）、不一致（`mismatch`）和缺证（`blocked`）。即使指定指标相符，`research_validated` 与 `deployment_permitted` 仍为 `false`。

独立性指服务端身份和写权限分离，以及回执写明的复算方法。验收使用合成身份和工具调用，没有评估真实模型的研究判断，也没有真人核证签名。GitHub 上游组件的同输入比较记录在[基线适配说明](RDAGENT_BASELINE.md)；完整 RD-Agent 对照研究另受[基线协议](BASELINE_PROTOCOL.md)约束。

## 复现验收

```sh
cargo test --locked --offline
cargo build --release --locked --offline
python3 -I -B tests/research_audit_http.py
ALPHALAB_REAL_AUDIT_TEST=1 ALPHALAB_BASELINE_TEST=1 python3 -I -B tests/test_research_audit_mcp.py
python3 -I -B tests/test_rdagent_baseline.py
```

如需从本机 Codex App Server 重放，先按上表指派一个合成尝试，并向测试进程提供该回环地址与专用复核者凭据。以下命令的三个参数来自指派回执。

```sh
python3 -I -B tests/codex_mcp_smoke.py --baseline \
  --audit-fixture "$review_id" "$definition_sha256" "$manifest_sha256"
```

具体版本、命令和结果见[本轮验收回执](evidence/research-audit.synthetic.json)。
