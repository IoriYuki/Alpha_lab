//! Site-facing, opt-in native text workspace. Separate from the synthetic Store.
use crate::{
    policy::{digest, hash, id, now, ROLES},
    research_audit_host::{AuditOptions, REVIEWS},
    research_service::{self, ResearchService},
    store::{safe_absolute, secure_read},
};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    },
    path::{Path, PathBuf},
    thread,
    time::Duration,
};
use subtle::ConstantTimeEq;
use tiny_http::{Header, Response, Server};

const FORMAT: &str = "alpha-workspace-native-v1";
fn policy_digest() -> String {
    digest(&json!({"version":crate::workspace_runner::POLICY_VERSION,
        "executor_sha256":hash(include_bytes!("workspace_runner.rs")),
        "scope":"native_read_only_text","approval_ttl_seconds":300}))
}
const SCHEMA: &str = "
CREATE TABLE meta(format TEXT NOT NULL);
CREATE TABLE tasks(id TEXT PRIMARY KEY,owner TEXT NOT NULL,idem TEXT NOT NULL,definition TEXT NOT NULL,digest TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL,approval_expires REAL,lease TEXT,result TEXT,native_thread_id TEXT,artifact_sha256 TEXT,error TEXT,UNIQUE(owner,idem));
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,at REAL NOT NULL);
";

pub struct Workspace {
    root: PathBuf,
    db: Connection,
}

pub(crate) fn write_new(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}
pub(crate) fn valid_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn text_field<'a>(v: &'a Value, key: &str, min: usize, max: usize) -> Result<&'a str> {
    let value = v[key].as_str().context("invalid_input")?;
    ensure!(
        (min..=max).contains(&value.chars().count())
            && (min == 0 || !value.trim().is_empty())
            && !value.contains('\0'),
        "invalid_input"
    );
    Ok(value)
}
pub(crate) fn owner_valid(owner: &str) -> bool {
    !owner.is_empty()
        && owner.len() <= 200
        && owner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-.:".contains(&b))
}

