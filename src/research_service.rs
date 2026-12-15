//! Opt-in host for a separate, local synthetic research-run ledger.
pub(crate) mod directions;

use crate::{
    policy::{hash, id},
    research_audit_host::{AuditHost, AuditOptions, REVIEWS},
    research_runs,
    store::{safe_absolute, secure_read},
    workspace::{owner_valid, valid_id, write_new},
};
use anyhow::{bail, ensure, Context, Result};
use rusqlite::{params, Connection, OpenFlags};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    os::{
        fd::AsRawFd,
        unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt},
    },
    path::{Path, PathBuf},
    sync::mpsc::{self, RecvTimeoutError, SyncSender},
    thread::{self, JoinHandle},
    time::Duration,
};
use subtle::ConstantTimeEq;

pub(crate) const ENDPOINT: &str = "/v1/workspace/research/runs";
const FORMAT: &str = "alphalab-synthetic-research-runs-v1";
const CANCEL_FORMAT: &str = "alphalab-synthetic-research-runs-v2";
const DATABASE: &str = "runs.sqlite3";
const GRANT: &str = "research-agent-grant.json";
const CANCEL_GRANT: &str = "research-cancel-grant.json";
const EVIDENCE_READERS: &str = "research-evidence-readers.json";

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct AgentGrant {
    owner: String,
    token: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct EvidenceReaders {
    researcher: AgentGrant,
    reviewer: AgentGrant,
}

pub(crate) struct ResearchService {
    audit: Option<AuditHost>,
    db: Connection,
    history: Connection,
    grant: Option<AgentGrant>,
    cancel_grant: Option<AgentGrant>,
    evidence_readers: Option<EvidenceReaders>,
    wake: Option<SyncSender<()>>,
    worker: Option<JoinHandle<Result<()>>>,
    // Held for the full worker lifetime, including crash recovery and graceful shutdown.
    _directory_lock: File,
}

pub(crate) fn check_regular_files(root: &Path, names: &[&str]) -> Result<()> {
    for name in names {
        let path = safe_absolute(&root.join(name))?;
        match fs::symlink_metadata(path) {
            Ok(metadata) => ensure!(
                metadata.is_file() && metadata.nlink() == 1,
                "invalid research state file"
            ),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

fn connect(root: &Path) -> Result<Connection> {
    check_regular_files(
        root,
        &[
            DATABASE,
            "runs.sqlite3-journal",
            "runs.sqlite3-wal",
            "runs.sqlite3-shm",
            GRANT,
            CANCEL_GRANT,
            EVIDENCE_READERS,
        ],
    )?;
    let db = Connection::open_with_flags(
        root.join(DATABASE),
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    db.busy_timeout(Duration::from_secs(3))?;
    db.execute_batch("PRAGMA foreign_keys=ON")?;
    Ok(db)
}

pub(crate) fn connect_reader(root: &Path) -> Result<Connection> {
    let reader = Connection::open_with_flags(
        root.join(DATABASE),
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    reader.busy_timeout(Duration::from_secs(3))?;
    reader.execute_batch("PRAGMA query_only=ON")?;
    Ok(reader)
}

pub(crate) fn separate_path(directory: &Path, workspace: &Path) -> Result<PathBuf> {
    let root = safe_absolute(directory)?;
    let workspace = safe_absolute(workspace)?;
    ensure!(
        !root.starts_with(&workspace) && !workspace.starts_with(&root),
        "research state must be separate from workspace state"
    );
    for ancestor in root.ancestors() {
        let name = ancestor
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        ensure!(
            !["register", "formal_register", "formal-register"].contains(&name.as_str()),
            "forbidden research state path"
        );
        if ["state-format.json", "workspace-format.json"]
            .iter()
            .any(|f| ancestor.join(f).exists())
            || (ancestor != root
                && ["research-run-format.json", "audit-format.json"]
                    .iter()
                    .any(|name| ancestor.join(name).exists()))
        {
            bail!("isolated research state required");
        }
    }
    Ok(root)
}

pub(crate) fn request_object<'a, T: Deserialize<'a>>(body: &'a [u8]) -> Result<T> {
    ensure!(
        body.iter().find(|b| !b.is_ascii_whitespace()) == Some(&b'{'),
        "invalid_input"
    );
    serde_json::from_slice(body).map_err(|_| anyhow::anyhow!("invalid_input"))
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Submission {
    idempotency_key: String,
    question: String,
    fixture: String,
    budget_units: u64,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "campaign_key"
    )]
    component_campaign: Option<String>,
}

// An absent field keeps the original request digest. Explicit null cannot
// silently turn a campaign submission into an ordinary component submission.
fn campaign_key<'de, D: Deserializer<'de>>(
    value: D,
) -> std::result::Result<Option<String>, D::Error> {
    String::deserialize(value).map(Some)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Approval {
    definition_sha256: String,
    #[serde(default, deserialize_with = "explicit_attempt")]
    expected_attempt: Option<u64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Cancellation {
    definition_sha256: String,
    expected_attempt: u64,
}

fn explicit_attempt<'de, D: Deserializer<'de>>(
    value: D,
) -> std::result::Result<Option<u64>, D::Error> {
    u64::deserialize(value).map(Some)
}

pub(crate) fn lock_directory(root: &Path) -> Result<File> {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(root)?;
    let lock = File::open(root)?;
    ensure!(
        lock.metadata()?.is_dir(),
        "research state directory required"
    );
    ensure!(
        unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
        "research state already served"
    );
    Ok(lock)
}

impl ResearchService {
    #[cfg(test)]
    fn start(root: &Path, workspace_token: &str, agent_owner: Option<&str>) -> Result<Self> {
        Self::start_with_audit(root, workspace_token, agent_owner, None)
    }
    #[cfg(test)]
    pub(crate) fn start_with_audit(
        root: &Path,
        workspace_token: &str,
        agent_owner: Option<&str>,
        options: Option<AuditOptions<'_>>,
    ) -> Result<Self> {
        Self::start_with_controls(root, workspace_token, agent_owner, None, options)
    }

    pub(crate) fn start_with_controls(
        root: &Path,
        workspace_token: &str,
        agent_owner: Option<&str>,
        cancel_owner: Option<&str>,
        options: Option<AuditOptions<'_>>,
    ) -> Result<Self> {
        Self::start_with_evidence_readers(
            root,
            workspace_token,
            agent_owner,
            cancel_owner,
            options,
            false,
        )
    }

    pub(crate) fn start_with_evidence_readers(
        root: &Path,
        workspace_token: &str,
        agent_owner: Option<&str>,
        cancel_owner: Option<&str>,
        options: Option<AuditOptions<'_>>,
        evidence_readers_enabled: bool,
    ) -> Result<Self> {
        ensure!(
            agent_owner.is_none_or(owner_valid) && cancel_owner.is_none_or(owner_valid),
            "invalid research agent owner"
        );
        if evidence_readers_enabled {
            let author = agent_owner.context("evidence readers require a research agent owner")?;
            let reviewer = options
                .context("evidence readers require an audit reviewer")?
                .reviewer;
            ensure!(
                owner_valid(reviewer) && author != reviewer,
                "evidence readers require distinct research and audit principals"
            );
        }
        let lock = lock_directory(root)?;
        let marker_path = root.join("research-run-format.json");
        let fresh = !marker_path.exists();
        let gateway = hash(workspace_token.as_bytes());
        let (ident, format) = if fresh {
            ensure!(
                fs::read_dir(root)?.next().is_none(),
                "separate empty research directory required"
            );
            fs::set_permissions(root, fs::Permissions::from_mode(0o700))?;
            write_new(&root.join(DATABASE), b"")?;
            (
                id(),
                if cancel_owner.is_some() {
                    CANCEL_FORMAT
                } else {
                    FORMAT
                }
                .to_owned(),
            )
        } else {
            let marker: Value = serde_json::from_slice(&secure_read(&marker_path)?)?;
            let id = marker["id"]
                .as_str()
                .filter(|id| valid_id(id))
                .context("invalid research state identity")?;
            let format = marker["format"]
                .as_str()
                .context("invalid research format")?;
            ensure!(
                [FORMAT, CANCEL_FORMAT].contains(&format)
                    && marker == json!({"format":format,"id":id,"workspace_sha256":gateway}),
                "research state belongs to a different workspace or format"
            );
            ensure!(
                cancel_owner.is_none() || format == CANCEL_FORMAT,
                "cancellation requires a new v2 research directory; v1 is not migrated"
            );
            (id.to_owned(), format.to_owned())
        };
        let mut db = connect(root)?;
        if fresh {
            let tx = db.transaction()?;
            tx.execute_batch("CREATE TABLE research_format (format TEXT NOT NULL, id TEXT NOT NULL, workspace_sha256 TEXT NOT NULL)")?;
            tx.execute(
                "INSERT INTO research_format VALUES (?,?,?)",
                params![format, ident, gateway],
            )?;
            if format == CANCEL_FORMAT {
                tx.execute_batch(&research_runs::cancellation_schema())?;
            } else {
                tx.execute_batch(research_runs::SCHEMA)?;
            }
            tx.commit()?;
            write_new(
                &marker_path,
                &serde_json::to_vec(
                    &json!({"format":format,"id":ident,"workspace_sha256":gateway}),
                )?,
            )?;
            lock.sync_all()?;
        }
        let matches: i64 = db.query_row(
            "SELECT COUNT(*) FROM research_format WHERE format=? AND id=? AND workspace_sha256=?",
            params![format, ident, gateway],
            |r| r.get(0),
        )?;
        ensure!(matches == 1, "research database identity mismatch");
        if format == CANCEL_FORMAT {
            let exists: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_cancellations')", [], |r|r.get(0))?;
            ensure!(exists, "invalid cancellation schema");
        }
        let grant = if let Some(owner) = agent_owner {
            let path = root.join(GRANT);
            if !path.exists() {
                write_new(
                    &path,
                    &serde_json::to_vec(&json!({"owner":owner,"token":format!("{}{}",id(),id())}))?,
                )?;
                lock.sync_all()?;
            }
            let grant: AgentGrant = serde_json::from_slice(&secure_read(&path)?)?;
            ensure!(
                grant.owner == owner
                    && grant.token.len() == 64
                    && grant.token.bytes().all(|c| c.is_ascii_hexdigit())
                    && grant.token != workspace_token,
                "invalid research agent grant or owner changed"
            );
            Some(grant)
        } else {
            None
        };
        let cancel_grant = if let Some(owner) = cancel_owner {
            let path = root.join(CANCEL_GRANT);
            if !path.exists() {
                write_new(
                    &path,
                    &serde_json::to_vec(&json!({"owner":owner,"token":format!("{}{}",id(),id())}))?,
                )?;
                lock.sync_all()?;
            }
            let value: AgentGrant = serde_json::from_slice(&secure_read(&path)?)?;
            ensure!(
                value.owner == owner
                    && value.token.len() == 64
                    && value.token.bytes().all(|c| c.is_ascii_hexdigit())
                    && value.token != workspace_token
                    && grant.as_ref().is_none_or(|g| g.token != value.token),
                "invalid research cancellation grant or owner changed"
            );
            Some(value)
        } else {
            None
        };
        let history = connect_reader(root)?;
        let audit = options.map(|cfg| AuditHost::open(cfg, root)).transpose()?;
        let evidence_readers = if evidence_readers_enabled {
            let owner = agent_owner.context("missing research owner")?;
            let reviewer = options.context("missing audit reviewer")?.reviewer;
            let path = root.join(EVIDENCE_READERS);
            if !path.exists() {
                let readers = EvidenceReaders {
                    researcher: AgentGrant {
                        owner: owner.into(),
                        token: format!("{}{}", id(), id()),
                    },
                    reviewer: AgentGrant {
                        owner: reviewer.into(),
                        token: format!("{}{}", id(), id()),
                    },
                };
                write_new(&path, &serde_json::to_vec(&readers)?)?;
                lock.sync_all()?;
            }
            let raw = secure_read(&path)?;
            let metadata = fs::symlink_metadata(&path)?;
            ensure!(
                metadata.mode() & 0o777 == 0o600 && metadata.uid() == unsafe { libc::geteuid() },
                "evidence reader credentials must be private to the service host"
            );
            let value: Value = serde_json::from_slice(&raw)?;
            // Keep named objects while typed parsing below rejects duplicate or
            // unknown fields; serde structs otherwise accept positional arrays.
            ensure!(
                value["researcher"].is_object() && value["reviewer"].is_object(),
                "invalid evidence reader credential shape"
            );
            let readers: EvidenceReaders = request_object(&raw)?;
            ensure!(
                readers.researcher.owner == owner && readers.reviewer.owner == reviewer,
                "evidence reader principal binding mismatch"
            );
            // Even an inactive cancellation credential must not become a reader.
            let old_cancel = if root.join(CANCEL_GRANT).exists() {
                Some(request_object::<AgentGrant>(&secure_read(
                    &root.join(CANCEL_GRANT),
                )?)?)
            } else {
                None
            };
            for reader in [&readers.researcher, &readers.reviewer] {
                ensure!(
                    reader.token.len() == 64
                        && reader
                            .token
                            .bytes()
                            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                        && reader.token != workspace_token
                        && grant
                            .as_ref()
                            .is_none_or(|grant| grant.token != reader.token)
                        && old_cancel
                            .as_ref()
                            .is_none_or(|grant| grant.token != reader.token)
                        && audit
                            .as_ref()
                            .is_some_and(|audit| audit.principal(&reader.token).is_none()),
                    "invalid or reused evidence reader token"
                );
            }
            ensure!(
                readers.researcher.token != readers.reviewer.token,
                "evidence reader tokens must differ"
            );
            Some(readers)
        } else {
            None
        };
        research_runs::recover(&mut db)?;
        let mut worker_db = connect(root)?;
        let (wake, receiver) = mpsc::sync_channel(1);
        let worker = thread::spawn(move || -> Result<()> {
            loop {
                while research_runs::perform_next(&mut worker_db)? {}
                match receiver.recv_timeout(Duration::from_secs(1)) {
                    Ok(()) | Err(RecvTimeoutError::Timeout) => {}
                    Err(RecvTimeoutError::Disconnected) => return Ok(()),
                }
            }
        });
        Ok(Self {
            audit,
            db,
            history,
            grant,
            cancel_grant,
            evidence_readers,
            wake: Some(wake),
            worker: Some(worker),
            _directory_lock: lock,
        })
    }

    pub(crate) fn agent_owner(&self, candidate: &str) -> Option<&str> {
        self.grant
            .as_ref()
            .filter(|g| {
                bool::from(
                    hash(g.token.as_bytes())
                        .as_bytes()
                        .ct_eq(hash(candidate.as_bytes()).as_bytes()),
                )
            })
            .map(|g| g.owner.as_str())
    }

    pub(crate) fn cancellation_owner(&self, candidate: &str) -> Option<&str> {
        self.cancel_grant
            .as_ref()
            .filter(|g| {
                bool::from(
                    hash(g.token.as_bytes())
                        .as_bytes()
                        .ct_eq(hash(candidate.as_bytes()).as_bytes()),
                )
            })
            .map(|g| g.owner.as_str())
    }

    pub(crate) fn audit_principal(&self, candidate: &str) -> Option<&str> {
        self.audit.as_ref()?.principal(candidate)
    }

    pub(crate) fn evidence_reader(&self, candidate: &str) -> Option<(&str, &'static str)> {
        let readers = self.evidence_readers.as_ref()?;
        for (grant, role) in [
            (&readers.researcher, "research_reader"),
            (&readers.reviewer, "review_reader"),
        ] {
            if bool::from(
                hash(grant.token.as_bytes())
                    .as_bytes()
                    .ct_eq(hash(candidate.as_bytes()).as_bytes()),
            ) {
                return Some((grant.owner.as_str(), role));
            }
        }
        None
    }

    pub(crate) fn read_review_evidence(&self, reviewer: &str, id: &str) -> Result<Value> {
        self.audit
            .as_ref()
            .context("audit_disabled")?
            .read_assigned(reviewer, id)
    }

    pub(crate) fn review(
        &mut self,
        owner: &str,
        reviewer_grant: bool,
        method: &str,
        path: &str,
        body: &[u8],
    ) -> Result<Value> {
        ensure!(path.starts_with(REVIEWS), "not_found");
        self.audit.as_mut().context("audit_disabled")?.review(
            owner,
            reviewer_grant,
            method,
            path,
            body,
        )
    }

    pub(crate) fn request(
        &mut self,
        owner: &str,
        limited: bool,
        cancel_granted: bool,
        method: &str,
        path: &str,
        body: &[u8],
    ) -> Result<Value> {
        if path == ENDPOINT {
            ensure!(method == "POST", "method_not_allowed");
            let submission: Submission = request_object(body)?;
            return research_runs::submit(&mut self.db, owner, &serde_json::to_value(submission)?);
        }
        let subpath = path
            .strip_prefix(ENDPOINT)
            .and_then(|s| s.strip_prefix('/'))
            .context("not_found")?;
        match subpath {
            "attempt-orders" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::archived_orders::read(&self.history, owner, body);
            }
            "plan" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_planning::plan(&self.history, owner, body);
            }
            "factor-grid" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_grid::read(&self.history, owner, body);
            }
            "factor-grid-outcomes" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::grid_outcomes::read(
                    &self.history,
                    self.audit.as_ref().map(AuditHost::outcome_archive),
                    owner,
                    body,
                );
            }
            "component-study" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_component_report::read(&self.history, owner, body);
            }
            "component-campaign" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::component_campaign::read(&self.history, owner, body);
            }
            "factor-history" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_lineage::search(&self.history, owner, body);
            }
            "search" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_history::search(&self.history, owner, body);
            }
            "compare" => {
                ensure!(method == "POST", "method_not_allowed");
                return crate::research_compare::compare(&self.history, owner, body);
            }
            _ => {}
        }
        let mut parts = subpath.split('/');
        let id = parts
            .next()
            .filter(|id| valid_id(id))
            .context("not_found")?;
        match (parts.next(), parts.next()) {
            (None, None) => {
                ensure!(method == "GET", "method_not_allowed");
                ensure!(body.is_empty(), "invalid_input");
                research_runs::status(&self.db, owner, id)
            }
            (Some("reviews"), None) => {
                ensure!(method == "POST", "method_not_allowed");
                self.audit
                    .as_mut()
                    .context("audit_disabled")?
                    .assign(owner, id, body)
            }
            (Some("cancel"), None) => {
                ensure!(cancel_granted, "cancellation_not_granted");
                ensure!(method == "POST", "method_not_allowed");
                let cancel: Cancellation = request_object(body)?;
                ensure!(
                    cancel.definition_sha256.len() == 64
                        && cancel
                            .definition_sha256
                            .bytes()
                            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                        && cancel.expected_attempt <= 30,
                    "invalid_input"
                );
                research_runs::cancel(
                    &mut self.db,
                    owner,
                    id,
                    &cancel.definition_sha256,
                    cancel.expected_attempt,
                )
            }
            (Some("approve"), None) => {
                ensure!(!limited, "approval_not_granted");
                ensure!(method == "POST", "method_not_allowed");
                ensure!(
                    self.worker.as_ref().is_some_and(|w| !w.is_finished()),
                    "execution_disabled"
                );
                let approval: Approval = request_object(body)?;
                ensure!(
                    approval.definition_sha256.len() == 64
                        && approval
                            .definition_sha256
                            .bytes()
                            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
                    "invalid_input"
                );
                let run = if let Some(previous) = approval.expected_attempt {
                    research_runs::retry(
                        &mut self.db,
                        owner,
                        id,
                        &approval.definition_sha256,
                        previous,
                    )?
                } else {
                    research_runs::approve(&mut self.db, owner, id, &approval.definition_sha256)?
                };
                if let Some(wake) = &self.wake {
                    let _ = wake.try_send(());
                }
                Ok(run)
            }
            _ => bail!("not_found"),
        }
    }
}

