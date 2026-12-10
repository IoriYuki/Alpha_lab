# P0-A 增量架构审计

以下保留 P0-A 盘点时的工程状态。后续各阶段的实际实现、验收和未完成事项见[开发进度与七项产品方向核对](plan.md)。

审计日期为 2026-12-10（Asia/Shanghai）。对象为 AlphaLab 的工程、接口及证据可访问性。附件《AlphaLab：MCP、Agent 与研究运行时增量架构交接》v0.1 的 SHA-256 为 `3c066abd77b0e8332671b81c0e93e13f4e368c741cebdd9296e88355c3217625`。本轮采用其 P0-A 验收范围。后续阶段的工具名、权限和采用流程仍是待评审设计。

## 决策

1. **保留已有 MCP、Rust 任务服务、Qlib worker 和六个职责角色。** 当前 MCP 的两个工具会计算并返回同次调用的合成回执。Site 的存量因子和回放则在另一套 D1 schema 中。建第二个 MCP server 或更换 Agent 框架，都不能使这些存量记录自动成为有权限和来源证明的研究证据。
2. **下一步选一个能验证归属的只读目录。** 在隔离的本地 D1 测试绑定上，用真实迁移和显式授权的合成记录实现因子列表、单条定义、单条已存回放证据。先解决“调用者可以看哪个目录、返回结果是什么性质”，再把同一服务接入 Site 与现有 MCP。旧库缺少逐行所有者，禁止推定历史记录归属。本文附有拒绝条件与回滚办法。[实施清单](plan.md)
3. **真实研究还有三个独立缺口。** 原始数据的许可及 PIT/退市覆盖、可恢复且计入预算的研究运行、作者与核证人分权的同版原件复算。当前声明式预检、审批队列和 CLI 计算各有实现，把三者集中显示不足以补齐这些缺口。[能力矩阵](matrix.md)

本轮重新通过 3 项 MCP 测试、7 项定向 Rust 测试和 14 组本机 HTTP 断言。SQLite 内存实验证实旧 Site 的因子与回放表会拒绝重复键和无父因子的回放，同时两表都没有 owner 或可见性字段。外部依赖也有具体接入成本：Agents SDK v0.26.2 要求 MCP 至少 1.30.0，当前工程固定为 1.29.0。P0-B 上述三项查询均可沿用现有栈。[测试回执](verification.md) · [依赖核对](upstream.md)

## 工程和状态来源

