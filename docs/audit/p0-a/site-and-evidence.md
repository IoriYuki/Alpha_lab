# P0-A：原 Site 与本地证据盘点

审计日期为 2026-12-10（Asia/Shanghai）。本篇记录本地源码、schema、说明及既有工程回执的只读盘点。主审另行核验了 Sites 版本、Pages 治理来源和内存迁移，见[补充回执](observations.md)。本文区分“当前文件已核实”“历史回执记载”“候选复用”“未验证 / BLOCKED”，不把架构建议视为已采用基线。

**结论：原 Site 源码和合成工程证据可读；原因子/回放数据读取链路存在，但本轮没有打开 D1 或读取记录。源码尚不具备独立的因子检索、按 ID 只读获取和真实回测结果服务。旧 `/api/lab` 不能直接视为已授权、按用户隔离的只读 MCP 数据接口。**

## 1. 范围、定位与快照

下文 `S` 精确指 `/workspace/alphalab-site-validation-20261207/site`；`M` 指 `/workspace/Alpha_lab-mcp`。路径行号来自本次本地源码，不是线上部署行号。

- 已确认 `S` 存在，是含原研究页面与后续 `/control-plane`、`/workspace`、`/research-workspace` 增量的 Vinext/React/Cloudflare 源码副本。
- `S/.openai/hosting.json:1–5`：`project_id=appgprj_6b1576033ed48191aaa355c30cc39404`、D1 绑定名 `DB`、R2 为 null。manifest 不是数据库 ID、访问令牌或当前部署证明。
- 当前 `/workspace/Alpha_lab` 仅观察到 `.git`；旧交接中的 `/workspace/Alpha_lab/site`、`/workspace/Alpha_lab-HANDOFF.md`、原 `AlphaLab-source.zip` 路径及旧 diagnostics 目录，本次精确路径检查均未找到。不得由此推断另一环境的文件已删除。实际交接副本为 `/workspace/alphalab-control-validation-20261207/Alpha_lab/HANDOFF.md`。
- 本次本地源码盘点没有打开 SQLite/D1/WAL/SHM，未读取 `.dev.vars`、令牌、私钥、登录状态、运行时任务正文、真实研究记录或原始受限数据；未访问线上、Pages 原件、服务接口、预览或数据库；未运行测试、构建、迁移或部署。源码中的固定教学逻辑与既有报告不是数据库记录读取。
- `.dev.vars`、`.wrangler`、`.sites-runtime` 的目录/文件存在性可见；其存在不证明凭证有效、服务正在运行或生产连接完成。本文未检查其内容。

### 可复核的白名单文件摘要

以下 15 个文件组成本站点审计快照。仅覆盖这些源码/说明，不覆盖完整工程、构建输出、运行状态或线上 Site。对路径按字典序排序，以 `SHA256 + 两个空格 + 相对路径 + LF` 拼接后再算 SHA-256，清单摘要为：

`9b292b47ac872d2362ad264d36582d280ddc54ac056ed013931559e3836bdc05`

