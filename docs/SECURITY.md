# 权限、审批与恢复边界

RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY。

这是可信单用户工作区内的最小控制面，不是多租户安全服务。
Codex 平台权限、OS sandbox、项目/Hook 信任与本工程审批是不同层次。
本地 capability 证明持有随机密钥，不证明真人身份。`demo` 自动读取 capability
只为了合成演示；审批始终记为 synthetic_operator，不能当成人工批准。

## 执行面

- worker 只支持六个固定 operation，输入只接受 bounded synthetic numbers。
  没有任意命令、URL、文件路径、API 凭证或真实模型执行入口。
- worker 使用当前 Rust 可执行文件的内部 worker 子命令与 env_clear，最小环境，无 operator key、DB 路径或宿主环境凭证传递。
  Rust worker 仍和父进程是同一 OS 用户，不是抵御恶意代码的独立 sandbox。
- Lab 的六个职责角色为 researcher、architect、reviewer、implementer、validator、quant。
  角色范围和操作白名单在提交及执行时检查。原生 role 文件只读，主 Agent 决定修改。
  当前会话经用户授权的开发协作与 Lab 运行时任务分开记录，不赋予运行时真实模型调用权限。
- native adapter 只允许 initialize/thread start/read/resume；默认无真实 transport。
  明确拒绝 turn/start。协议合成测试不是原生模型集成测试。
- 用户随后授权的一次真实 reviewer 试运行使用独立的 Rust example，见 NATIVE_TRIAL.md。
  它不经过合成 Store，也不改变上述 adapter；CLI 继承配置未经能力隔离审计，
  禁止工具使用是任务范围及事后事件检查，不是对全部 Hooks/MCP 的安全证明。
- 源码审查与网络隔离相互补充；此最小工程未提供容器级网络阻断或 hostile-code runner。

## 状态与审批

- task 定义不可通过 API 修改，含角色、操作、fixture、线程和策略摘要。
- key 重用必须内容相同；成功任务重用前必须校验文件。
- 审批带 task hash、policy hash、到期时间；调度前和结果提交前均检查。
- SQLite `BEGIN IMMEDIATE` 序列化写操作；运行通过租约 fencing 防止旧 worker 提交。
- worker 成功/失败/中断状态持久记录。recover 只处理 failed 或过期 running，
  清除审批并要求重新批准，不假定崩溃任务成功。
- 本地时间作为 TTL/租约时钟，假定宿主时钟可信；不是分布式时钟协议。

## 文件与检查点

state 根目录初建 0700、key 和产物 0600；不要放到共享目录。
路径拒绝遍历、symlink；读取拒绝 hardlink/非普通文件，限制文件大小 2 MB。
显式拒绝名为 Register/formal_register/formal-register 的状态路径。
这不代替正式 Register 的 OS 权限保护；本工程不查找或访问它。

产物使用临时文件 + fsync + atomic replace；SQLite 与文件并非同一个原子事务。
失败可能留下无 DB 引用的文件，不构成成功记录；幂等合成重试可重写同一个确定性产物。
检查点要求没有 running task，含任务、线程、消息与审计链头。
校验检查点不会回退状态、重发任务或重放副作用。完整恢复需同一 state 目录。
默认 Stop Hook 只校验 `.ral/rust-responsibility-v2`；自定义 state 路径需显式运行 checkpoint 校验。

SHA-256 和哈希链检测意外损坏/不一致，不能抵御拥有 DB 与文件完全写权限的同一用户
联合篡改。路径检查也不构成抵御恶意同用户并发替换父目录的 race-free filesystem sandbox。
未来生产化需独立身份、外部审批、受保护审计存储、备份、服务进程隔离和新的威胁模型。

Hooks 不自动写信任，不自动审批。Stop 首次发现失败/损坏会阻断；再次收到
`stop_hook_active=true` 时允许主 Agent报告未完成状态，避免无限循环；不会改变任务状态。

Rust 状态 schema 为 rust-responsibility-v2，policy version 为 2，snapshot/health schema_version 为 2。
打开已有状态前先用受限 `secure_read` 读取 `state-format.json`，拒绝软链接、硬链接、
非普通文件、超限和畸形 JSON；严格接受三个字段：schema 为 rust-responsibility-v2，
mode 为 synthetic，identity 为 32 位小写十六进制。任何 SQLite 连接都必须在该门槛之后。
通过 marker 后，再核查数据库 schema/mode/identity。新 init 的元数据和 operator 事务成功后，
以 0600 临时文件写入并 fsync，再独占原子发布 marker、清除临时链接并 fsync 目录。
缺少 marker 的旧库（包括早期中间 v2）、无效或链接 marker 均不进入 SQLite，因此不会触发
SQLite 即使只读打开也可能发生的 WAL/SHM 更新。初始化中断造成缺失/不完整 marker 时 fail closed，
不自动修复，也不要手工补 marker 来升级旧状态。同用户伪造合法 marker 并篡改数据库不在此保护承诺内。
不会自动迁移 Python 或 rust-synthetic-v1 数据库，也不会重写旧任务、审批或检查点来套用新职责名。
运行平台为 Unix/Linux。SHA-256 产物字节因浮点 JSON 编码可能与 Python 不同，不声称字节兼容。
