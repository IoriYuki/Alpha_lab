//! Bind the opt-in audit ledger to its source ledger and a separate reviewer credential.
use crate::{
    policy::{hash, id},
    research_audit,
    research_service::{check_regular_files, connect_reader, lock_directory, request_object},
    store::secure_read,
    workspace::{owner_valid, valid_id, write_new},
};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OpenFlags};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{fs, fs::File, path::Path, time::Duration};
use subtle::ConstantTimeEq;

pub(crate) const REVIEWS: &str = "/v1/workspace/research/reviews";
const FORMAT: &str = "alphalab-synthetic-audit-v1";
const DATABASE: &str = "audit.sqlite3";
const MARKER: &str = "audit-format.json";
const GRANT: &str = "auditor-grant.json";

#[derive(Clone, Copy)]
pub struct AuditOptions<'a> {
    pub directory: &'a Path,
    pub reviewer: &'a str,
    pub read_only: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Grant {
    principal: String,
    token: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Assignment {
    reviewer_principal: String,
    attempt: u64,
    definition_sha256: String,
    manifest_sha256: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Version {
    definition_sha256: String,
    manifest_sha256: String,
}

pub(crate) struct AuditHost {
    ledger: Connection,
    outcome_archive: Connection,
    source: Connection,
    grant: Grant,
    read_only: bool,
    _lock: File,
}

impl AuditHost {
    pub(crate) fn open(options: AuditOptions<'_>, run_root: &Path) -> Result<Self> {
        let root = options.directory;
        ensure!(owner_valid(options.reviewer), "invalid audit reviewer");
        ensure!(
            !options.read_only || root.is_dir(),
            "existing audit archive required"
        );
        let lock = lock_directory(root)?;
        let marker = root.join(MARKER);
        let fresh = !marker.exists();
        let source_digest = hash(&secure_read(&run_root.join("research-run-format.json"))?);
        let source = connect_reader(run_root)?;
        check_regular_files(
            root,
            &[
                DATABASE,
                "audit.sqlite3-wal",
                "audit.sqlite3-shm",
                "audit.sqlite3-journal",
                MARKER,
                GRANT,
            ],
        )?;
        if fresh {
            ensure!(
                !options.read_only && fs::read_dir(root)?.next().is_none(),
                "empty separate audit directory required"
            );
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(root, fs::Permissions::from_mode(0o700))?;
        }

        let grant = if fresh {
            Grant {
                principal: options.reviewer.to_owned(),
                token: format!("{}{}", id(), id()),
            }
        } else {
            serde_json::from_slice(&secure_read(&root.join(GRANT))?)?
        };
        ensure!(
            grant.principal == options.reviewer
                && grant.token.len() == 64
                && grant
                    .token
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
            "audit reviewer binding mismatch"
        );
        let metadata = json!({"format":FORMAT, "source_marker_sha256":source_digest, "reviewer":grant.principal,
            "grant_sha256":hash(grant.token.as_bytes())});
        if fresh {
            write_new(&root.join(DATABASE), b"")?;
        } else {
            let seen: Value = serde_json::from_slice(&secure_read(&marker)?)?;
            ensure!(
                seen == metadata,
                "audit archive belongs to another source or reviewer"
            );
        }
        let mode = if options.read_only {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        } else {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        };
        let mut ledger = Connection::open_with_flags(
            root.join(DATABASE),
            mode | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        ledger.busy_timeout(Duration::from_secs(3))?;
        ledger.execute_batch("PRAGMA foreign_keys=ON")?;
        if fresh {
            let tx = ledger.transaction()?;
            tx.execute_batch("CREATE TABLE audit_identity(binding TEXT NOT NULL UNIQUE);")?;
            tx.execute(
                "INSERT INTO audit_identity VALUES (?)",
                params![metadata.to_string()],
            )?;
            tx.execute_batch(research_audit::SCHEMA)?;
            tx.commit()?;
            write_new(&root.join(GRANT), &serde_json::to_vec(&grant)?)?;
            write_new(&marker, &serde_json::to_vec(&metadata)?)?;
            lock.sync_all()?;
        }
        let seen: String =
            ledger.query_row("SELECT binding FROM audit_identity", [], |r| r.get(0))?;
        ensure!(
            seen == metadata.to_string(),
            "audit database identity mismatch"
        );
        let outcome_archive = Connection::open_with_flags(
            root.join(DATABASE),
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        outcome_archive.busy_timeout(Duration::from_secs(3))?;
        outcome_archive.execute_batch("PRAGMA query_only=ON")?;
        let archive_binding: String =
            outcome_archive.query_row("SELECT binding FROM audit_identity", [], |r| r.get(0))?;
        ensure!(archive_binding == seen, "audit database identity mismatch");
        Ok(Self {
            ledger,
            outcome_archive,
            source,
            grant,
            read_only: options.read_only,
            _lock: lock,
        })
    }

    pub(crate) fn outcome_archive(&self) -> (&Connection, &str) {
        (&self.outcome_archive, &self.grant.principal)
    }

    pub(crate) fn principal(&self, token: &str) -> Option<&str> {
        bool::from(
            hash(self.grant.token.as_bytes())
                .as_bytes()
                .ct_eq(hash(token.as_bytes()).as_bytes()),
        )
        .then_some(self.grant.principal.as_str())
    }

    pub(crate) fn assign(&mut self, author: &str, run_id: &str, body: &[u8]) -> Result<Value> {
        ensure!(!self.read_only, "audit_read_only");
        let input: Assignment = request_object(body)?;
        research_audit::assign(
            &mut self.ledger,
            &self.source,
            author,
            run_id,
            &serde_json::to_value(input)?,
            &self.grant.principal,
        )
    }

    /// A separate evidence credential can only read an archive assigned to this reviewer.
    pub(crate) fn read_assigned(&self, reviewer: &str, review_id: &str) -> Result<Value> {
        ensure!(reviewer == self.grant.principal, "not_found");
        let receipt = research_audit::read(&self.ledger, &self.source, reviewer, review_id)?;
        ensure!(receipt["reviewer_principal"] == reviewer, "not_found");
        Ok(receipt)
    }

    pub(crate) fn review(
        &mut self,
        principal: &str,
        reviewer_grant: bool,
        method: &str,
        path: &str,
        body: &[u8],
    ) -> Result<Value> {
        ensure!(
            reviewer_grant || principal != self.grant.principal,
            "reviewer_forbidden"
        );
        let tail = path
            .strip_prefix(REVIEWS)
            .and_then(|p| p.strip_prefix('/'))
            .context("not_found")?;
        let (review_id, action) = tail
            .split_once('/')
            .map_or((tail, None), |(id, a)| (id, Some(a)));
        ensure!(valid_id(review_id), "not_found");
        match action {
            None => {
                ensure!(method == "GET", "method_not_allowed");
                ensure!(body.is_empty(), "invalid_input");
                research_audit::read(&self.ledger, &self.source, principal, review_id)
            }
            Some("verify") => {
                ensure!(reviewer_grant, "reviewer_forbidden");
                ensure!(!self.read_only, "audit_read_only");
                ensure!(method == "POST", "method_not_allowed");
                let version: Version = request_object(body)?;
                research_audit::verify(
                    &mut self.ledger,
                    &self.source,
                    principal,
                    review_id,
                    &serde_json::to_value(version)?,
                )
            }
            _ => anyhow::bail!("not_found"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::research_service::ResearchService;

    #[test]
    fn archive_binds_original_store_reviewer_and_sqlite_access_mode() {
        let tmp = tempfile::tempdir().unwrap();
        let runs = tmp.path().join("runs");
        let other_runs = tmp.path().join("other-runs");
        for root in [&runs, &other_runs] {
            drop(ResearchService::start_with_audit(root, "gateway", None, None).unwrap());
        }
        let path = tmp.path().join("audit");
        let options = AuditOptions {
            directory: &path,
            reviewer: "reviewer",
            read_only: false,
        };
        let host = AuditHost::open(options, &runs).unwrap();
        fn check_archive(host: &AuditHost) {
            let (reader, reviewer) = host.outcome_archive();
            assert_eq!(reviewer, "reviewer");
            assert!(reader.is_readonly(rusqlite::DatabaseName::Main).unwrap());
            assert_eq!(
                reader
                    .query_row("PRAGMA query_only", [], |r| r.get::<_, u8>(0))
                    .unwrap(),
                1
            );
            assert!(reader.execute_batch("CREATE TABLE denied(value)").is_err());
        }
        check_archive(&host);
        assert!(host
            .source
            .is_readonly(rusqlite::DatabaseName::Main)
            .unwrap());
        assert!(host
            .source
            .execute_batch("CREATE TABLE denied(value)")
            .is_err());
        assert!(AuditHost::open(options, &runs).is_err());
        drop(host);
        assert!(AuditHost::open(options, &other_runs).is_err());
        assert!(AuditHost::open(
            AuditOptions {
                reviewer: "another",
                ..options
            },
            &runs
        )
        .is_err());
        let archived = AuditHost::open(
            AuditOptions {
                read_only: true,
                ..options
            },
            &runs,
        )
        .unwrap();
        check_archive(&archived);
        assert!(archived
            .ledger
            .is_readonly(rusqlite::DatabaseName::Main)
            .unwrap());
        assert!(archived
            .ledger
            .execute_batch("CREATE TABLE denied(value)")
            .is_err());
    }
}