```text
5c148e50d25582bd0441ef1d0470edf98617b9ee9a501cc78febc2114d4bb48a  .openai/hosting.json
c84aa4dd2d9909058da3354009a901ab5b463672b0d67aec175628b2cc61c6f2  INTEGRATION_SOURCE.json
a79b51d262787e65abf3a37f6d0ce27e1851aeeb55f936f510c413a174333941  INTEGRATION_VALIDATION.json
34940c5b335785698e69175fa7520bf21df115a918985a09af4035378ac2418b  WORKSPACE.md
87d9d9507596516442784f7ca73df0ec20c6523f958bed55b214a71170cc3d61  app/api/agent-workspace/route.ts
c89bfa2e1dd7ee311e18f809411df1b4256bc77b5fa4ea6cc4a83970187e5080  app/api/lab/route.ts
522fa76196390b2f6e846f631a282d664375a71f4564b4e25b4e2321dcb77c8f  app/api/research-admission/route.ts
4265a2e7c2dcb3a6f4b7026f762bf5b6e4caec76cc13c0a45987ee9a9f2e42cc  app/chatgpt-auth.ts
5385cdc250c887f59c14f96c20b0182d25457df0514264fbf2a2e32eabe96c6f  app/page.tsx
056cbbef78c657b979417deba5eb097c1edd86586d2632b19d526c5fc84446f4  app/research.ts
21045a7c49491ce1f54c6901fe6fc7df4d153064dfef483642fcfcd5fa7108da  db/schema.ts
b530592c4a9e3dd951ae86d6b8accb8f9694d4cb03f6d0a9e538d1122c24d29e  drizzle/0000_exotic_rick_jones.sql
c00b6fa3422733b63668ce75ae90460a3dd12dba25e3347ae5059cf396ba5b96  lib/control-proxy.ts
00f4d7f4a130d7baa2f1cad8c2b23fbbb70dfd010d5c47d96a22d071d0f57bba  lib/research-contract.ts
33db2bf7bf890dc3e4f1f7f694b20883426cca5067607a03465125d16a7e0086  lib/workspace-proxy.ts
```

本次还将 `app/api/lab/route.ts`、`app/research.ts`、`db/schema.ts`、上述 SQL migration 和 `.openai/hosting.json` 的当前 SHA-256 与 `S/INTEGRATION_SOURCE.json.original_files` 比对：五项均相同。这证明与保留的来源清单一致，不能代替远端 Git 对象或部署版本核验。该清单 `:3–8` 记录原 ZIP 摘要 `f7033f6cbc15fa8d80de376ce5d985913772497988f9fa8703bcab3e68a11e40`、archive commit comment `9a80dba8a8c5d834897f9faccfb4c3ddd80682d8`，并明确没有 Git object verification、当时未独立核验线上版本。

## 2. Site schema 与数据范围

| 对象 | 已读源码依据 | 实际结构与限制 |
| --- | --- | --- |
| `factors` | [schema](../../../../alphalab-site-validation-20261207/site/db/schema.ts) `:3–11`；`S/drizzle/0000_exotic_rick_jones.sql:1–11` | 自增 `id`；唯一 `identity`；`name`、`hypothesis`、`percentile`、`definition`、`created_at`。无 `user_id`、市场/策略分类、研究状态、审批/许可、数据版本或证据引用列。`identity` 是旧路由拼接定义/名称/假设/分位的 JSON，不等于科研实验身份。 |
| `replays` | `S/db/schema.ts:12–18`；migration `:12–21` | 自增 `id`；`factor_id` 外键；`day`、文本 `result`、`created_at`；唯一 `(factor_id,day)`。没有独立 `run_id` 生命周期、取消/失败历史、成本/数据版本索引或用户归属字段。 |
| D1 绑定 | `S/db/index.ts:5–12`；`S/app/api/lab/route.ts:5` | 依赖运行时 `env.DB`；缺失即失败。旧 lab 路由直接使用 D1 prepare/batch，不经 `getDb()`。本轮只读 schema，未打开任何数据库或判断实际表/行是否存在。 |

以上两个表是旧站点的因子版本与回放存储，不应重新命名为正式 Register。没有从 schema 取得正式登记权、数据许可或研究采用权。

## 3. 路由、身份和读写边界

