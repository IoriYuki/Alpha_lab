use crate::{policy::*, worker, PROVENANCE};
use anyhow::{bail, ensure, Context, Result};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, ToSql};
use serde_json::{json, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;

const SCHEMA: &str = "
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE threads(id TEXT PRIMARY KEY,label TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE messages(thread_id TEXT REFERENCES threads(id),key TEXT,body TEXT NOT NULL,PRIMARY KEY(thread_id,key));
CREATE TABLE tasks(id TEXT PRIMARY KEY,idem TEXT UNIQUE NOT NULL,definition TEXT NOT NULL,digest TEXT NOT NULL,status TEXT NOT NULL,attempt INTEGER NOT NULL DEFAULT 0,lease TEXT,deadline REAL,artifact TEXT,checksum TEXT,error TEXT);
CREATE TABLE approvals(task_id TEXT PRIMARY KEY REFERENCES tasks(id),digest TEXT NOT NULL,policy TEXT NOT NULL,expires REAL NOT NULL,kind TEXT NOT NULL);
CREATE TABLE workers(id TEXT PRIMARY KEY,task_id TEXT REFERENCES tasks(id),status TEXT NOT NULL,created REAL NOT NULL,finished REAL);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,body TEXT NOT NULL,previous TEXT NOT NULL,checksum TEXT NOT NULL);
CREATE TABLE checkpoints(id TEXT PRIMARY KEY,path TEXT NOT NULL,checksum TEXT NOT NULL);";

pub struct Store {
    pub root: PathBuf,
    pub db: Connection,
    pub identity: String,
}

pub fn safe_absolute(path: &Path) -> Result<PathBuf> {
    let p = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };
    ensure!(
        !p.components().any(|c| matches!(c, Component::ParentDir)),
        "parent traversal rejected"
    );
    for ancestor in p.ancestors() {
        if let Ok(m) = fs::symlink_metadata(ancestor) {
            ensure!(!m.file_type().is_symlink(), "symlink rejected");
        }
    }
    Ok(p)
}
pub fn secure_read(path: &Path) -> Result<Vec<u8>> {
    let p = safe_absolute(path)?;
    let mut f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(p)?;
    let m = f.metadata()?;
    ensure!(
        m.is_file() && m.nlink() == 1 && m.len() <= 2_000_000,
        "small, unlinked regular file required"
    );
    let mut data = Vec::new();
    (&mut f).take(2_000_001).read_to_end(&mut data)?;
    ensure!(data.len() <= 2_000_000, "file too large");
    Ok(data)
}
pub fn key_file(path: &Path) -> Result<String> {
    Ok(String::from_utf8(secure_read(path)?)?.trim().to_owned())
}