impl Drop for ResearchService {
    fn drop(&mut self) {
        drop(self.wake.take());
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn cancellation_opt_in_never_migrates_or_opens_an_existing_v1_ledger() {
        let scratch = tempdir().unwrap();
        let root = scratch.path().join("v1");
        drop(ResearchService::start(&root, "gateway", Some("owner")).unwrap());
        let files = || -> std::collections::BTreeMap<_, _> {
            fs::read_dir(&root)
                .unwrap()
                .map(|entry| {
                    let path = entry.unwrap().path();
                    (
                        path.file_name().unwrap().to_owned(),
                        fs::read(&path).unwrap(),
                    )
                })
                .collect()
        };
        let before = files();
        let error = ResearchService::start_with_controls(
            &root,
            "gateway",
            Some("owner"),
            Some("owner"),
            None,
        )
        .err()
        .unwrap();
        assert!(error.to_string().contains("v1 is not migrated"));
        assert_eq!(files(), before);
        assert!(!root.join(CANCEL_GRANT).exists());
        drop(ResearchService::start(&root, "gateway", Some("owner")).unwrap());
    }

    #[test]
    fn cancellation_grant_is_explicit_bound_and_restart_preserves_cancelled_draft() {
        let scratch = tempdir().unwrap();
        let root = scratch.path().join("v2");
        let mut service = ResearchService::start_with_controls(
            &root,
            "gateway",
            Some("owner"),
            Some("owner"),
            None,
        )
        .unwrap();
        let marker: Value =
            serde_json::from_slice(&fs::read(root.join("research-run-format.json")).unwrap())
                .unwrap();
        assert_eq!(marker["format"], CANCEL_FORMAT);
        let grant: AgentGrant =
            serde_json::from_slice(&fs::read(root.join(CANCEL_GRANT)).unwrap()).unwrap();
        assert_eq!(
            fs::metadata(root.join(CANCEL_GRANT))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
        assert_eq!(service.cancellation_owner(&grant.token), Some("owner"));
        assert_eq!(service.agent_owner(&grant.token), None);
        assert_eq!(service.cancellation_owner("gateway"), None);
        let run=research_runs::submit(&mut service.db,"owner",&json!({"idempotency_key":"draft","question":"Cancellation fixture","fixture":"pit_ic_v1","budget_units":1})).unwrap();
        let path = format!("{ENDPOINT}/{}/cancel", run["run_id"].as_str().unwrap());
        let body = serde_json::to_vec(
            &json!({"definition_sha256":run["definition_sha256"],"expected_attempt":0}),
        )
        .unwrap();
        assert_eq!(
            service
                .request("owner", false, false, "POST", &path, &body)
                .unwrap_err()
                .to_string(),
            "cancellation_not_granted"
        );
        for raw in [
            "[]",
            "{}",
            "{\"definition_sha256\":\"a\",\"expected_attempt\":null}",
            "{\"definition_sha256\":\"a\",\"expected_attempt\":0,\"expected_attempt\":1}",
        ] {
            assert_eq!(
                service
                    .request("owner", true, true, "POST", &path, raw.as_bytes())
                    .unwrap_err()
                    .to_string(),
                "invalid_input"
            );
        }
        let cancellation = service
            .request("owner", true, true, "POST", &path, &body)
            .unwrap();
        drop(service);
        let mut disabled =
            ResearchService::start_with_controls(&root, "gateway", Some("owner"), None, None)
                .unwrap();
        assert_eq!(disabled.cancellation_owner(&grant.token), None);
        assert_eq!(
            research_runs::status(&disabled.db, "owner", run["run_id"].as_str().unwrap()).unwrap()
                ["status"],
            "cancelled"
        );
        assert!(!research_runs::perform_next(&mut disabled.db).unwrap());
        drop(disabled);
        assert!(ResearchService::start_with_controls(
            &root,
            "gateway",
            Some("owner"),
            Some("other"),
            None
        )
        .is_err());
        let mut enabled = ResearchService::start_with_controls(
            &root,
            "gateway",
            Some("owner"),
            Some("owner"),
            None,
        )
        .unwrap();
        assert_eq!(enabled.cancellation_owner(&grant.token), Some("owner"));
        assert_eq!(
            enabled
                .request("owner", true, true, "POST", &path, &body)
                .unwrap(),
            cancellation
        );
    }

    #[test]
    fn history_queries_use_a_read_only_handle_on_the_existing_ledger() {
        let scratch = tempdir().unwrap();
        let runs = scratch.path().join("runs");
        let service = ResearchService::start(&runs, "gateway", None).unwrap();
        assert!(service
            .history
            .is_readonly(rusqlite::DatabaseName::Main)
            .unwrap());
        let restricted: bool = service
            .history
            .query_row("PRAGMA query_only", [], |r| r.get(0))
            .unwrap();
        assert!(restricted);
        assert!(service
            .history
            .execute("UPDATE runs SET status='failed'", [])
            .is_err());
    }

    #[test]
    fn validates_unambiguous_submission_and_retry_envelopes() {
        assert!(request_object::<Submission>(br#"{"idempotency_key":"k","question":"q","fixture":"pit_ic_v1","fixture":"portfolio_v1","budget_units":1}"#).is_err());
        assert!(request_object::<Approval>(
            br#"{"definition_sha256":"hash","expected_attempt":null}"#
        )
        .is_err());
        assert!(request_object::<Approval>(br#"["hash",2]"#).is_err());
        assert_eq!(
            request_object::<Approval>(br#"{"definition_sha256":"hash","expected_attempt":2}"#)
                .unwrap()
                .expected_attempt,
            Some(2)
        );
    }

    #[test]
    fn rejects_overlapping_foreign_and_linked_state_before_creating_a_database() {
        let scratch = tempdir().unwrap();
        let ws = scratch.path().join("workspace");
        assert!(separate_path(&ws, &ws).is_err());
        assert!(separate_path(scratch.path(), &ws).is_err());
        assert!(separate_path(&ws.join("runs"), &ws).is_err());
        assert!(separate_path(&scratch.path().join("Register/state"), &ws).is_err());
        let state = scratch.path().join("old");
        fs::create_dir(&state).unwrap();
        let original = state.join("state.sqlite3");
        fs::write(&original, b"preserved older format").unwrap();
        assert!(ResearchService::start(&state, "gateway", None).is_err());
        assert_eq!(fs::read(&original).unwrap(), b"preserved older format");
        assert_eq!(fs::read_dir(&state).unwrap().count(), 1);
        let symlink = scratch.path().join("link");
        std::os::unix::fs::symlink(&state, &symlink).unwrap();
        assert!(separate_path(&symlink, &ws).is_err());
    }

    #[test]
    fn an_existing_grant_cannot_be_reassigned_or_used_from_another_gateway() {
        let scratch = tempdir().unwrap();
        let root = scratch.path().join("runs");
        let gateway = "local-gateway-secret";
        let service = ResearchService::start(&root, gateway, Some("alpha")).unwrap();
        let grant: AgentGrant =
            serde_json::from_slice(&fs::read(root.join(GRANT)).unwrap()).unwrap();
        assert_eq!(service.agent_owner(&grant.token), Some("alpha"));
        assert_eq!(service.agent_owner(gateway), None);
        assert!(ResearchService::start(&root, gateway, None).is_err());
        drop(service);
        let db_before = fs::read(root.join(DATABASE)).unwrap();
        assert!(ResearchService::start(&root, "different-gateway", Some("alpha")).is_err());
        assert!(ResearchService::start(&root, gateway, Some("beta")).is_err());
        assert_eq!(fs::read(root.join(DATABASE)).unwrap(), db_before);
        let disabled = ResearchService::start(&root, gateway, None).unwrap();
        assert_eq!(disabled.agent_owner(&grant.token), None);
        drop(disabled);
        let enabled = ResearchService::start(&root, gateway, Some("alpha")).unwrap();
        assert_eq!(enabled.agent_owner(&grant.token), Some("alpha"));
    }

    #[test]
    fn submission_preserves_legacy_bytes_and_rejects_ambiguous_campaigns() {
        let legacy = r#"{"idempotency_key":"fold.r1.ic_baseline","question":"Compare the fixed arms","fixture":"component_baseline_v1","budget_units":1}"#;
        let parsed: Submission = request_object(legacy.as_bytes()).unwrap();
        assert_eq!(serde_json::to_string(&parsed).unwrap(), legacy);
        for suffix in [
            r#","component_campaign":null}"#,
            r#","component_campaign":1}"#,
            r#","component_campaign":"fold","component_campaign":"other"}"#,
            r#","allocated_cpu_us":1}"#,
        ] {
            let input = format!("{}{suffix}", legacy.trim_end_matches('}'));
            assert!(request_object::<Submission>(input.as_bytes()).is_err());
        }
    }
}