| 位置 | 实查状态 | 本轮如何使用 |
| --- | --- | --- |
| `/workspace/Alpha_lab-mcp` | 开始盘点时工作树干净。分支 `feature/research-mcp`，源码 HEAD `28875179b9c0b3d531e3dde0fd8ba328960de081` | 审计、合成验证与本目录的基点。GitHub 查询的 `main` 为 [8c1c583](https://github.com/IoriYuki/Alpha_lab/commit/8c1c583b0bbea6ad8a89f1fad2c7ab4951a61514)，本地多一个 MCP 提交。 |
| `/workspace/Alpha_lab` | 同一 Git 仓库的主工作树，`work` 分支尚无提交，目录只有 `.git` | 没有在这里重建工程。GitHub 上的已提交源码与这个空工作树可同时存在。 |
| `/workspace/alphalab-control-validation-20261207/Alpha_lab` 及其 `rust/` | 历史验证工作区，两层各有未提交文件，分支分别为 `validation` 和 `rust-validation` | 对照 Rust 副本逐文件比较 SHA-256。当前工作树与其共有的 `src` 20、`workers` 5、`third_party` 5、`examples` 20、`tests` 11 个文件均相同。当前工作树另外有 2 个 MCP 测试文件。未将旧工作区加入发布或迁移。 |
| `/workspace/alphalab-site-validation-20261207/site` | 可读的 Site 源码快照，含 Vinext、React、D1、工作台和准入代理。目录没有 Git 工作树 | 以源码、迁移、保存版本及文件摘要作锚点。Site 目录不在上述 Rust 提交内。详见 [Site 与研究证据](site-and-evidence.md)。 |
| `state.sqlite3` / `workspace.sqlite3` | 前者保存合成线程、任务、审批、审计链与检查点；后者保存每个 owner 的文本任务、事件和结果摘要，成功产物还需磁盘读回 | 两种格式及幂等作用域不同。审计读取 schema 与隔离测试，不打开保留的数据库。[合成 Store](../../../src/store.rs#L16) · [Workspace](../../../src/workspace.rs#L30) |
| 版本化示例、验收 JSON 与 SQLite/D1 | `docs/evidence` 记录的是特定合成检查；Site D1 的 `factors/replays` 是原型存储；正式 Register 有独立来源和授权 | 不把测试断言当作生产行，不把 D1 自增 ID 作为跨来源实验 ID，也不把文本任务成功解释为因子获准采用。 |

**Cloud 与托管。** 已确认当前连接的是原选定的 `…53086501e1b4819189eec2d108272a23` 实例。盘点时对本机 3000（前台）和 8766（已记录的 workspace 端口）探测均返回 `ECONNREFUSED`；它们当时没有可连接的服务。Sites 管理接口的只读查询成功，原项目 `appgprj_6b1576033ed48191aaa355c30cc39404` 状态为 `active`，当前角色为 `owner`，访问方式为 `custom`。版本列表含 v1、v2，v2 源提交为 `9a80dba8a8c5d834897f9faccfb4c3ddd80682d8`，该版本发布记录为 `publish/succeeded`、`has_mcp=false`。本地 MCP 走 stdio，无需上述端口。本轮没有实测外部 Preview、Noise Relay、登录访客或远端 D1 数据面；不能以本机端口结论诊断这些链路。

## 研究治理原件与权限

| 证据 | 本轮可支持的判断 |
| --- | --- |
| [F1 合同与绑定规格 r1](https://chatgpt.com/space/page_da971acd6c308191b7f7273a8f98a2c9) 和 [F4 有界取数规格 r1](https://chatgpt.com/space/page_e0f0dc7bedfc8191bc78ad3cadd308c8) | Pages 元数据和范围摘录可读。F1 为草案，存在引用 F2 r2 的证据；F4 明记“规格草稿，未执行”。数据使用许可、实收数据和正式准入仍需各自证明。没有取得并复算 F2 三份原件，本次保留 `SOURCE_UNVERIFIED`。 |
| [阶段三 v0.3 独立复核草稿](https://chatgpt.com/space/page_28fadab1e6948191bda57a6371dbbfd5) | 可读的具名研究治理材料，列出同版同范围、原件读回和分权要求，明确“未采用／未生效”。可作为 P0-D 的设计与负例来源，不能直接成为强制政策。 |
| Register 与基线指针 | 复核稿含指向 Retail Register r19 的 Library 链接。[既有评估](https://chatgpt.com/space/page_c2b2bf6c63b481918deed8217d85f278)记录当时 r7 索引与 r19 文件有差异。本轮未独立读回该文件字节、最新修订或签署的生效基线。工程文档所链的 [Multi-Agent Control Center](https://chatgpt.com/space/page_6af30b83c1b08191805b355c9e4dd66d) 可读，命中的 Register 链接指向 Fund 项目，不能单凭该链接认定 Retail 的权威指针。 |
| 写入权限 | 上述部分 Page 向当前连接报告 `can_write=true`，Sites 报告 owner。两者均不授予正式登记、研究采用、发布或数据外发权限。当前 [对照实验协议](../../BASELINE_PROTOCOL.md) 明确为未执行草案，尚无获准的数据快照与匹配预算。 |

## 交付索引

- [能力与复用矩阵](matrix.md)给出每项能力的位置、差距、决策与可证伪的验收条件。
- [外部实现核对](upstream.md)与已有 [量化引擎调查](../../REUSE_ASSESSMENT.md)提供固定版本、源码、许可和兼容成本。
- [最小开发方案](plan.md)列出接口、权限、读写分界、状态和回滚，以及 P0-B 至 P2 的退出条件。
- [本轮验证回执](verification.md)记录实际执行的合成检查与未测边界。[补充核查记录](observations.md)记录 Site 元数据、源码对照和内存 schema 实验。

本次交付为工程审计文档及隔离复核。P0-B 三项受权查询、P0-C 研究运行和 P0-D 独立核证均未进入交付或采用状态。