| 路由 / 页面 | 精确源码依据 | 当前可核实能力与范围 |
| --- | --- | --- |
| `GET /api/lab` | `S/app/api/lab/route.ts:6–14` | 查询全部 factors（倒序）和全部 replays，解析每条 `result` 后整批返回；无检索参数、分页、按 ID GET、字段裁剪或用户条件。函数本身不调用 `getChatGPTUser`。这是代码事实；本轮未请求它。 |
| `POST /api/lab` | 同文件 `:15–62` | `initialize` 写默认 factor 与两个 replay；`save` 写因子；`replay` 校验旧定义/日期后写结果。Origin 仅在存在且不匹配时拒绝，缺失 Origin 不被这条规则拒绝；JSON 解析无此处显式字节上限。不能把它作为只读验证调用。 |
| `/` | `S/app/page.tsx:25–35` | 挂载会 GET lab；空 factors 则自动 POST `initialize`。页面浏览本身不保证只读；本轮没有打开首页。页面按已加载数据 `find/filter` 选择因子及回放（`:16–20`），不等于服务端检索。 |
| 平台身份辅助 | `S/app/chatgpt-auth.ts:11–39`；`S/app/layout.tsx:1–3`；`S/worker/index.ts:5–26` | helper 从可信托管请求头取得 user ID/email；页面根 layout 不统一调用 require-user；worker 包装 connector context。本站应用代码不能单独证明任意外部入口会净化这些身份头。旧 lab 访问依赖已配置的平台私有边界，不能据此宣称已绕过平台认证或已适合公开/多租户 MCP。 |
| `GET /api/agent-workspace` | `S/app/api/agent-workspace/route.ts:6–8`；`S/lib/workspace-proxy.ts:18–37,85–108,124–137` | 显式取身份、缺失/非法身份 401；仅固定 `/v1/workspace`、受校验 `before` 分页；服务端传 `X-Alpha-User-Id` 和 capability，浏览器不能选择上游。当前用户任务范围由 Rust 再执行隔离；Site 本身不是一个新授权中心。 |
| 创建 / 批准 / 取消 | `S/app/api/agent-workspace/tasks/route.ts:6–8`；`tasks/[id]/[action]/route.ts:6–8`；proxy `:58–82` | POST 固定动作、同源 Origin、JSON、精确字段与体积校验；均不是 P0-A 只读调用。工作台任务是 `native_read_only` 文字分析，不能自动当作回测运行（`S/WORKSPACE.md:3–11,22–30`）。 |
| `GET /api/control-plane` | `S/app/api/control-plane/route.ts:7–10`；`S/lib/control-proxy.ts:8–44` | 登录后固定读 `/v1/snapshot`；缺配置 503，生产 HTTPS，8 秒超时，拒绝所有非 2xx，快照校验。这里不向上游转发 user ID，使用整体 reader capability；适用于原私有合成控制面，不能推定有逐用户研究记录权限。 |
| `POST /api/research-admission` | `S/app/api/research-admission/route.ts:6–8`；proxy `:22,65–67,128–131` | 同工作台身份/固定上游，转发 `/v1/workspace/research/evaluate`；仅合成合同预检，不读取 D1 或研究记录、不创建模型任务。 |
| `/research-workspace` | `S/WORKSPACE.md:54–66`；`S/lib/research-contract.ts:99–127` | 草稿和证据缺口展示；断言不是核验证据；状态最多 `research_candidate`，`validated=false`、`deployment_permitted=false`；六项绩效必须 null。不是实盘/回测结果页面。 |

新增代理可复用的保护包括固定路由、服务端身份/凭证、同源 JSON 写入、大小限制、8 秒超时、manual redirects 后拒绝 3xx，以及安全错误响应。开发 loopback 例外仅在编译期 DEV 且指定本机主机/端口下成立（proxy `:96–108`）；它不是生产 HTTPS 服务。

## 4. factor / get / backtest / results 的实际可用性