impl Workspace {
    pub fn open(path: &Path, create: bool) -> Result<Self> {
        let root = safe_absolute(path)?;
        ensure!(
            !root
                .components()
                .any(|c| ["register", "formal_register", "formal-register"]
                    .contains(&c.as_os_str().to_string_lossy().to_lowercase().as_str())),
            "forbidden_state"
        );
        if !root.exists() {
            ensure!(create, "not_initialized");
            fs::create_dir_all(&root)?;
            fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
        }
        ensure!(root.is_dir(), "invalid_state");
        let marker = root.join("workspace-format.json");
        let fresh = !marker.exists();
        if fresh {
            ensure!(
                create && fs::read_dir(&root)?.next().is_none(),
                "separate_empty_workspace_required"
            );
        } else {
            let format: Value = serde_json::from_slice(&secure_read(&marker)?)?;
            ensure!(format == json!({"format":FORMAT}), "unsupported_workspace");
        }
        // No SQLite connection to missing/foreign formats. Validate every SQLite sidecar too.
        for name in [
            "workspace.sqlite3",
            "workspace.sqlite3-wal",
            "workspace.sqlite3-shm",
            "workspace.key",
            "service.lock",
            "artifacts",
        ] {
            let p = safe_absolute(&root.join(name))?;
            if let Ok(m) = fs::symlink_metadata(p) {
                ensure!(
                    (name == "artifacts" && m.is_dir()) || (m.is_file() && m.nlink() == 1),
                    "invalid_state_file"
                );
            }
        }
        let file = root.join("workspace.sqlite3");
        if fresh {
            write_new(&file, b"")?;
        } else {
            ensure!(file.is_file(), "missing_database");
        }
        let db = Connection::open_with_flags(file, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        db.busy_timeout(Duration::from_secs(2))?;
        if fresh {
            db.execute_batch(&format!("BEGIN IMMEDIATE;{SCHEMA}"))?;
            db.execute("INSERT INTO meta(format) VALUES (?)", [FORMAT])?;
            db.execute_batch("COMMIT")?;
            fs::create_dir(root.join("artifacts"))?;
            fs::set_permissions(root.join("artifacts"), fs::Permissions::from_mode(0o700))?;
            write_new(
                &root.join("workspace.key"),
                format!("{}{}", id(), id()).as_bytes(),
            )?;
            write_new(&marker, &serde_json::to_vec(&json!({"format":FORMAT}))?)?;
        }
        let format: String = db.query_row("SELECT format FROM meta", [], |row| row.get(0))?;
        ensure!(format == FORMAT, "unsupported_workspace");
        Ok(Self { root, db })
    }
    fn tx<T>(&self, f: impl FnOnce() -> Result<T>) -> Result<T> {
        self.db.execute_batch("BEGIN IMMEDIATE")?;
        match f() {
            Ok(v) => {
                self.db.execute_batch("COMMIT")?;
                Ok(v)
            }
            Err(e) => {
                let _ = self.db.execute_batch("ROLLBACK");
                Err(e)
            }
        }
    }
    fn event(&self, task: &str, owner: &str, action: &str) -> Result<()> {
        self.db.execute(
            "INSERT INTO events(task_id,actor,action,at) VALUES (?,?,?,?)",
            params![task, owner, action, now()],
        )?;
        Ok(())
    }
    pub fn task(&self, owner: &str, ident: &str) -> Result<Value> {
        ensure!(owner_valid(owner) && valid_id(ident), "not_found");
        let value=self.db.query_row("SELECT definition,digest,status,created,updated,result,native_thread_id,artifact_sha256,error FROM tasks WHERE id=? AND owner=?",params![ident,owner],|r| {
            Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,f64>(3)?,r.get::<_,f64>(4)?,r.get::<_,Option<String>>(5)?,r.get::<_,Option<String>>(6)?,r.get::<_,Option<String>>(7)?,r.get::<_,Option<String>>(8)?))
        }).optional()?.context("not_found")?;
        let mut out: Value = serde_json::from_str(&value.0)?;
        ensure!(digest(&out) == value.1, "integrity_failed");
        out.as_object_mut().unwrap().remove("policy");
        out["id"] = json!(ident);
        out["definition_sha256"] = json!(value.1);
        out["status"] = json!(value.2);
        out["created_at"] = json!(value.3);
        out["updated_at"] = json!(value.4);
        out["result"] = match value.5 {
            Some(s) => serde_json::from_str(&s)?,
            None => Value::Null,
        };
        out["native_thread_id"] = json!(value.6);
        out["artifact_sha256"] = json!(value.7);
        out["error"] = json!(value.8);
        if out["status"] == "succeeded" {
            let bytes = secure_read(&self.root.join("artifacts").join(ident).join("result.json"))?;
            ensure!(
                bytes.len() <= 65_536
                    && out["artifact_sha256"] == hash(&bytes)
                    && serde_json::from_slice::<Value>(&bytes)? == out["result"],
                "integrity_failed"
            );
        }
        Ok(out)
    }
    pub fn list(&self, owner: &str, before: Option<&str>, enabled: bool) -> Result<Value> {
        ensure!(owner_valid(owner), "invalid_identity");
        let mut stmt = self
            .db
            .prepare("SELECT id FROM tasks WHERE owner=? ORDER BY created DESC,id DESC")?;
        let all = stmt
            .query_map([owner], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let start = if let Some(cursor) = before {
            all.iter().position(|x| x == cursor).context("not_found")? + 1
        } else {
            0
        };
        let ids = all.iter().skip(start).take(10).collect::<Vec<_>>();
        let tasks = ids
            .iter()
            .map(|ident| self.task(owner, ident))
            .collect::<Result<Vec<_>>>()?;
        let next = if start + ids.len() < all.len() {
            ids.last().copied().cloned()
        } else {
            None
        };
        Ok(
            json!({"schema_version":1,"backend":"codex_exec","mode":"native_read_only","roles":ROLES.iter().map(|r|r.0).collect::<Vec<_>>(),"tasks":tasks,"execution_enabled":enabled,"total_tasks":all.len(),"next_before":next}),
        )
    }
    pub(crate) fn task_by_key(&self, owner: &str, key: &str) -> Result<Option<Value>> {
        let id: Option<String> = self
            .db
            .query_row(
                "SELECT id FROM tasks WHERE owner=? AND idem=?",
                (owner, key),
                |row| row.get(0),
            )
            .optional()?;
        id.map(|id| self.task(owner, &id)).transpose()
    }

    pub fn create(&self, owner: &str, body: &Value) -> Result<Value> {
        self.create_inner(owner, body, None)
    }

    pub(crate) fn create_direction_task(&self, owner: &str, body: &Value) -> Result<Value> {
        self.create_inner(owner, body, Some("synthetic_directions_v1"))
    }

    fn create_inner(&self, owner: &str, body: &Value, workflow: Option<&str>) -> Result<Value> {
        ensure!(owner_valid(owner), "invalid_identity");
        let object = body.as_object().context("invalid_input")?;
        ensure!(
            object.len() == 5
                && object.keys().all(|k| [
                    "role",
                    "title",
                    "instructions",
                    "context",
                    "idempotency_key"
                ]
                .contains(&k.as_str()))
                && serde_json::to_vec(body)?.len() <= 65_536,
            "invalid_input"
        );
        let role = text_field(body, "role", 1, 30)?;
        ensure!(ROLES.iter().any(|r| r.0 == role), "invalid_role");
        let key = text_field(body, "idempotency_key", 1, 120)?;
        let mut definition = json!({"role":role,"title":text_field(body,"title",1,120)?,"instructions":text_field(body,"instructions",1,4000)?,"context":text_field(body,"context",0,40000)?,"policy":policy_digest()});
        // Only the server can put this marker into the approved definition.
        if let Some(name) = workflow {
            definition["workflow"] = json!(name);
        }
        let sha = digest(&definition);
        self.tx(||{
            if let Some((ident,old))=self.db.query_row("SELECT id,digest FROM tasks WHERE owner=? AND idem=?",params![owner,key],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))).optional()? {
                ensure!(old==sha,"idempotency_conflict");return self.task(owner,&ident);
            }
            let count:i64=self.db.query_row("SELECT COUNT(*) FROM tasks WHERE owner=?",[owner],|r|r.get(0))?;
            ensure!(count<1000,"task_limit");
            let ident=id();let at=now();
            self.db.execute("INSERT INTO tasks(id,owner,idem,definition,digest,status,created,updated) VALUES (?,?,?,?,?,'awaiting_approval',?,?)",params![ident,owner,key,definition.to_string(),sha,at,at])?;
            self.event(&ident,owner,"created")?;self.task(owner,&ident)
        })
    }
    pub fn approve(&self, owner: &str, ident: &str, sha: &str) -> Result<Value> {
        self.tx(||{
            let task=self.task(owner,ident)?;ensure!(task["definition_sha256"]==sha,"definition_conflict");
            if ["queued","running","succeeded"].contains(&task["status"].as_str().unwrap_or("")){return Ok(task);}
            ensure!(task["status"]=="awaiting_approval","state_conflict");
            self.db.execute("UPDATE tasks SET status='queued',error=NULL,approval_expires=?,updated=? WHERE id=? AND owner=?",params![now()+300.,now(),ident,owner])?;
            self.event(ident,owner,"approved")?;self.task(owner,ident)
        })
    }
    pub fn cancel(&self, owner: &str, ident: &str) -> Result<Value> {
        self.tx(||{
            let task=self.task(owner,ident)?;
            if task["status"]=="cancelled"{return Ok(task);}
            ensure!(["awaiting_approval","queued"].contains(&task["status"].as_str().unwrap_or("")),"state_conflict");
            self.db.execute("UPDATE tasks SET status='cancelled',approval_expires=NULL,updated=? WHERE id=? AND owner=?",params![now(),ident,owner])?;
            self.event(ident,owner,"cancelled")?;self.task(owner,ident)
        })
    }
    pub fn recover_after_exclusive_lock(&self) -> Result<()> {
        self.tx(||{
            self.db.execute("UPDATE tasks SET status='interrupted',lease=NULL,approval_expires=NULL,error='service_restarted',updated=? WHERE status IN ('queued','running')",[now()])?;
            self.event("service","system","startup_recovery")?;Ok(())
        })
    }
    fn claim(&self) -> Result<Option<(String, String, Value)>> {
        self.tx(||{
            self.db.execute("UPDATE tasks SET status='failed',error='approval_expired',updated=? WHERE status='queued' AND approval_expires<=?",params![now(),now()])?;
            let next=self.db.query_row("SELECT owner,id,definition FROM tasks WHERE status='queued' ORDER BY created,id LIMIT 1",[],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?))).optional()?;
            let Some((owner,ident,definition))=next else{return Ok(None)};
            let def:Value=serde_json::from_str(&definition)?;
            ensure!(def["policy"]==policy_digest(),"policy_conflict");
            let mut task=self.task(&owner,&ident)?;
            let lease=id();self.db.execute("UPDATE tasks SET status='running',lease=?,updated=? WHERE id=? AND owner=?",params![lease,now(),ident,owner])?;
            task["status"]=json!("running");self.event(&ident,&owner,"started")?;
            Ok(Some((owner,lease,task)))
        })
    }
    // A failed usage check consumes the approval, not a model call. Do not
    // leave a queued task that could launch unattended after a quota reset.
    fn dispatch_allowed(
        &self,
        owner: &str,
        lease: &str,
        ident: &str,
        usage: &Value,
    ) -> Result<bool> {
        self.tx(|| {
            let expires: f64 = self.db.query_row(
                "SELECT approval_expires FROM tasks WHERE owner=? AND id=? AND status='running' AND lease=?",
                params![owner,ident,lease], |row| row.get(0)
            ).context("stale_lease")?;
            let reason = if expires <= now() {
                "approval_expired"
            } else if usage["can_start"] == true {
                return Ok(true);
            } else {
                usage["reason"].as_str().unwrap_or("weekly_usage_unavailable")
            };
            self.db.execute(
                "UPDATE tasks SET status='awaiting_approval',error=?,approval_expires=NULL,lease=NULL,updated=? WHERE id=? AND owner=?",
                params![reason,now(),ident,owner]
            )?;
            self.event(ident,owner,reason)?;
            Ok(false)
        })
    }
    fn finish(&self, owner: &str, lease: &str, task: &Value, outcome: Result<Value>) -> Result<()> {
        let ident = task["id"].as_str().context("invalid_task")?;
        self.tx(||{
            let current=self.task(owner,ident)?;
            let (active,expires):(Option<String>,Option<f64>)=self.db.query_row("SELECT lease,approval_expires FROM tasks WHERE id=? AND owner=?",params![ident,owner],|r|Ok((r.get(0)?,r.get(1)?)))?;
            ensure!(current["status"]=="running" && active.as_deref()==Some(lease) && current["definition_sha256"]==task["definition_sha256"],"stale_lease");
            let success=outcome.and_then(|value| {
                ensure!(expires.unwrap_or(0.)>now(),"approval_expired");
                let bytes=secure_read(&self.root.join("artifacts").join(ident).join("result.json"))?;
                ensure!(bytes.len()<=65_536 && value["artifact_sha256"]==hash(&bytes) && serde_json::from_slice::<Value>(&bytes)?==value["result"] && value["result"]["role"]==task["role"],"invalid_artifact");Ok(value)
            });
            match success {
                Ok(value)=>{
                    self.db.execute("UPDATE tasks SET status='succeeded',result=?,native_thread_id=?,artifact_sha256=?,lease=NULL,updated=? WHERE id=? AND owner=?",params![value["result"].to_string(),value["native_thread_id"].as_str(),value["artifact_sha256"].as_str(),now(),ident,owner])?;
                    self.event(ident,owner,"succeeded")?;
                },
                Err(_)=>{
                    self.db.execute("UPDATE tasks SET status='failed',error='native_execution_failed',lease=NULL,updated=? WHERE id=? AND owner=?",params![now(),ident,owner])?;
                    self.event(ident,owner,"failed")?;
                }
            }Ok(())
        })
    }
}

