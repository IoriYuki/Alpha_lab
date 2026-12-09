# 审计补充回执

2026-12-10（Asia/Shanghai）。以下为主审独立读取，仅保留技术字段。MCP、Rust 和 HTTP 的隔离测试另见[验证回执](verification.md)。

## 权威来源查询

| 实际查询 | 读回结果 | 证明范围 |
| --- | --- | --- |
| GitHub `fetch_commit(IoriYuki/Alpha_lab, main)`；Cloud `git worktree list --porcelain`、`git status --short --branch`、`git rev-parse HEAD` | 公开主线 `8c1c583b0bbea6ad8a89f1fad2c7ab4951a61514`，本地 MCP 工程基点 `28875179b9c0b3d531e3dde0fd8ba328960de081`。所在分支为 `feature/research-mcp` | 附件描述不能代替当前版本检查。未 push。 |
| Cloud `environment_status`、本机 TCP `connect_ex` | Cloud ID `ccarenv_b64_Y2NhcmVudl81MzA4NjUwMWUxYjQ4MTkxODllZWMyZDEwODI3MmEyMw`。在该 Linux 实例上，`127.0.0.1:3000`、`:8766` 均返回 errno 111。前次 workspace 监听地址来自历史 `BACKEND_CONNECTION.json` | 既有应用未在这两个端口监听。不推断外部网络节点、转发或 Noise Relay 状态。 |
| Sites `get_site`、`list_site_versions`、v2 的 `get_deployment_status` | 原 project 可读，身份角色 `owner`、访问模式 `custom`。v2 源为 `9a80dba8a8c5d834897f9faccfb4c3ddd80682d8`；v1 为 `7959c8b49434262d3bfa154ba715b7ff30b1ae77`。v2 发布记录显示 `succeeded`、`has_mcp=false`。另一次 `get_site(include_mcp_connection=true)` 返回 `INVALID_ARGUMENT`，明确本次发布未声明 MCP | 是托管元数据的读证，未申请写凭据、调用业务端点或发布。v2 的源指针可与原 ZIP 注释交叉核对，不等价于本地新增文件已上线。 |
| Pages `read_page(include_content=false)`、对治理词的摘录读取 | F1 和 F4 规格、F4 权限核查、架构草稿与控制中心可读。阶段三 v0.3 核证稿可读，标记为未采用。对相关 Page 可见编辑权限仅记录为技术能力 | 未复制正式记录。未把草稿采用、账号或读取能力升级为程序授权。 |
| Pages `read_page` 对阶段三稿检索 Register，再执行 `search_page_file_references` | 找到指向 Retail Register r19 的 Library 超链接；在该页的文件索引中检索 `Register r19 write_protocol` 返回 0 段、无下页。控制中心命中的可读文件引用另属 Fund Register | 已知历史定位。此结果不证明文件消失；本轮未独立验证其原始字节、现行授权、最新修订或基线指针。 |

## 代码对照与 SQLite schema 小实验

以下从两个工作树对照相对路径及内容摘要。仅遍历列出的源码目录，不扫描凭据、数据库、原始研究数据或产物。

```python
from hashlib import sha256
from pathlib import Path

current = Path("/workspace/Alpha_lab-mcp")
prior = Path("/workspace/alphalab-control-validation-20261207/Alpha_lab/rust")
for name in ("src", "workers", "third_party", "examples", "tests"):
    def files(root):
        return {p.relative_to(root): sha256(p.read_bytes()).hexdigest()
                for p in root.rglob("*") if p.is_file()
                and p.suffix != ".pyc" and "__pycache__" not in p.parts}
    new, old = files(current / name), files(prior / name)
    shared = new.keys() & old.keys()
    print(name, len(shared), sum(new[p] == old[p] for p in shared), sorted(new.keys() - old.keys()))
```

实测共有文件数／摘要相同数分别为 20/20、5/5、5/5、20/20、11/11。当前目录在这五组内另有 `tests/codex_mcp_smoke.py` 和 `tests/test_research_mcp.py`。

在 Site 源码目录运行系统 Python 的 SQLite 3.53.1，将**当前保留的真实迁移**执行于 `:memory:`。只创建一条合成因子及一条空对象合成回放。检查索引与外键约束的可执行行为。下面给出等价的可复跑命令。

```sh
cd /workspace/alphalab-site-validation-20261207/site
python3 -I -B - <<'PY'
import sqlite3
from pathlib import Path
db = sqlite3.connect(":memory:")
db.execute("PRAGMA foreign_keys=ON")
db.executescript(Path("drizzle/0000_exotic_rick_jones.sql").read_text())
for table in ("factors", "replays"):
    print(table, [row[1] for row in db.execute(f"PRAGMA table_info({table})")])
db.execute("INSERT INTO factors VALUES (1,'fixture','SYNTHETIC','test',20,'v1','t')")
db.execute("INSERT INTO replays VALUES (1,1,'d','{}','t')")
for query in [
    "INSERT INTO factors SELECT NULL,identity,name,hypothesis,percentile,definition,created_at FROM factors",
    "INSERT INTO replays SELECT NULL,factor_id,day,result,created_at FROM replays",
    "INSERT INTO replays VALUES(NULL,99,'d','{}','t')",
]:
    try:
        db.execute(query)
    except sqlite3.IntegrityError:
        print("constraint rejected")
    else:
        raise AssertionError("constraint unexpectedly accepted")
db.close()
PY
```

读回的两个表分别有 7 列与 5 列，均无 owner、可见性或许可列。重复 identity、同因子同日期、孤立 factor_id 三次写入均被拒绝。SQLite 内存试验只证明该迁移的约束，未打开现有 SQLite 文件或云端 D1，未证明 D1 运行时鉴权或 P0-B 端到端读取。