| 候选能力 | 源码现状 | P0-A 判断 |
| --- | --- | --- |
| `search_factors` | 仅全表列表加页面内选择；没有按关键词/市场/策略/研究状态检索服务 | **部分数据模型存在，工具缺失；真实检索 BLOCKED**。缺获授权只读数据入口、范围定义与分页/限额；不得读取全表后冒称已有安全搜索。 |
| `get_factor` | POST replay 内部有按 ID SELECT（lab `:50–53`），但同时处于写入流程；无独立只读 GET | **部分内部读取存在，外部工具缺失**。候选可复用既有 schema/参数化 SQL，不可为取数据调用 replay。 |
| `submit_backtest` / 原 replay | `S/app/research.ts:25–40` 固定两个索引，252 项确定性教学序列；`actual` 的行情/冷却/占比/阈值留 null，回放主要产出证据状态和教学分位 | **旧原型回放已实现，真实收益回测没有被证明**。不应称其为完整行情回测、样外研究或可交易性验证；本轮未运行。 |
| `get_backtest_results` | 旧 GET 把 `replays.result` 全部解析返回；无独立结果读取契约 | **历史记录容器存在，实际内容/条数未知**。不得将教学判定 JSON 或 native 文字任务输出改标签为真实 backtest result。 |
| `search_research` / `compare_factors` / `list_datasets` | 本次对 `S/app`、`S/lib` 检索对应候选接口名无命中；两个表无通用研究、文献或数据授权目录 | **在本站源码范围未发现**；不能据此断言外部研究项目也不存在。 |
| `get_run_status` | 新工作台 GET 已含自己的用户任务状态及结果，Site 无独立 GET task-ID 路由 | **文字任务状态通路存在**；研究 run 与 native task 的语义/授权映射仍需明确，不能自动复用名称。 |
| 本地 PIT IC / 组合计算 | `M/docs/RESEARCH_TOOLS.md:3–10,37–68` 记录两个现有 synthetic MCP 计算工具；`M/docs/evidence/research-mcp.synthetic.json:14–45` 记载既有验证 | **独立的合成计算能力/历史回执**，不是因子库搜索或研究结果数据库。上述 Site API 未转发它们；本轮不运行，核心实现由另一审计切片核对。 |

## 5. 已有版本、附件和回执层次

| 材料 | 本轮确认的可访问性 / 结论 |
| --- | --- |
| `/tmp/codex-remote-attachments/6b16c183-4dc8-83ea-b3f5-af56696e6030/55A2A834-B8D8-4038-8678-BF52FDEAADD3/1-AlphaLab-site-control-plane-source.zip` | 存在，251,946 bytes，中央目录 130 项；仅查 ZIP 目录元数据，未解包执行。是早期控制面站点源码包，不包含当前所有增量。 |
| `/tmp/codex-remote-attachments/6b16c183-4dc8-83ea-b3f5-af56696e6030/F6E0FA9B-6682-4C29-ABE8-3B3390264991/1-Alpha_lab-control-plane-handoff-20261207-224036.zip` | 存在，125,737 bytes，中央目录 48 项，含 `Alpha_lab/HANDOFF.md` 和旧验收文档。未打开其中状态或任何秘密。 |
| `/workspace/attachments/e8da531f-d7d9-45e4-9263-6320d6607ef4/AlphaLab_MCP_Agent_Architecture_Handoff_v0.1.md` | 存在且可读，23,138 bytes；`:3–8` 明确“架构建议/开发评估、未正式采用”；`:95–115` 的工具清单是候选；`:268–289` 的阶段标准不是完成回执。 |
| `/workspace/alphalab-rust-delivery/` | 确认多个历史 ZIP、SHA 文件和 MCP patch 存在，覆盖 Rust 重建、职责改名、Site 工作台、预检、恢复、PIT/IC、成本、多期组合。文件名不是部署版本或采用证据；本轮未解包、运行或替换。 |
| `S/INTEGRATION_VALIDATION.json:1–47` | 旧本地工程回执：11 项单测、12 浏览器检查、19 项原 TypeScript 诊断；没有部署或线上 D1 访问。这是历史记录，本轮未重跑。 |
| `/workspace/alphalab-site-workspace-validation/VALIDATION.json:1–27` | 历史工作台/真实一次 reviewer 文字任务验收；其 native result 正文及运行库本地盘点未读。记载未部署、未访问生产 D1、当时 browser 未跑。不是市场研究验收。 |
| `/workspace/alphalab-evidence-increment-validation-20261209/VALIDATION.json:31–93` | 历史 Site 17 research /21 workspace /14 control-plane 检查及 28 组实际 Rust→TLS→proxy 合同检查；explicit local fixture 身份，19 项基线类型诊断。`:95–117` 记载当时 managed browser relay 阻断。 |
| `/workspace/alphalab-cloud-connection-20261209/SITE_READ_ONLY_CHECK.json:1–9` | 历史只读平台检查记载同 project、owner、owner-only、latest version 2、没有 publication。该文件只能证明历史观察。本轮跨来源核查的最新版本与权限见[主报告](README.md)。 |
| `/workspace/alphalab-recovery-20261209/REPORT.md:14–48,73–95` | **比上述 browser 阻断记录更晚的局部恢复证据**：manual redirect 修复，54 focused tests，独立带 sandbox Chromium 13 项加私有只读视图 8 项；显式合成身份，managed 登录本地 404。正式平台身份和外部 owner 访问仍未验证/未成功；`:83–90` 明确无部署、还需受保护 HTTPS 与发布授权。不能继续概括为“从未跑过浏览器”，也不能称正式 Site 已连接。 |