impl Store {
    pub fn open(path: &Path, create: bool) -> Result<Self> {
        let root = safe_absolute(path)?;
        ensure!(
            !root
                .components()
                .any(|c| ["register", "formal_register", "formal-register"]
                    .contains(&c.as_os_str().to_string_lossy().to_lowercase().as_str())),
            "formal Register paths forbidden"
        );
        if !root.exists() {
            ensure!(create, "state not initialized");
            fs::create_dir_all(&root)?;
            fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
        }
        ensure!(root.is_dir(), "state directory required");
        let database = root.join("state.sqlite3");
        for n in [
            "state.sqlite3",
            "state.sqlite3-wal",
            "state.sqlite3-shm",
            "operator.key",
            "site-reader.key",
            "state-format.json",
            "artifacts",
            "checkpoints",
        ] {
            let p = root.join(n);
            safe_absolute(&p)?;
            if let Ok(m) = fs::metadata(&p) {
                ensure!(
                    m.is_dir() || (m.is_file() && m.nlink() == 1),
                    "linked/special state file rejected"
                );
            }
        }
        let fresh = !database.exists();
        if fresh {
            ensure!(
                create && fs::read_dir(&root)?.next().is_none(),
                "initialization requires empty dedicated directory"
            );
        }
        if !fresh {
            // Even a read-only SQLite connection can create or update WAL/SHM files.
            // An independent format marker must admit this state before any SQLite open.
            let marker: Value = serde_json::from_slice(
                &secure_read(&root.join("state-format.json"))
                    .context("state format marker missing or unsafe; use a fresh v2 directory; automatic repair is disabled")?,
            )
            .context("invalid state format marker; automatic repair is disabled")?;
            let fields = marker.as_object().context("invalid state format marker")?;
            let identity = marker["identity"].as_str().unwrap_or("");
            ensure!(
                fields.len() == 3
                    && marker["schema"] == "rust-responsibility-v2"
                    && marker["mode"] == "synthetic"
                    && identity.len() == 32
                    && identity.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
                "incompatible state format marker; use a fresh v2 directory; automatic migration is disabled"
            );
            let existing =
                Connection::open_with_flags(&database, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
            existing.busy_timeout(Duration::from_secs(15))?;
            let schema: String = existing
                .query_row("SELECT value FROM meta WHERE key='schema'", [], |r| {
                    r.get(0)
                })
                .context("unrecognized state; never migrate automatically")?;
            ensure!(
                schema == "rust-responsibility-v2",
                "incompatible state schema; use a fresh rust-responsibility-v2 directory; automatic migration is disabled"
            );
            let mode: String =
                existing.query_row("SELECT value FROM meta WHERE key='mode'", [], |r| r.get(0))?;
            ensure!(mode == "synthetic", "synthetic state required");
            let stored_identity: String =
                existing.query_row("SELECT value FROM meta WHERE key='identity'", [], |r| {
                    r.get(0)
                })?;
            ensure!(
                identity == stored_identity,
                "state marker identity mismatch"
            );
        }
        let flags = OpenFlags::SQLITE_OPEN_READ_WRITE
            | if fresh {
                OpenFlags::SQLITE_OPEN_CREATE
            } else {
                OpenFlags::empty()
            };
        let db = Connection::open_with_flags(&database, flags)?;
        db.busy_timeout(Duration::from_secs(15))?;
        db.execute_batch("PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL;")?;
        fs::set_permissions(&database, fs::Permissions::from_mode(0o600))?;
        let mut s = Self {
            root,
            db,
            identity: String::new(),
        };
        if fresh {
            s.db.execute_batch(SCHEMA)?;
            s.identity = id();
            s.tx(|s| {
                let key = format!("{}{}", id(), id());
                s.write_file("operator.key", key.as_bytes(), true)?;
                for (k, v) in [
                    ("identity", s.identity.clone()),
                    ("schema", "rust-responsibility-v2".into()),
                    ("mode", "synthetic".into()),
                    ("provenance", PROVENANCE.into()),
                    ("operator_hash", hash(key.as_bytes())),
                ] {
                    s.db.execute("INSERT INTO meta VALUES (?,?)", params![k, v])?;
                }
                s.event(
                    "initialized",
                    json!({"provenance":PROVENANCE,"implementation":"rust"}),
                )
            })?;
            // Publish only after the metadata/operator transaction has committed. If
            // initialization stops before publication, subsequent opens fail closed.
            s.publish_format_marker()?;
        } else {
            s.identity =
                s.db.query_row("SELECT value FROM meta WHERE key='identity'", [], |r| {
                    r.get(0)
                })?;
        }
        Ok(s)
    }
    fn publish_format_marker(&self) -> Result<()> {
        let marker =
            json!({"schema":"rust-responsibility-v2","mode":"synthetic","identity":self.identity});
        let data = format!("{}\n", canonical(&marker));
        let temporary = self.path(&format!("state-format.{}.tmp", id()))?;
        let result = (|| -> Result<()> {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .custom_flags(libc::O_NOFOLLOW)
                .open(&temporary)?;
            file.write_all(data.as_bytes())?;
            file.sync_all()?;
            drop(file);
            // hard_link publishes the complete file atomically and fails if the
            // destination exists. A crash before unlink leaves nlink=2, which the
            // secure reader rejects rather than treating partial initialization as valid.
            fs::hard_link(&temporary, self.path("state-format.json")?)?;
            fs::remove_file(&temporary)?;
            File::open(&self.root)?.sync_all()?;
            Ok(())
        })();
        if temporary.exists() {
            let _ = fs::remove_file(&temporary);
        }
        result
    }
    pub fn tx<T>(&self, f: impl FnOnce(&Self) -> Result<T>) -> Result<T> {
        self.db.execute_batch("BEGIN IMMEDIATE")?;
        match f(self) {
            Ok(value) => match self.db.execute_batch("COMMIT") {
                Ok(()) => Ok(value),
                Err(e) => {
                    let _ = self.db.execute_batch("ROLLBACK");
                    Err(e.into())
                }
            },
            Err(e) => {
                let _ = self.db.execute_batch("ROLLBACK");
                Err(e)
            }
        }
    }
    pub fn path(&self, relative: &str) -> Result<PathBuf> {
        let p = Path::new(relative);
        ensure!(
            !p.is_absolute() && p.components().all(|c| matches!(c, Component::Normal(_))),
            "unsafe relative path"
        );
        ensure!(!relative.is_empty(), "empty path");
        safe_absolute(&self.root.join(p))
    }
    pub fn read_file(&self, relative: &str) -> Result<Vec<u8>> {
        secure_read(&self.path(relative)?)
    }
    pub fn write_file(&self, relative: &str, data: &[u8], exclusive: bool) -> Result<String> {
        let p = self.path(relative)?;
        let parent = p.parent().unwrap();
        if !parent.exists() {
            fs::create_dir_all(parent)?;
            fs::set_permissions(parent, fs::Permissions::from_mode(0o700))?;
        }
        let destination = if exclusive {
            p.clone()
        } else {
            p.with_extension(format!("{}.tmp", id()))
        };
        let result = (|| -> Result<()> {
            let mut f = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .custom_flags(libc::O_NOFOLLOW)
                .open(&destination)?;
            f.write_all(data)?;
            f.sync_all()?;
            if !exclusive {
                self.path(relative)?;
                fs::rename(&destination, &p)?;
            }
            File::open(parent)?.sync_all()?;
            Ok(())
        })();
        if !exclusive && destination.exists() {
            let _ = fs::remove_file(&destination);
        }
        result?;
        Ok(hash(data))
    }
    pub fn rows(&self, sql: &str, p: &[&dyn ToSql]) -> Result<Vec<Value>> {
        let mut statement = self.db.prepare(sql)?;
        let names: Vec<String> = statement
            .column_names()
            .iter()
            .map(|s| s.to_string())
            .collect();
        let mut rows = statement.query(p)?;
        let mut result = Vec::new();
        while let Some(row) = rows.next()? {
            let mut object = serde_json::Map::new();
            for (i, name) in names.iter().enumerate() {
                use rusqlite::types::ValueRef;
                let v = match row.get_ref(i)? {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(n) => json!(n),
                    ValueRef::Real(n) => json!(n),
                    ValueRef::Text(s) => json!(std::str::from_utf8(s)?),
                    ValueRef::Blob(_) => bail!("unexpected blob"),
                };
                object.insert(name.clone(), v);
            }
            result.push(Value::Object(object));
        }
        Ok(result)
    }
    pub fn operator(&self, key: &str) -> Result<()> {
        let expected: String = self.db.query_row(
            "SELECT value FROM meta WHERE key='operator_hash'",
            [],
            |r| r.get(0),
        )?;
        ensure!(
            bool::from(
                hash(key.trim().as_bytes())
                    .as_bytes()
                    .ct_eq(expected.as_bytes())
            ),
            "operator capability required"
        );
        Ok(())
    }
    fn event(&self, name: &str, data: Value) -> Result<()> {
        let previous: String = self
            .db
            .query_row(
                "SELECT checksum FROM events ORDER BY seq DESC LIMIT 1",
                [],
                |r| r.get(0),
            )
            .optional()?
            .unwrap_or_else(|| "0".repeat(64));
        let body = canonical(&json!({"event":name,"data":data,"at":now()}));
        self.db.execute(
            "INSERT INTO events(body,previous,checksum) VALUES (?,?,?)",
            params![body, previous, digest(&json!([previous, body]))],
        )?;
        Ok(())
    }
    pub fn verify_events(&self) -> Result<String> {
        let mut previous = "0".repeat(64);
        for row in self.rows("SELECT * FROM events ORDER BY seq", &[])? {
            ensure!(
                row["previous"] == previous
                    && row["checksum"] == digest(&json!([previous, row["body"]])),
                "audit chain mismatch"
            );
            previous = string(&row, "checksum")?.to_owned();
        }
        Ok(previous)
    }
    pub fn thread(&self, label: &str) -> Result<String> {
        text(label)?;
        self.tx(|s| {
            let ident = id();
            s.db.execute(
                "INSERT INTO threads VALUES (?,?,?)",
                params![ident, label, now()],
            )?;
            s.event(
                "thread_created",
                json!({"thread":ident,"backend":"local_synthetic"}),
            )?;
            Ok(ident)
        })
    }
    fn known_thread(&self, thread: &str) -> Result<()> {
        ensure!(
            self.db
                .query_row("SELECT 1 FROM threads WHERE id=?", [thread], |r| r
                    .get::<_, i32>(0))
                .optional()?
                .is_some(),
            "unknown logical thread"
        );
        Ok(())
    }
    pub fn message(&self, thread: &str, key: &str, body: &str) -> Result<()> {
        text(key)?;
        text(body)?;
        ensure!(!key.starts_with("result:"), "reserved message key");
        self.tx(|s| {
            s.known_thread(thread)?;
            let old: Option<String> =
                s.db.query_row(
                    "SELECT body FROM messages WHERE thread_id=? AND key=?",
                    params![thread, key],
                    |r| r.get(0),
                )
                .optional()?;
            if let Some(old) = old {
                ensure!(old == body, "message idempotency conflict");
                return Ok(());
            }
            s.db.execute(
                "INSERT INTO messages VALUES (?,?,?)",
                params![thread, key, body],
            )?;
            s.event(
                "message",
                json!({"thread":thread,"key":key,"digest":digest(&json!(body))}),
            )
        })
    }
    pub fn history(&self, thread: &str) -> Result<Value> {
        self.known_thread(thread)?;
        Ok(json!(self.rows(
            "SELECT key,body FROM messages WHERE thread_id=? ORDER BY rowid",
            &[&thread]
        )?))
    }
    pub fn submit(
        &self,
        thread: &str,
        role: &str,
        op: &str,
        payload: Value,
        key: &str,
    ) -> Result<String> {
        text(key)?;
        validate(role, op, &payload)?;
        let d = json!({"thread":thread,"role":role,"operation":op,"payload":payload,"policy":policy_hash(),"provenance":PROVENANCE});
        let sha = digest(&d);
        self.tx(|s|{s.known_thread(thread)?;
            let old:Option<(String,String)>=s.db.query_row("SELECT id,digest FROM tasks WHERE idem=?",[key],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
            if let Some((ident,previous))=old {ensure!(sha==previous,"task idempotency conflict");s.task(&ident)?;return Ok(ident)}
            let ident=id();s.db.execute("INSERT INTO tasks(id,idem,definition,digest,status) VALUES (?,?,?,?,'awaiting_approval')",params![ident,key,canonical(&d),sha])?;
            s.event("submitted",json!({"task":ident,"digest":sha}))?;Ok(ident)})
    }
    pub fn task(&self, ident: &str) -> Result<Value> {
        let mut rows = self.rows("SELECT * FROM tasks WHERE id=?", &[&ident])?;
        ensure!(rows.len() == 1, "unknown task");
        let mut task = rows.remove(0);
        task["definition"] = serde_json::from_str(string(&task, "definition")?)?;
        ensure!(
            digest(&task["definition"]) == task["digest"],
            "task definition checksum mismatch"
        );
        Ok(task)
    }
    pub fn approve(&self, ident: &str, key: &str, ttl: f64) -> Result<()> {
        self.operator(key)?;
        ensure!(
            ttl.is_finite() && ttl > 0. && ttl <= 3600.,
            "approval TTL out of bounds"
        );
        self.tx(|s| {
            let t = s.task(ident)?;
            ensure!(
                ["awaiting_approval", "queued"].contains(&string(&t, "status")?),
                "task cannot be approved"
            );
            s.db.execute(
                "INSERT OR REPLACE INTO approvals VALUES (?,?,?,?,?)",
                params![
                    ident,
                    string(&t, "digest")?,
                    policy_hash(),
                    now() + ttl,
                    "synthetic_operator"
                ],
            )?;
            s.db.execute("UPDATE tasks SET status='queued' WHERE id=?", [ident])?;
            s.event(
                "approved",
                json!({"task":ident,"kind":"synthetic_operator","ttl":ttl}),
            )
        })
    }
    fn approval_valid(&self, task: &Value) -> Result<()> {
        let rows = self.rows(
            "SELECT * FROM approvals WHERE task_id=?",
            &[&string(task, "id")?],
        )?;
        ensure!(
            rows.len() == 1
                && rows[0]["digest"] == task["digest"]
                && rows[0]["policy"] == policy_hash()
                && rows[0]["expires"].as_f64().unwrap_or(0.) > now(),
            "missing, stale or expired approval"
        );
        Ok(())
    }
    pub fn verify_artifact(&self, task: &Value) -> Result<Value> {
        let bytes = self.read_file(string(task, "artifact")?)?;
        ensure!(
            hash(&bytes) == task["checksum"],
            "artifact checksum mismatch"
        );
        let result: Value = serde_json::from_slice(&bytes)?;
        worker::check(&result, string(&task["definition"], "role")?)?;
        Ok(result)
    }
    pub fn run(&self, ident: &str, executable: &Path) -> Result<Value> {
        self.run_with(ident, |d| {
            run_worker(executable, d, Duration::from_secs(10))
        })
    }
    fn run_with(
        &self,
        ident: &str,
        execute: impl FnOnce(&Value) -> Result<Value>,
    ) -> Result<Value> {
        let claimed=self.tx(|s|{
            let t=s.task(ident)?;if t["status"]=="succeeded" {return Ok((t,None))}
            ensure!(t["status"]=="queued","task not queued");s.approval_valid(&t)?;
            let d=&t["definition"];ensure!(d["policy"]==policy_hash(),"old policy");validate(string(d,"role")?,string(d,"operation")?,&d["payload"])?;
            let lease=id();s.db.execute("UPDATE tasks SET status='running',attempt=attempt+1,lease=?,deadline=?,error=NULL WHERE id=?",params![lease,now()+30.,ident])?;
            s.db.execute("INSERT INTO workers VALUES (?,?,?, ?,NULL)",params![lease,ident,"running",now()])?;
            s.event("worker_started",json!({"task":ident,"worker":lease,"backend":"synthetic_process","implementation":"rust"}))?;Ok((t,Some(lease)))
        })?;
        let (task, lease) = claimed;
        let Some(lease) = lease else {
            return self.verify_artifact(&task);
        };
        let d = &task["definition"];
        let outcome = (|| -> Result<Value> {
            let result = execute(d)?;
            worker::check(&result, string(d, "role")?)?;
            self.tx(|s|{
                let current=s.task(ident)?;ensure!(current["status"]=="running" && current["lease"]==lease && current["deadline"].as_f64().unwrap_or(0.)>now(),"stale worker lease");s.approval_valid(&current)?;
                let relative=format!("artifacts/{ident}.json");let sha=s.write_file(&relative,format!("{}\n",canonical(&result)).as_bytes(),false)?;
                s.db.execute("UPDATE tasks SET status='succeeded',artifact=?,checksum=?,lease=NULL,deadline=NULL WHERE id=?",params![relative,sha,ident])?;
                s.db.execute("UPDATE workers SET status='exited',finished=? WHERE id=?",params![now(),lease])?;
                s.db.execute("INSERT INTO messages VALUES (?,?,?)",params![string(d,"thread")?,format!("result:{ident}"),canonical(&result)])?;
                s.event("succeeded",json!({"task":ident,"checksum":sha}))
            })?;
            Ok(result)
        })();
        if outcome.is_err() {
            self.tx(|s|{
            s.db.execute("UPDATE tasks SET status='failed',error='worker_failed',lease=NULL,deadline=NULL WHERE id=? AND lease=?",params![ident,lease])?;
            s.db.execute("UPDATE workers SET status='failed',finished=? WHERE id=? AND status='running'",params![now(),lease])?;
            s.event("worker_failed",json!({"task":ident,"error_type":"worker_failed"}))
        })?;
        }
        outcome
    }
    pub fn revoke(&self, ident: &str, key: &str) -> Result<()> {
        self.operator(key)?;
        self.tx(|s| {
            let t = s.task(ident)?;
            ensure!(
                t["status"] != "succeeded",
                "completed evidence cannot be revoked"
            );
            s.db.execute("DELETE FROM approvals WHERE task_id=?", [ident])?;
            s.db.execute(
                "UPDATE tasks SET status='awaiting_approval' WHERE id=? AND status='queued'",
                [ident],
            )?;
            s.event("revoked", json!({"task":ident}))
        })
    }
    pub fn recover(&self, ident: &str, key: &str) -> Result<()> {
        self.operator(key)?;
        self.tx(|s| {
            let t = s.task(ident)?;
            if t["status"] == "running" {
                ensure!(
                    t["deadline"].as_f64().unwrap_or(f64::MAX) <= now(),
                    "worker lease still active"
                );
                s.db.execute(
                    "UPDATE workers SET status='interrupted',finished=? WHERE id=?",
                    params![now(), string(&t, "lease")?],
                )?;
            } else {
                ensure!(
                    t["status"] == "failed",
                    "only failed or expired tasks can recover"
                );
            }
            s.db.execute(
                "UPDATE tasks SET status='awaiting_approval',lease=NULL,deadline=NULL WHERE id=?",
                [ident],
            )?;
            s.db.execute("DELETE FROM approvals WHERE task_id=?", [ident])?;
            s.event("recovered_requires_new_approval", json!({"task":ident}))
        })
    }
    pub fn status(&self) -> Result<Value> {
        let mut tasks = Vec::new();
        for r in self.rows("SELECT id FROM tasks ORDER BY rowid", &[])? {
            tasks.push(self.task(string(&r, "id")?)?);
        }
        Ok(
            json!({"provenance":PROVENANCE,"backend":"local_synthetic","implementation":"rust","identity":self.identity,"tasks":tasks,"workers":self.rows("SELECT * FROM workers ORDER BY created",&[])?}),
        )
    }
    pub fn checkpoint(&self) -> Result<String> {
        self.tx(|s|{
        let head=s.verify_events()?;let mut tasks=Vec::new();
        for r in s.rows("SELECT id FROM tasks ORDER BY id",&[])?{let t=s.task(string(&r,"id")?)?;ensure!(t["status"]!="running","checkpoint requires no running workers");if t["status"]=="succeeded"{s.verify_artifact(&t)?;}tasks.push(t);}
        let ident=id();let content=json!({"provenance":PROVENANCE,"identity":s.identity,"policy":policy_hash(),"audit_head":head,"tasks":tasks,"threads":s.rows("SELECT * FROM threads ORDER BY id",&[])?,"messages":s.rows("SELECT * FROM messages ORDER BY rowid",&[])?});
        let relative=format!("checkpoints/{ident}.json");let sha=s.write_file(&relative,format!("{}\n",canonical(&content)).as_bytes(),true)?;
        s.db.execute("INSERT INTO checkpoints VALUES (?,?,?)",params![ident,relative,sha])?;
        s.event("checkpoint",json!({"checkpoint":ident,"checksum":sha}))?;Ok(ident)
    })
    }
    pub fn verify_checkpoint(&self, ident: &str) -> Result<Value> {
        self.tx(|s| {
            let r = s.rows("SELECT * FROM checkpoints WHERE id=?", &[&ident])?;
            ensure!(r.len() == 1, "unknown checkpoint");
            let bytes = s.read_file(string(&r[0], "path")?)?;
            ensure!(
                hash(&bytes) == r[0]["checksum"],
                "checkpoint checksum mismatch"
            );
            let content: Value = serde_json::from_slice(&bytes)?;
            ensure!(
                content["identity"] == s.identity
                    && content["policy"] == policy_hash()
                    && content["provenance"] == PROVENANCE,
                "checkpoint identity/policy mismatch"
            );
            s.verify_events()?;
            ensure!(
                !s.rows(
                    "SELECT 1 FROM events WHERE checksum=?",
                    &[&string(&content, "audit_head")?]
                )?
                .is_empty(),
                "checkpoint audit head missing"
            );
            for t in content["tasks"]
                .as_array()
                .context("checkpoint tasks missing")?
            {
                ensure!(
                    digest(&t["definition"]) == t["digest"],
                    "checkpoint task definition mismatch"
                );
                if t["status"] == "succeeded" {
                    s.verify_artifact(t)?;
                }
            }
            Ok(content)
        })
    }
    pub fn snapshot(&self) -> Result<Value> {
        self.tx(|s|{
        s.verify_events()?;let mut tasks=Vec::new();
        for t in s.status()?["tasks"].as_array().unwrap(){let result=if t["status"]=="succeeded"{s.verify_artifact(t)?}else{Value::Null};
            tasks.push(json!({"id":t["id"],"thread_id":t["definition"]["thread"],"role":t["definition"]["role"],"status":t["status"],"attempt":t["attempt"],"checksum":t["checksum"],"result":result}));}
        Ok(json!({"schema_version":2,"provenance":PROVENANCE,"mode":"synthetic","backend":"local_synthetic","read_only":true,"tasks":tasks,"integration_status":"LOCAL_BRIDGE_ONLY_NOT_SITE_CONNECTED","implementation":"rust"}))
    })
    }
    pub fn reader_key(&self) -> Result<String> {
        self.tx(|s| {
            if !s.path("site-reader.key")?.exists() {
                s.write_file(
                    "site-reader.key",
                    format!("{}{}", id(), id()).as_bytes(),
                    true,
                )?;
            }
            let key = String::from_utf8(s.read_file("site-reader.key")?)?;
            ensure!(key.len() >= 32, "invalid reader capability");
            Ok(key)
        })
    }
    pub fn demo(&self, executable: &Path) -> Result<Value> {
        let thread: Option<String> = self
            .db
            .query_row(
                "SELECT id FROM threads WHERE label='six-role-demo' ORDER BY created LIMIT 1",
                [],
                |r| r.get(0),
            )
            .optional()?;
        let thread = match thread {
            Some(t) => t,
            None => self.thread("six-role-demo")?,
        };
        self.message(
            &thread,
            "objective",
            "SYNTHETIC fixture only; no old state or real research",
        )?;
        let key = String::from_utf8(self.read_file("operator.key")?)?;
        for (role, op) in ROLES {
            let ident = self.submit(
                &thread,
                role,
                op,
                json!({"synthetic":true,"values":[1,2,3,4]}),
                &format!("demo:{role}"),
            )?;
            if ["awaiting_approval", "queued"].contains(&string(&self.task(&ident)?, "status")?) {
                self.approve(&ident, &key, 300.)?;
            }
            self.run(&ident, executable)?;
        }
        let checkpoint = self.checkpoint()?;
        self.verify_checkpoint(&checkpoint)?;
        Ok(
            json!({"provenance":PROVENANCE,"validation":"SYNTHETIC","thread":thread,"checkpoint":checkpoint,"tasks":self.status()?["tasks"].as_array().unwrap().len(),"backend":"synthetic_process","implementation":"rust","model_calls":0}),
        )
    }
}
fn string<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .with_context(|| format!("missing string field: {key}"))
}
fn run_worker(executable: &Path, job: &Value, timeout: Duration) -> Result<Value> {
    let mut child = Command::new(executable)
        .arg("worker")
        .env_clear()
        .env("LANG", "C.UTF-8")
        .current_dir(std::env::temp_dir())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let input = child
        .stdin
        .take()
        .unwrap()
        .write_all(canonical(job).as_bytes());
    if let Err(e) = input {
        let _ = child.kill();
        let _ = child.wait();
        return Err(e.into());
    }
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                ensure!(status.success(), "worker exited unsuccessfully");
                break;
            }
            Ok(None) => {}
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e.into());
            }
        }
        if start.elapsed() > timeout {
            let _ = child.kill();
            let _ = child.wait();
            bail!("worker timeout");
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    let mut bytes = Vec::new();
    child
        .stdout
        .take()
        .unwrap()
        .take(2_000_001)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 2_000_000, "worker output too large");
    Ok(serde_json::from_slice(&bytes)?)
}

#[cfg(test)]
mod tests;