fn lock_service(root: &Path) -> Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(root.join("service.lock"))?;
    ensure!(
        file.metadata()?.is_file() && file.metadata()?.nlink() == 1,
        "invalid_lock"
    );
    ensure!(
        unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
        "workspace_already_served"
    );
    Ok(file)
}

pub struct Reply {
    pub status: u16,
    pub body: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AsofRequest {
    query_json: String,
    snapshot_json: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct UniverseAsofRequest {
    query_json: String,
    roster_json: String,
    snapshot_json: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SourceAdmissionRequest {
    query_json: String,
    roster_json: String,
    snapshot_json: String,
    use_at_utc_s: u64,
}

#[derive(Deserialize)]
#[serde(tag = "mode", deny_unknown_fields)]
enum PanelClockRequest {
    #[serde(rename = "synthetic_panel_clock_check")]
    PanelClocks { fixture: String },
}

#[derive(Deserialize)]
#[serde(untagged)]
enum AdmissionRequest {
    Panel(PanelClockRequest),
    Source(SourceAdmissionRequest),
}

fn read_asof_request<'a, T: Deserialize<'a>>(method: &str, body: &'a [u8]) -> Result<T> {
    ensure!(method == "POST", "method_not_allowed");
    // serde also accepts positional sequences for structs by default.
    ensure!(
        body.iter().copied().find(|b| !b.is_ascii_whitespace()) == Some(b'{'),
        "invalid_input"
    );
    serde_json::from_slice(body).map_err(|_| anyhow::anyhow!("invalid_input"))
}

pub fn dispatch(
    root: &Path,
    token: &str,
    enabled: bool,
    method: &str,
    path: &str,
    headers: &[(String, String)],
    body: &[u8],
) -> Reply {
    dispatch_scoped(root, token, enabled, method, path, headers, body, None)
}

#[allow(clippy::too_many_arguments)]
fn dispatch_scoped(
    root: &Path,
    token: &str,
    enabled: bool,
    method: &str,
    path: &str,
    headers: &[(String, String)],
    body: &[u8],
    mut research: Option<&mut ResearchService>,
) -> Reply {
    let reply = |status, body| Reply { status, body };
    let values = |name: &str| {
        headers
            .iter()
            .filter(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
            .collect::<Vec<_>>()
    };
    let auth = values("authorization");
    let candidate = if auth.len() == 1 {
        auth[0].strip_prefix("Bearer ").unwrap_or("")
    } else {
        ""
    };
    let users = values("x-alpha-user-id");
    let gateway = token.len() >= 32
        && bool::from(
            hash(candidate.as_bytes())
                .as_bytes()
                .ct_eq(hash(token.as_bytes()).as_bytes()),
        );
    let run_path = path == research_service::ENDPOINT
        || path
            .strip_prefix(research_service::ENDPOINT)
            .is_some_and(|s| s.starts_with('/'));
    let review_path = path == REVIEWS
        || path
            .strip_prefix(REVIEWS)
            .is_some_and(|s| s.starts_with('/'));
    let agent = if gateway {
        None
    } else {
        research.as_ref().and_then(|service| {
            service
                .agent_owner(candidate)
                .map(|id| (id.to_owned(), "agent"))
                .or_else(|| {
                    service
                        .audit_principal(candidate)
                        .map(|id| (id.to_owned(), "reviewer"))
                })
                .or_else(|| {
                    service
                        .cancellation_owner(candidate)
                        .map(|id| (id.to_owned(), "canceller"))
                })
                .or_else(|| {
                    service
                        .evidence_reader(candidate)
                        .map(|(id, role)| (id.to_owned(), role))
                })
        })
    };
    let reviewer_grant = agent.as_ref().is_some_and(|(_, role)| *role == "reviewer");
    let cancellation_grant = agent.as_ref().is_some_and(|(_, role)| *role == "canceller");
    let evidence_role = agent
        .as_ref()
        .map(|(_, role)| *role)
        .filter(|role| ["research_reader", "review_reader"].contains(role));
    let owner = if gateway {
        if users.len() != 1 || !owner_valid(users[0]) {
            return reply(401, json!({"error":"identity_required"}));
        }
        users[0]
    } else if let Some((owner, _)) = agent.as_ref() {
        let in_scope = if let Some(role) = evidence_role {
            let prefix = if role == "research_reader" {
                research_service::ENDPOINT
            } else {
                REVIEWS
            };
            method == "GET"
                && body.is_empty()
                && path
                    .strip_prefix(prefix)
                    .and_then(|tail| tail.strip_prefix('/'))
                    .is_some_and(valid_id)
                && ["x-alpha-role", "x-alpha-principal", "x-alpha-owner"]
                    .iter()
                    .all(|header| values(header).is_empty())
        } else if cancellation_grant {
            path.strip_prefix(research_service::ENDPOINT)
                .and_then(|s| s.strip_prefix('/'))
                .and_then(|s| s.strip_suffix("/cancel"))
                .is_some_and(valid_id)
        } else {
            review_path || (run_path && !reviewer_grant)
        };
        if !in_scope || !users.is_empty() {
            return reply(403, json!({"error":"scope_not_granted"}));
        }
        owner
    } else {
        return reply(401, json!({"error":"authentication_required"}));
    };
    if !values("origin").is_empty() {
        return reply(403, json!({"error":"server_proxy_required"}));
    }
    if method != "GET" && method != "POST" {
        return reply(405, json!({"error":"method_not_allowed"}));
    }
    if body.len() > 65_536 {
        return reply(413, json!({"error":"input_too_large"}));
    }
    if method == "POST"
        && (values("content-type").len() != 1
            || values("content-type")[0]
                .split(';')
                .next()
                .unwrap_or("")
                .trim()
                != "application/json")
    {
        return reply(415, json!({"error":"json_required"}));
    }
    let result = (|| -> Result<Value> {
        if review_path {
            if evidence_role == Some("review_reader") {
                let id = path
                    .strip_prefix(REVIEWS)
                    .and_then(|tail| tail.strip_prefix('/'))
                    .context("not_found")?;
                return research
                    .as_ref()
                    .context("audit_disabled")?
                    .read_review_evidence(owner, id);
            }
            return research.as_mut().context("audit_disabled")?.review(
                owner,
                reviewer_grant,
                method,
                path,
                body,
            );
        }
        if run_path {
            return research.as_mut().context("research_disabled")?.request(
                owner,
                !gateway,
                cancellation_grant,
                method,
                path,
                body,
            );
        }
        // A pure preflight: authenticate at the same boundary, but do not even open SQLite.
        if path == "/v1/workspace/research/baseline-plan" {
            ensure!(method == "POST", "method_not_allowed");
            return crate::baseline_plan::evaluate(body)
                .map_err(|_| anyhow::anyhow!("invalid_input"));
        }
        if path == "/v1/workspace/research/source-admission" {
            return match read_asof_request(method, body)? {
                AdmissionRequest::Panel(PanelClockRequest::PanelClocks { fixture }) => {
                    crate::asof::panel_clocks::evaluate(&fixture)
                }
                AdmissionRequest::Source(payload) => crate::asof::source_admission::evaluate(
                    payload.query_json.as_bytes(),
                    payload.roster_json.as_bytes(),
                    payload.snapshot_json.as_bytes(),
                    payload.use_at_utc_s,
                ),
            }
            .map_err(|_| anyhow::anyhow!("invalid_input"));
        }
        if path == "/v1/workspace/research/universe-asof" {
            let payload: UniverseAsofRequest = read_asof_request(method, body)?;
            return crate::asof::universe::evaluate(
                payload.query_json.as_bytes(),
                payload.roster_json.as_bytes(),
                payload.snapshot_json.as_bytes(),
            )
            .map_err(|_| anyhow::anyhow!("invalid_input"));
        }
        if path == "/v1/workspace/research/asof" {
            let payload: AsofRequest = read_asof_request(method, body)?;
            return crate::asof::evaluate(
                payload.query_json.as_bytes(),
                payload.snapshot_json.as_bytes(),
            )
            .map_err(|_| anyhow::anyhow!("invalid_input"));
        }
        if path == "/v1/workspace/research/evaluate" {
            ensure!(method == "POST", "method_not_allowed");
            let payload: Value =
                serde_json::from_slice(body).map_err(|_| anyhow::anyhow!("invalid_input"))?;
            return crate::research::evaluate(&payload);
        }
        let state = Workspace::open(root, false)?;
        if let Some(tail) = path.strip_prefix(research_service::directions::ENDPOINT) {
            ensure!(gateway, "approval_not_granted");
            return research
                .as_mut()
                .context("research_disabled")?
                .directions(&state, owner, method, tail, body);
        }
        if method == "GET" {
            if let Some(id) = path.strip_prefix("/v1/workspace/tasks/") {
                ensure!(valid_id(id) && body.is_empty(), "not_found");
                return Ok(json!({"task":state.task(owner,id)?}));
            }
            let before = if path == "/v1/workspace" {
                None
            } else {
                let c = path
                    .strip_prefix("/v1/workspace?before=")
                    .context("not_found")?;
                ensure!(valid_id(c), "invalid_input");
                Some(c)
            };
            return state.list(users[0], before, enabled);
        }
        let payload: Value =
            serde_json::from_slice(body).map_err(|_| anyhow::anyhow!("invalid_input"))?;
        let task = if path == "/v1/workspace/tasks" {
            state.create(users[0], &payload)?
        } else {
            let parts = path
                .strip_prefix("/v1/workspace/tasks/")
                .context("not_found")?
                .split('/')
                .collect::<Vec<_>>();
            ensure!(parts.len() == 2 && valid_id(parts[0]), "not_found");
            match parts[1] {
                "approve" => {
                    ensure!(enabled, "execution_disabled");
                    ensure!(
                        payload.as_object().map(|o| o.len()) == Some(1),
                        "invalid_input"
                    );
                    state.approve(
                        users[0],
                        parts[0],
                        text_field(&payload, "definition_sha256", 64, 64)?,
                    )?
                }
                "cancel" => {
                    ensure!(payload == json!({}), "invalid_input");
                    state.cancel(users[0], parts[0])?
                }
                _ => anyhow::bail!("not_found"),
            }
        };
        Ok(json!({"task":task}))
    })();
    match result {
        Ok(v) => reply(
            if method == "POST"
                && (path == "/v1/workspace/tasks"
                    || path == research_service::directions::ENDPOINT
                    || path == research_service::ENDPOINT
                    || (run_path && path.ends_with("/reviews")))
            {
                201
            } else {
                200
            },
            v,
        ),
        Err(e) => {
            let code = e.to_string();
            let status = match code.as_str() {
                "not_found" => 404,
                "method_not_allowed" => 405,
                "idempotency_conflict"
                | "definition_conflict"
                | "manifest_conflict"
                | "direction_unavailable"
                | "history_scan_limit"
                | "state_conflict"
                | "campaign_predecessor_incomplete"
                | "campaign_usage_unavailable"
                | "campaign_budget_exhausted"
                | "campaign_evidence_mismatch"
                | "archived_evidence_unavailable"
                | "version_conflict" => 409,
                "invalid_input" | "invalid_role" | "unsupported_recipe" => 400,
                "invalid_agent_output" => 422,
                "execution_disabled" => 503,
                "task_limit"
                | "run_budget_exhausted"
                | "owner_budget_exhausted"
                | "owner_record_limit"
                | "attempt_history_limit" => 429,
                "approval_not_granted"
                | "cancellation_not_granted"
                | "reviewer_forbidden"
                | "self_review_forbidden"
                | "audit_read_only"
                | "evidence_release_denied" => 403,
                "research_disabled" | "audit_disabled" => 503,
                _ => 503,
            };
            reply(
                status,
                json!({"error":if status==503 && !["execution_disabled","research_disabled","audit_disabled"].contains(&code.as_str()){"workspace_unavailable"}else{&code}}),
            )
        }
    }
}

pub fn serve(root: &Path, cwd: &Path, port: u16, enabled: bool) -> Result<()> {
    serve_with_research(root, cwd, port, enabled, None, None)
}

pub fn serve_with_research(
    root: &Path,
    cwd: &Path,
    port: u16,
    enabled: bool,
    research_path: Option<&Path>,
    agent_owner: Option<&str>,
) -> Result<()> {
    serve_with_audit(root, cwd, port, enabled, research_path, agent_owner, None)
}

pub fn serve_with_audit(
    root: &Path,
    cwd: &Path,
    port: u16,
    enabled: bool,
    research_path: Option<&Path>,
    agent_owner: Option<&str>,
    audit: Option<AuditOptions<'_>>,
) -> Result<()> {
    serve_with_research_controls(
        root,
        cwd,
        port,
        enabled,
        research_path,
        agent_owner,
        None,
        audit,
    )
}

/// A dedicated cancellation grant is opt-in and requires a new v2 research ledger.
pub fn serve_with_research_controls(
    root: &Path,
    cwd: &Path,
    port: u16,
    enabled: bool,
    research_path: Option<&Path>,
    agent_owner: Option<&str>,
    cancel_owner: Option<&str>,
    audit: Option<AuditOptions<'_>>,
) -> Result<()> {
    serve_with_evidence_readers(
        root,
        cwd,
        port,
        enabled,
        research_path,
        agent_owner,
        cancel_owner,
        audit,
        false,
    )
}

/// Separate, opt-in credentials for owner run receipts and assigned review archives.
pub fn serve_with_evidence_readers(
    root: &Path,
    cwd: &Path,
    port: u16,
    enabled: bool,
    research_path: Option<&Path>,
    agent_owner: Option<&str>,
    cancel_owner: Option<&str>,
    audit: Option<AuditOptions<'_>>,
    evidence_readers: bool,
) -> Result<()> {
    if evidence_readers {
        let author = agent_owner.context("evidence readers require a research agent owner")?;
        let reviewer = audit
            .context("evidence readers require an audit reviewer")?
            .reviewer;
        ensure!(
            owner_valid(author) && owner_valid(reviewer) && author != reviewer,
            "evidence readers require distinct research and audit principals"
        );
    }
    let research_root = research_path
        .map(|p| research_service::separate_path(p, root))
        .transpose()?;
    ensure!(
        (agent_owner.is_none() && cancel_owner.is_none()) || research_root.is_some(),
        "research directory required"
    );
    let audit_root = audit
        .map(|cfg| -> Result<PathBuf> {
            let research = research_root
                .as_deref()
                .context("research directory required for audit")?;
            ensure!(owner_valid(cfg.reviewer), "invalid audit reviewer");
            research_service::separate_path(cfg.directory, root)?;
            research_service::separate_path(cfg.directory, research)
        })
        .transpose()?;
    let audit = audit
        .zip(audit_root.as_deref())
        .map(|(cfg, directory)| AuditOptions { directory, ..cfg });
    let state = Workspace::open(root, true)?;
    let _lock = lock_service(&state.root)?;
    let cwd = fs::canonicalize(safe_absolute(cwd)?)?;
    ensure!(cwd.is_dir(), "cwd_directory_required");
    let token = String::from_utf8(secure_read(&state.root.join("workspace.key"))?)?;
    let server =
        Server::http(("127.0.0.1", port)).map_err(|_| anyhow::anyhow!("workspace_bind_failed"))?;
    let mut research = research_root
        .as_deref()
        .map(|p| {
            if evidence_readers {
                ResearchService::start_with_evidence_readers(
                    p,
                    &token,
                    agent_owner,
                    cancel_owner,
                    audit,
                    true,
                )
            } else {
                ResearchService::start_with_controls(p, &token, agent_owner, cancel_owner, audit)
            }
        })
        .transpose()?;
    state.recover_after_exclusive_lock()?;
    let root = state.root.clone();
    drop(state);
    let worker_root = root.clone();
    let worker = thread::spawn(move || -> Result<()> {
        if !enabled {
            return Ok(());
        }
        loop {
            let db = Workspace::open(&worker_root, false)?;
            if let Some((owner, lease, task)) = db.claim()? {
                let ident = task["id"].as_str().context("invalid_task")?;
                if task["workflow"] == "synthetic_directions_v1"
                    && !db.dispatch_allowed(
                        &owner,
                        &lease,
                        ident,
                        &crate::codex_usage::check(&cwd),
                    )?
                {
                    continue;
                }
                let outcome = crate::workspace_runner::execute(
                    &cwd,
                    &worker_root.join("artifacts").join(ident),
                    &task,
                );
                db.finish(&owner, &lease, &task, outcome)?;
            } else {
                thread::sleep(Duration::from_millis(300));
            }
        }
    });
    println!(
        "{}",
        json!({"listening":server.server_addr().to_string(),"mode":"native_read_only","execution_enabled":enabled,"token_file":root.join("workspace.key"),"state":root,"synthetic_research_enabled":research.is_some()})
    );
    for mut request in server.incoming_requests() {
        let headers = request
            .headers()
            .iter()
            .map(|h| (h.field.to_string(), h.value.to_string()))
            .collect::<Vec<_>>();
        let mut body = Vec::new();
        let read = request.as_reader().take(65_537).read_to_end(&mut body);
        let alive = !enabled || !worker.is_finished();
        let r = if read.is_err() {
            Reply {
                status: 400,
                body: json!({"error":"invalid_input"}),
            }
        } else {
            dispatch_scoped(
                &root,
                &token,
                enabled && alive,
                request.method().as_str(),
                request.url(),
                &headers,
                &body,
                research.as_mut(),
            )
        };
        let mut response =
            Response::from_string(serde_json::to_string(&r.body)?).with_status_code(r.status);
        for (k, v) in [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ] {
            response.add_header(Header::from_bytes(k, v).unwrap());
        }
        let _ = request.respond(response);
    }
    Ok(())
}

#[cfg(test)]
#[path = "workspace_evidence_tests.rs"]
mod evidence_tests;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn research_cancellation_requires_its_own_narrow_owner_grant() {
        fn call(
            service: &mut ResearchService,
            root: &Path,
            gateway: &str,
            token: &str,
            user: Option<&str>,
            method: &str,
            path: &str,
            body: &[u8],
        ) -> Reply {
            let mut headers = vec![
                ("Authorization".to_owned(), format!("Bearer {token}")),
                ("Content-Type".to_owned(), "application/json".to_owned()),
            ];
            if let Some(user) = user {
                headers.push(("X-Alpha-User-Id".to_owned(), user.to_owned()));
            }
            dispatch_scoped(
                root,
                gateway,
                false,
                method,
                path,
                &headers,
                body,
                Some(service),
            )
        }
        let scratch = tempfile::tempdir().unwrap();
        let root = scratch.path().join("research");
        let gateway = "a".repeat(64);
        let mut service = ResearchService::start_with_controls(
            &root,
            &gateway,
            Some("owner"),
            Some("owner"),
            None,
        )
        .unwrap();
        let agent: Value =
            serde_json::from_slice(&fs::read(root.join("research-agent-grant.json")).unwrap())
                .unwrap();
        let cancel: Value =
            serde_json::from_slice(&fs::read(root.join("research-cancel-grant.json")).unwrap())
                .unwrap();
        let token = cancel["token"].as_str().unwrap();
        let submission = json!({"idempotency_key":"cancel-http","question":"Synthetic cancellation permission","fixture":"pit_ic_v1","budget_units":1});
        let created = call(
            &mut service,
            &root,
            &gateway,
            agent["token"].as_str().unwrap(),
            None,
            "POST",
            research_service::ENDPOINT,
            &serde_json::to_vec(&submission).unwrap(),
        );
        assert_eq!(created.status, 201);
        let run_path = format!(
            "{}/{}",
            research_service::ENDPOINT,
            created.body["run_id"].as_str().unwrap()
        );
        let path = format!("{run_path}/cancel");
        let body = serde_json::to_vec(
            &json!({"definition_sha256":created.body["definition_sha256"],"expected_attempt":0}),
        )
        .unwrap();
        for (auth, user) in [
            (agent["token"].as_str().unwrap(), None),
            (gateway.as_str(), Some("owner")),
        ] {
            let denied = call(
                &mut service,
                &root,
                &gateway,
                auth,
                user,
                "POST",
                &path,
                &body,
            );
            assert_eq!(denied.status, 403);
            assert_eq!(denied.body["error"], "cancellation_not_granted");
        }
        assert_eq!(
            call(
                &mut service,
                &root,
                &gateway,
                token,
                Some("owner"),
                "POST",
                &path,
                &body
            )
            .status,
            403
        );
        for (method, endpoint) in [
            ("GET", run_path.clone()),
            ("POST", research_service::ENDPOINT.to_owned()),
            ("POST", format!("{run_path}/approve")),
            ("POST", format!("{run_path}/reviews")),
        ] {
            assert_eq!(
                call(
                    &mut service,
                    &root,
                    &gateway,
                    token,
                    None,
                    method,
                    &endpoint,
                    b"{}"
                )
                .status,
                403
            );
        }
        assert_eq!(
            call(
                &mut service,
                &root,
                &gateway,
                token,
                None,
                "GET",
                &path,
                b""
            )
            .status,
            405
        );
        let done = call(
            &mut service,
            &root,
            &gateway,
            token,
            None,
            "POST",
            &path,
            &body,
        );
        assert_eq!(done.status, 200);
        assert_eq!(done.body["execution_state"], "never_started");
        assert_eq!(
            call(
                &mut service,
                &root,
                &gateway,
                token,
                None,
                "POST",
                &path,
                &body
            )
            .body,
            done.body
        );
        let other = service
            .request(
                "other",
                true,
                false,
                "POST",
                research_service::ENDPOINT,
                &serde_json::to_vec(&submission).unwrap(),
            )
            .unwrap();
        let other_path = format!(
            "{}/{}/cancel",
            research_service::ENDPOINT,
            other["run_id"].as_str().unwrap()
        );
        let other_body = serde_json::to_vec(
            &json!({"definition_sha256":other["definition_sha256"],"expected_attempt":0}),
        )
        .unwrap();
        assert_eq!(
            call(
                &mut service,
                &root,
                &gateway,
                token,
                None,
                "POST",
                &other_path,
                &other_body
            )
            .status,
            404
        );
    }
    fn body(key: &str) -> Value {
        json!({"role":"reviewer","title":"Test","instructions":"Review this","context":"source text","idempotency_key":key})
    }
    #[test]
    fn identity_digest_and_idempotency() {
        let tmp = tempfile::tempdir().unwrap();
        let s = Workspace::open(tmp.path(), true).unwrap();
        let t = s.create("user-a", &body("one")).unwrap();
        let ident = t["id"].as_str().unwrap();
        assert_eq!(s.create("user-a", &body("one")).unwrap()["id"], t["id"]);
        let mut changed = body("one");
        changed["context"] = json!("different");
        assert!(s.create("user-a", &changed).is_err());
        assert!(s.task("user-b", ident).is_err());
        assert!(s
            .approve("user-b", ident, t["definition_sha256"].as_str().unwrap())
            .is_err());
        assert!(s.approve("user-a", ident, &"0".repeat(64)).is_err());
        assert_eq!(
            s.approve("user-a", ident, t["definition_sha256"].as_str().unwrap())
                .unwrap()["status"],
            "queued"
        );
        let expiry: f64 =
            s.db.query_row("SELECT approval_expires FROM tasks", [], |r| r.get(0))
                .unwrap();
        s.approve("user-a", ident, t["definition_sha256"].as_str().unwrap())
            .unwrap();
        assert_eq!(
            expiry,
            s.db.query_row("SELECT approval_expires FROM tasks", [], |r| r
                .get::<_, f64>(0))
                .unwrap()
        );
        assert_eq!(s.cancel("user-a", ident).unwrap()["status"], "cancelled");
        assert!(s.claim().unwrap().is_none());
    }
    #[test]
    fn expiry_restart_and_single_instance() {
        let tmp = tempfile::tempdir().unwrap();
        let s = Workspace::open(tmp.path(), true).unwrap();
        let lock = lock_service(tmp.path()).unwrap();
        assert!(lock_service(tmp.path()).is_err());
        let t = s.create("a", &body("one")).unwrap();
        s.approve(
            "a",
            t["id"].as_str().unwrap(),
            t["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        s.db.execute("UPDATE tasks SET approval_expires=0", [])
            .unwrap();
        assert!(s.claim().unwrap().is_none());
        assert_eq!(
            s.task("a", t["id"].as_str().unwrap()).unwrap()["error"],
            "approval_expired"
        );
        let t = s.create("a", &body("two")).unwrap();
        s.approve(
            "a",
            t["id"].as_str().unwrap(),
            t["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        let (owner, lease, claimed) = s.claim().unwrap().unwrap();
        s.recover_after_exclusive_lock().unwrap();
        assert!(s
            .finish(&owner, &lease, &claimed, Err(anyhow::anyhow!("failed")))
            .is_err());
        assert_eq!(
            s.task("a", t["id"].as_str().unwrap()).unwrap()["status"],
            "interrupted"
        );
        drop(lock);
    }
    #[test]
    fn rejects_old_state_before_sqlite() {
        let tmp = tempfile::tempdir().unwrap();
        fs::write(tmp.path().join("state.sqlite3"), b"old protected database").unwrap();
        assert!(Workspace::open(tmp.path(), true).is_err());
        assert_eq!(fs::read_dir(tmp.path()).unwrap().count(), 1);
        assert_eq!(
            fs::read(tmp.path().join("state.sqlite3")).unwrap(),
            b"old protected database"
        );
    }
    #[test]
    fn research_preflight_is_authenticated_and_does_not_open_state() {
        let tmp = tempfile::tempdir().unwrap();
        let absent_state = tmp.path().join("must-not-be-created");
        let token = "r".repeat(64);
        let headers = vec![
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "fixture-user".into()),
            ("content-type".into(), "application/json".into()),
        ];
        let path = "/v1/workspace/research/evaluate";
        let body = include_bytes!("../examples/research/draft.synthetic.json");
        let response = dispatch(&absent_state, &token, false, "POST", path, &headers, body);
        assert_eq!(response.status, 200);
        assert_eq!(response.body["status"], "data_blocked");
        assert_eq!(response.body["validated"], false);
        assert!(!absent_state.exists());
        assert_eq!(
            dispatch(&absent_state, &token, false, "POST", path, &[], body).status,
            401
        );
        assert_eq!(
            dispatch(&absent_state, &token, false, "GET", path, &headers, b"").status,
            405
        );
        assert_eq!(
            dispatch(&absent_state, &token, false, "POST", path, &headers, b"{}").status,
            400
        );
        assert_eq!(
            dispatch(
                &absent_state,
                &token,
                false,
                "POST",
                path,
                &headers,
                b"null"
            )
            .status,
            400
        );
        assert_eq!(
            dispatch(
                &absent_state,
                &token,
                false,
                "POST",
                path,
                &headers,
                &vec![0; 65_537]
            )
            .status,
            413
        );
        let mut browser = headers.clone();
        browser.push(("origin".into(), "https://other.invalid".into()));
        assert_eq!(
            dispatch(&absent_state, &token, false, "POST", path, &browser, body).status,
            403
        );
        assert!(!absent_state.exists());
    }
    #[test]
    fn research_asof_keeps_raw_bytes_and_fails_closed_without_workspace_state() {
        let tmp = tempfile::tempdir().unwrap();
        let absent_state = tmp.path().join("must-not-be-created");
        let token = "p".repeat(64);
        let headers = vec![
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "fixture-user".into()),
            ("content-type".into(), "application/json".into()),
        ];
        let path = "/v1/workspace/research/asof";
        let send = |method, headers: &[(String, String)], body: &[u8]| {
            dispatch(&absent_state, &token, false, method, path, headers, body)
        };
        let key = json!({"instrument":"fixture", "field":"close", "period_end_utc_s":100});
        let mut snapshot = json!({"schema_version":1, "mode":"synthetic_asof",
            "source_id":"fixture-source", "records":[{"key":key, "revision":1,
                "published_at_utc_s":120, "received_at_utc_s":125, "state":"value", "value":12}]});
        let encode = |snapshot: &Value| {
            let snapshot_json = format!("{}\r\n", serde_json::to_string_pretty(snapshot).unwrap());
            let query_json = json!({"schema_version":1, "mode":"synthetic_asof",
                "source_id":"fixture-source", "snapshot_sha256":hash(snapshot_json.as_bytes()),
                "cutoff_utc_s":125, "required":[key]})
            .to_string();
            json!({"query_json":query_json, "snapshot_json":snapshot_json})
        };

        let envelope = encode(&snapshot);
        let body = serde_json::to_vec(&envelope).unwrap();
        let response = send("POST", &headers, &body);
        assert_eq!(response.status, 200);
        let direct = crate::asof::evaluate(
            envelope["query_json"].as_str().unwrap().as_bytes(),
            envelope["snapshot_json"].as_str().unwrap().as_bytes(),
        )
        .unwrap();
        assert_eq!(response.body, direct);
        assert_eq!(response.body["status"], "ready");
        assert_eq!(response.body["panel"][0]["value"], 12);

        snapshot["records"][0]["received_at_utc_s"] = Value::Null;
        let blocked = send(
            "POST",
            &headers,
            &serde_json::to_vec(&encode(&snapshot)).unwrap(),
        );
        assert_eq!(blocked.status, 200);
        assert_eq!(blocked.body["status"], "blocked");
        assert_eq!(blocked.body["decisions"][0]["reason"], "unknown_clock");
        assert!(blocked.body["panel"].is_null());

        let mut mismatched = envelope.clone();
        mismatched["snapshot_json"] = json!(snapshot.to_string());
        let mismatched = serde_json::to_vec(&mismatched).unwrap();
        let positional =
            serde_json::to_vec(&json!([envelope["query_json"], envelope["snapshot_json"]]))
                .unwrap();
        let mut paths = envelope;
        paths["snapshot_path"] = json!("state.sqlite3");
        let paths = serde_json::to_vec(&paths).unwrap();
        let duplicate = [br#"{"query_json":"{}","#.as_slice(), &body[1..]].concat();
        for invalid in [&mismatched, &paths, &duplicate, &positional] {
            let reply = send("POST", &headers, invalid);
            assert_eq!(reply.status, 400);
            assert_eq!(reply.body, json!({"error":"invalid_input"}));
        }
        assert_eq!(send("POST", &[], &body).status, 401);
        assert_eq!(send("GET", &headers, b"").status, 405);
        assert_eq!(send("POST", &headers, &vec![0; 65_537]).status, 413);
        assert_eq!(send("POST", &headers[..2], &body).status, 415);
        let mut browser = headers;
        browser.push(("origin".into(), "https://browser.invalid".into()));
        assert_eq!(send("POST", &browser, &body).status, 403);
        assert!(!absent_state.exists());
    }
    #[test]
    fn research_universe_asof_matches_evaluator_and_never_opens_workspace() {
        let tmp = tempfile::tempdir().unwrap();
        let absent_state = tmp.path().join("must-not-be-created");
        let token = "u".repeat(64);
        let headers = vec![
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "fixture-user".into()),
            ("content-type".into(), "application/json".into()),
        ];
        let send = |method, headers: &[(String, String)], body: &[u8]| {
            dispatch(
                &absent_state,
                &token,
                false,
                method,
                "/v1/workspace/research/universe-asof",
                headers,
                body,
            )
        };
        let query = include_str!("../examples/research/universe/query.synthetic.json");
        let roster = include_str!("../examples/research/universe/roster.synthetic.json");
        let snapshot = include_str!("../examples/research/asof/snapshot.synthetic.json");
        let envelope = json!({"query_json":query, "roster_json":roster, "snapshot_json":snapshot});
        let body = serde_json::to_vec(&envelope).unwrap();
        let reply = send("POST", &headers, &body);
        let direct = crate::asof::universe::evaluate(
            query.as_bytes(),
            roster.as_bytes(),
            snapshot.as_bytes(),
        )
        .unwrap();
        assert_eq!(reply.status, 200);
        assert_eq!(reply.body, direct);

        let mut missing = envelope.clone();
        missing.as_object_mut().unwrap().remove("roster_json");
        let missing = serde_json::to_vec(&missing).unwrap();
        let mut extra = envelope.clone();
        extra["roster_path"] = json!("workspace.sqlite3");
        let extra = serde_json::to_vec(&extra).unwrap();
        let duplicate = [br#"{"roster_json":"{}","#.as_slice(), &body[1..]].concat();
        let positional = serde_json::to_vec(&json!([query, roster, snapshot])).unwrap();
        let mut altered = envelope;
        altered["roster_json"] = json!(format!("{roster} "));
        let altered = serde_json::to_vec(&altered).unwrap();
        for invalid in [&missing, &extra, &duplicate, &positional, &altered] {
            let reply = send("POST", &headers, invalid);
            assert_eq!(reply.status, 400);
            assert_eq!(reply.body, json!({"error":"invalid_input"}));
        }
        assert_eq!(send("POST", &[], &body).status, 401);
        assert_eq!(send("GET", &headers, b"").status, 405);
        assert_eq!(send("POST", &headers, &vec![0; 65_537]).status, 413);
        assert_eq!(send("POST", &headers[..2], &body).status, 415);
        let mut browser = headers;
        browser.push(("origin".into(), "https://browser.invalid".into()));
        assert_eq!(send("POST", &browser, &body).status, 403);
        assert!(!absent_state.exists());
    }

    #[test]
    fn baseline_plan_uses_the_workspace_gateway_without_opening_state() {
        let tmp = tempfile::tempdir().unwrap();
        let absent = tmp.path().join("must-remain-absent");
        let token = "t".repeat(64);
        let headers = [
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "fixture-user".into()),
            ("content-type".into(), "application/json".into()),
        ];
        let send = |method, headers: &[(String, String)], body: &[u8]| {
            dispatch(
                &absent,
                &token,
                false,
                method,
                "/v1/workspace/research/baseline-plan",
                headers,
                body,
            )
        };
        let raw = include_bytes!("../examples/research/baseline/plan.synthetic.json");
        let receipt = send("POST", &headers, raw);
        assert_eq!(receipt.status, 200);
        assert_eq!(receipt.body, crate::baseline_plan::evaluate(raw).unwrap());
        assert_eq!(receipt.body["status"], "matched");
        assert_eq!(send("POST", &[], raw).status, 401);
        assert_eq!(send("GET", &headers, b"").status, 405);
        assert_eq!(send("POST", &headers, br#"{"approved":true}"#).status, 400);
        assert!(!absent.exists());
    }

    #[test]
    fn source_admission_authenticates_and_checks_the_use_time_without_opening_state() {
        let tmp = tempfile::tempdir().unwrap();
        let absent = tmp.path().join("no-workspace");
        let token = "t".repeat(64);
        let headers = [
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "fixture-user".into()),
            ("content-type".into(), "application/json".into()),
        ];
        let send = |method, headers: &[(String, String)], body: &[u8]| {
            dispatch(
                &absent,
                &token,
                false,
                method,
                "/v1/workspace/research/source-admission",
                headers,
                body,
            )
        };
        let mut request = json!({
            "query_json":include_str!("../examples/research/universe/query.synthetic.json"),
            "roster_json":include_str!("../examples/research/universe/roster.synthetic.json"),
            "snapshot_json":include_str!("../examples/research/asof/snapshot.synthetic.json"),
            "use_at_utc_s":300
        });
        let body = serde_json::to_vec(&request).unwrap();
        let full = send("POST", &headers, &body);
        assert_eq!(full.status, 200);
        assert_eq!(full.body["status"], "ready");
        assert_eq!(send("POST", &[], &body).status, 401);
        assert_eq!(send("GET", &headers, b"").status, 405);
        for invalid in [
            r#"{"mode":"synthetic_panel_clock_check","fixture":"pit_ic_v1","fixture":"pit_ic_late_v1"}"#,
            r#"{"mode":"synthetic_panel_clock_check","mode":"synthetic_panel_clock_check","fixture":"pit_ic_v1"}"#,
            r#"{"mode":"synthetic_panel_clock_check","fixture":"pit_ic_v1","use_at_utc_s":300}"#,
            r#"{"mode":"synthetic_panel_clock_check","fixture":"portfolio_v1"}"#,
            r#"{"mode":"unknown","fixture":"pit_ic_v1"}"#,
        ] {
            assert_eq!(send("POST", &headers, invalid.as_bytes()).status, 400);
        }
        request["use_at_utc_s"] = json!(500);
        let expired = send("POST", &headers, &serde_json::to_vec(&request).unwrap());
        assert_eq!(expired.status, 200);
        assert_eq!(expired.body["status"], "blocked");
        assert!(expired.body["panel_sha256"].is_null());
        request["rights"] = json!("pass");
        assert_eq!(
            send("POST", &headers, &serde_json::to_vec(&request).unwrap()).status,
            400
        );
        assert!(!absent.exists());
    }

    #[test]
    fn http_auth_and_write_scope() {
        let tmp = tempfile::tempdir().unwrap();
        Workspace::open(tmp.path(), true).unwrap();
        let token = "t".repeat(64);
        let headers = vec![
            ("authorization".into(), format!("Bearer {token}")),
            ("x-alpha-user-id".into(), "u".into()),
            ("content-type".into(), "application/json".into()),
        ];
        assert_eq!(
            dispatch(tmp.path(), &token, true, "GET", "/v1/workspace", &[], b"").status,
            401
        );
        let mut browser = headers.clone();
        browser.push(("origin".into(), "https://evil.invalid".into()));
        assert_eq!(
            dispatch(
                tmp.path(),
                &token,
                true,
                "POST",
                "/v1/workspace/tasks",
                &browser,
                b"{}"
            )
            .status,
            403
        );
        assert_eq!(
            dispatch(
                tmp.path(),
                &token,
                true,
                "POST",
                "/v1/workspace/tasks",
                &headers,
                &vec![0; 65_537]
            )
            .status,
            413
        );
        let created = dispatch(
            tmp.path(),
            &token,
            false,
            "POST",
            "/v1/workspace/tasks",
            &headers,
            &serde_json::to_vec(&body("one")).unwrap(),
        );
        assert_eq!(created.status, 201);
        let path = format!(
            "/v1/workspace/tasks/{}/approve",
            created.body["task"]["id"].as_str().unwrap()
        );
        assert_eq!(
            dispatch(tmp.path(), &token, false, "POST", &path, &headers, b"{}").status,
            503
        );
    }
    #[test]
    fn verifies_success_artifact_and_pagination() {
        let tmp = tempfile::tempdir().unwrap();
        let s = Workspace::open(tmp.path(), true).unwrap();
        for n in 0..11 {
            s.create("a", &body(&n.to_string())).unwrap();
        }
        let page = s.list("a", None, true).unwrap();
        assert_eq!(page["tasks"].as_array().unwrap().len(), 10);
        assert_eq!(
            s.list("a", page["next_before"].as_str(), true).unwrap()["tasks"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        let t = &page["tasks"][0];
        s.approve(
            "a",
            t["id"].as_str().unwrap(),
            t["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        let (owner, lease, task) = s.claim().unwrap().unwrap();
        let dir = tmp
            .path()
            .join("artifacts")
            .join(task["id"].as_str().unwrap());
        fs::create_dir(&dir).unwrap();
        let result =
            json!({"role":"reviewer","summary":"fixture","output":"test output","limitations":[]});
        let bytes = serde_json::to_vec(&result).unwrap();
        fs::write(dir.join("result.json"), &bytes).unwrap();
        s.finish(
            &owner,
            &lease,
            &task,
            Ok(json!({"result":result,"native_thread_id":null,"artifact_sha256":hash(&bytes)})),
        )
        .unwrap();
        assert_eq!(
            s.task(&owner, task["id"].as_str().unwrap()).unwrap()["status"],
            "succeeded"
        );
        fs::write(dir.join("result.json"), b"tampered").unwrap();
        assert!(s.task(&owner, task["id"].as_str().unwrap()).is_err());
    }
}