既有日志/报告仅按其范围引用；没有用本轮源码阅读继承“当前全部通过”的结论。研究内容、数据库行数、远端 deployed source 与正式权限均未由这些回执证明。

## 6. F1 / F2 / F4、Register 与 baseline

本节只核对**本地设计/来源说明层**；其后完成的 Pages 定位、当前可读性和跨项目链接核实见[主报告](README.md)。`M/docs/ARCHITECTURE_INCREMENT.md:93–119` 是二级来源说明；其中外链是定位线索，不是本轮已读取原件。

| 材料层次 | 本地证据 | 保留的权限 / 可访问性结论 |
| --- | --- | --- |
| F1 prospective input contract r1 | architecture `:101,106–111`；Site `WORKSPACE.md:60–66` 与 research parser `:113–120` | 草案、未采用；`PASS_CONTRACT_DESIGN_ONLY` 不等于 live admission。当前 ADV60 仅 60 槽位合成算术，未证实交易日历/历史可得性。本地目录仅有 F1 Page 链接；主审另读了该 Page 摘录。不能与旧 Site 的 252 项教学分位逻辑混为一套正式政策。 |
| F2 | architecture `:102`；baseline `:41–43` | 只在 F1 绑定草案的转述中出现；原合同、采用证据、QA 未直接核验，保持 `SOURCE_UNVERIFIED`。本地 docs/附件名盘点未见 F2 原件，不扩展搜索受限数据目录。 |
| F4 specification / permission review | architecture `:103,113–119` | 数据规格/获取权限讨论不是 G06 准入，不证明历史授权、覆盖、终端现金流或可交易性。本地仅有来源引用；主审另查规格 Page，未下载数据，不授予跨来源使用权。 |
| 正式 Register | architecture `:104` | 只有源 Page 指针与“既往内部 r19、索引 r7 不一致”的来源限制。未取得当前权威版本、本地正式表、写入接口或授权主体证据；**当前可访问性/正式写权未核实**，不是“不存在”。旧 Site `factors`、MCP 合成回执和本报告均不能替代它。 |
| 科研比较 baseline | `M/docs/BASELINE_PROTOCOL.md:1–16,28–43` | 可读的是未执行/未采用的草案。主比较臂是 RD-Agent 固定 commit 加它所依赖的 Qlib `2fb9380…2b8`；独立复用的 Qlib `8a1650…3a74` 不是等价 baseline 依赖。没有授权数据、冻结条件与实测比较结果，不能宣称优于 baseline。 |
| 新 MCP/Agent 交接 v0.1 | 附件 `:5,18–29,245,268–289` | 研发任务与候选架构，不是正式采用记录。项目间数据/资金/Register 不自动合并；远程 MCP、数据外发、付费调用、认证变化及正式写入需要独立授权。当前 P0-A 只读授权不扩张成这些权限。 |

本次限定目录名检索只发现本地 `BASELINE_PROTOCOL.md`，没有独立命名的 F1/F2/F4/Register 原件。搜索范围仅 `M/docs`、旧工程 `docs` 和当前附件目录；未扫描数据库、凭证、个人研究库或其他项目，因此不作全局不存在判断。

### F2 r2 原件定位与复核

2026-12-10 直接读回的 F1 r1 来源表记载，F2 r2 的规格、合同和合成 QA 三份原件分别与阶段 0 源码包内的三个资源字节一致。下表是该来源表提供的定位信息。包的大小、摘要和成员一致性均待取得文件后独立核验。[F1 r1 来源表](https://chatgpt.com/space/page_da971acd6c308191b7f7273a8f98a2c9)

| 项目 | F1 r1 所载值 |
| --- | --- |
| 工程归档 | `RAL_Quant_Stage0_Source_20261202_r3.zip`，版本 `0.2.1`，371,355 字节 |
| 预期 SHA-256 | `52d866cec89822897a2254d9a87ead3b0c5063d36922300147d50ddcc28c83a6` |
| ChatGPT Library 文件 ID | `libfile_fde3_f-53b2a89d1df88191b541bb9ace2f3a47_6dc10c164da08191b367b372cce0a9c6` |
| 三件资源所在目录 | `ral_quant_system/src/ral/f2/resources/` |

本次只读检查了会话所附站点源码包和控制面交接包的 ZIP 目录，分别有 130 和 48 项，均未命中上述包名、F2 资源路径或 `RAL_F2_` 文件名。F1 Page 链接文件的检索也未返回 F2 原件。现阶段保持 `SOURCE_UNVERIFIED`，采用状态未知。

收到 r3 ZIP 后先核实整包大小和摘要，再逐一记录规格、合同及 QA 的成员路径、版本和字节摘要，核对适用范围。F1 提到的 `ral.f2.dependencies.Receipt`、`SyntheticJournal` 和 `CoverageLedger` 是复用调查入口。若取得另发三件，可逐件比较字节；正式采用仍需同版本、同范围的采用记录。

本轮直接复测了四个既有合成断言，全部通过。它们覆盖可见最高修订与输入顺序无关、原始快照与来源绑定、后来的较小名册无法消除历史缺员，以及删员后重算摘要仍会触发独立覆盖检查。F2 专属规则和 QA 仍待上述原件验收。[版本与摘要测试](../../../tests/asof.rs) · [历史名册测试](../../../tests/universe_asof.rs) · [来源准入测试](../../../src/asof/source_admission.rs)

## 7. 可复用的最小只读切片与阻断

1. **可立即设计的来源/能力元数据切片**：使用上述固定源码/白名单摘要与 schema、权限边界、合成回执的版本/状态元数据。只允许固定资源 ID，保留来源/hash/scope；不提供任意文件路径、原始研究正文或 SQL。现有材料可支撑真实的“工程证据元数据”读取，不能给它命名为真实因子搜索。
2. **可候选复用的任务状态切片**：新 workspace 已有身份、固定代理、任务隔离与分页约定；后端已有本人的持久任务状态时可研究 `get_run_status` 适配。须明确这是文字任务或合成研究任务，保留各自 ID/状态语义；本轮没有读取任务正文或验证当前在线状态。
3. **可候选复用的合成结果切片**：`M/docs/evidence/{pit-ic,cost-replay,portfolio-replay,qlib-ic,research-mcp}.synthetic.json` 已确认存在。可以评估固定、受限、hash 绑定的合成证据结果读取；不改为生产结果、不重新计算冒充既有 run、不满足真实研究采用条件。
4. **因子 search/get 与原 replay results 仍有明确阻断**：须先确认获授权的数据源/身份范围和只读访问路径，增加受限字段、分页、ID 与错误契约，再决定复用 `factors/replays` 的哪些字段。原首页与 POST lab 不适合作为只读验收入口；不为完成“至少三个工具”而伪造数据、改名教学结果或暴露全表。
5. **正式 baseline / Register / F1/F2/F4 原件**：本地仅有草案/二级指针；若后续确需原件，最小输入是各权威来源的版本化定位和明确允许读取的字段/范围。当前不自动联网拉取、复制原件或请求正式写权。

本切片交付的是可复核的盘点与复用候选，不是 P0-B 工具实现、运行验收或架构/研究正式采用。
