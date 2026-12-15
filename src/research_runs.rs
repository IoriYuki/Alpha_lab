//! Durable synthetic research runs. The caller owns format validation and the service lock.
use crate::{
    policy, research_component, research_fixtures, research_portfolio_study,
    research_weighted_difference,
};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};

pub(crate) const OWNER_LIMIT: u64 = 10;
const APPROVAL_TTL: u64 = 300;
const LEASE_TTL: u64 = 60;
const MAX_DOCUMENT: usize = 1_048_576;
const MAX_RUNS_PER_OWNER: u64 = 1000;
// Retention bound, distinct from paid/consumed work. Expired approvals cost no unit.
const MAX_ATTEMPTS: u64 = 30;

pub const SCHEMA: &str = r#"
CREATE TABLE runs(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL,idem TEXT NOT NULL,request_sha256 TEXT NOT NULL,
 definition TEXT NOT NULL,digest TEXT NOT NULL,limit_units INTEGER NOT NULL CHECK(limit_units BETWEEN 1 AND 10),
 status TEXT NOT NULL CHECK(status IN ('awaiting_approval','queued','running','succeeded','blocked','failed','interrupted')),
 created INTEGER NOT NULL,updated INTEGER NOT NULL,active_attempt INTEGER,lease TEXT,started INTEGER,deadline INTEGER,
 UNIQUE(owner,idem));
CREATE INDEX runs_owner ON runs(owner);
CREATE TABLE run_approvals(
 run_id TEXT NOT NULL REFERENCES runs(id),attempt INTEGER NOT NULL,retry_of INTEGER,
 document TEXT NOT NULL,sha256 TEXT NOT NULL,PRIMARY KEY(run_id,attempt),UNIQUE(run_id,retry_of));
CREATE TABLE run_attempts(
 run_id TEXT NOT NULL REFERENCES runs(id),attempt INTEGER NOT NULL,spent_units INTEGER NOT NULL CHECK(spent_units IN (0,1)),
 manifest TEXT NOT NULL,sha256 TEXT NOT NULL,result TEXT,PRIMARY KEY(run_id,attempt));
CREATE TABLE events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL REFERENCES runs(id),document TEXT NOT NULL,
 previous_sha256 TEXT,sha256 TEXT NOT NULL);
CREATE INDEX events_run ON events(run_id,seq);
CREATE TRIGGER runs_definition_immutable BEFORE UPDATE ON runs
 WHEN NEW.id!=OLD.id OR NEW.owner!=OLD.owner OR NEW.idem!=OLD.idem OR NEW.request_sha256!=OLD.request_sha256
 OR NEW.definition!=OLD.definition OR NEW.digest!=OLD.digest OR NEW.limit_units!=OLD.limit_units OR NEW.created!=OLD.created
 BEGIN SELECT RAISE(ABORT,'immutable_definition'); END;
CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'immutable_run'); END;
CREATE TRIGGER approvals_no_update BEFORE UPDATE ON run_approvals BEGIN SELECT RAISE(ABORT,'immutable_approval'); END;
CREATE TRIGGER approvals_no_delete BEFORE DELETE ON run_approvals BEGIN SELECT RAISE(ABORT,'immutable_approval'); END;
CREATE TRIGGER attempts_no_update BEFORE UPDATE ON run_attempts BEGIN SELECT RAISE(ABORT,'immutable_attempt'); END;
CREATE TRIGGER attempts_no_delete BEFORE DELETE ON run_attempts BEGIN SELECT RAISE(ABORT,'immutable_attempt'); END;
CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'immutable_event'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'immutable_event'); END;
"#;

/// Only used when creating a new cancellation-enabled v2 ledger. Never migrate v1.
pub(crate) fn cancellation_schema() -> String {
    let mut schema = SCHEMA.replace(
        "'blocked','failed','interrupted'))",
        "'blocked','failed','interrupted','cancelled'))",
    );
    schema.push_str(
        r#"
CREATE TABLE run_cancellations(
 run_id TEXT PRIMARY KEY REFERENCES runs(id),document TEXT NOT NULL,sha256 TEXT NOT NULL);
CREATE TRIGGER cancellations_no_update BEFORE UPDATE ON run_cancellations
 BEGIN SELECT RAISE(ABORT,'immutable_cancellation'); END;
CREATE TRIGGER cancellations_no_delete BEFORE DELETE ON run_cancellations
 BEGIN SELECT RAISE(ABORT,'immutable_cancellation'); END;
"#,
    );
    schema
}

fn cancellation_enabled(db: &Connection) -> Result<bool> {
    Ok(db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_cancellations')",
        [],
        |r| r.get(0),
    )?)
}

#[derive(Clone)]
struct Run {
    id: String,
    owner: String,
    definition: Value,
    digest: String,
    limit: u64,
    status: String,
    created: u64,
    updated: u64,
    active: Option<u64>,
    lease: Option<String>,
    started: Option<u64>,
    deadline: Option<u64>,
}

fn now() -> u64 {
    policy::now() as u64
}
fn identifier(value: &str, maximum: usize) -> bool {
    !value.is_empty()
        && value.len() <= maximum
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._:-".contains(&c))
}

struct StudyRegistration {
    instance_sha256: String,
    sibling_keys: Vec<String>,
}

const GRID_INSTANCE_VERSION: &str = "factor-grid-instance-v1";
const COMPONENT_INSTANCE_VERSION: &str = "ic-component-instance-v1";

fn instance_digest(version: &str, owner: &str, prefix: &str) -> Result<String> {
    // Both component keys must fit the 120-byte run key, including ".ic_baseline".
    let max_prefix = if version == COMPONENT_INSTANCE_VERSION {
        108
    } else {
        110
    };
    ensure!(identifier(prefix, max_prefix), "invalid_input");
    Ok(policy::digest(
        &json!({"version":version, "owner":owner, "study_key":prefix}),
    ))
}

pub(crate) fn grid_instance_digest(owner: &str, study_key: &str) -> Result<String> {
    instance_digest(GRID_INSTANCE_VERSION, owner, study_key)
}
pub(crate) fn component_instance_digest(owner: &str, study_key: &str) -> Result<String> {
    instance_digest(COMPONENT_INSTANCE_VERSION, owner, study_key)
}

/// The owner/idem index permits one row per declared member. The study
/// families use different digest namespaces even when the keys share a prefix.
fn study_registration(owner: &str, fixture: &str, key: &str) -> Result<Option<StudyRegistration>> {
    let grid_suffixes = research_weighted_difference::GRID_MEMBERS.map(|(_, key)| key);
    let (member, version, suffixes): (&str, &str, &[&str]) =
        if let Some(member) = research_portfolio_study::arm_name(fixture) {
            (
                member,
                "portfolio-study-instance-v1",
                &["baseline", "candidate"],
            )
        } else if let Some(member) = research_weighted_difference::grid_member(fixture) {
            (member, GRID_INSTANCE_VERSION, &grid_suffixes)
        } else if let Some(arm) = research_component::arm(fixture) {
            let suffix = match arm {
                "baseline" => "ic_baseline",
                "current" => "ic_current",
                _ => anyhow::bail!("invalid_input"),
            };
            (
                suffix,
                COMPONENT_INSTANCE_VERSION,
                &["ic_baseline", "ic_current"],
            )
        } else {
            return Ok(None);
        };
    let (prefix, suffix) = key.rsplit_once('.').context("invalid_input")?;
    ensure!(suffix == member, "invalid_input");
    Ok(Some(StudyRegistration {
        instance_sha256: instance_digest(version, owner, prefix)?,
        sibling_keys: suffixes
            .iter()
            .filter(|&&name| name != member)
            .map(|name| format!("{prefix}.{name}"))
            .collect(),
    }))
}
fn run_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn number(value: &Value, field: &str) -> Result<u64> {
    value[field].as_u64().context("integrity_failed")
}
fn document(raw: &str, sha: &str) -> Result<Value> {
    ensure!(
        raw.len() <= MAX_DOCUMENT && policy::hash(raw.as_bytes()) == sha,
        "integrity_failed"
    );
    serde_json::from_str(raw).map_err(|_| anyhow::anyhow!("integrity_failed"))
}

// The ordinary JSON decoder moves the MVO weight change by one ULP. Reuse the
// reviewer's exact decimal decoder for these new receipts only. Keep the
// existing run size and byte-hash checks, including at publication.
fn result_document(definition: &Value, raw: &str, sha: &str) -> Result<Value> {
    if definition["fixture"]
        .as_str()
        .and_then(crate::asof::portfolio::optimizer::case_id)
        .is_some()
    {
        ensure!(raw.len() <= MAX_DOCUMENT, "integrity_failed");
        crate::research_audit::document(raw, sha)
    } else {
        document(raw, sha)
    }
}

fn result_roundtrips(definition: &Value, value: &Value) -> bool {
    let raw = policy::canonical(value);
    raw.len() <= MAX_DOCUMENT
        && result_document(definition, &raw, &policy::hash(raw.as_bytes()))
            .ok()
            .as_ref()
            == Some(value)
}
fn load(db: &Connection, owner: &str, id: &str) -> Result<Run> {
    ensure!(identifier(owner, 200) && run_id(id), "not_found");
    let row = db.query_row(
        "SELECT definition,digest,limit_units,status,created,updated,active_attempt,lease,started,deadline,idem FROM runs WHERE id=? AND owner=?",
        params![id,owner], |r| Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,u64>(2)?,r.get::<_,String>(3)?,
            r.get::<_,u64>(4)?,r.get::<_,u64>(5)?,r.get::<_,Option<u64>>(6)?,r.get::<_,Option<String>>(7)?,
            r.get::<_,Option<u64>>(8)?,r.get::<_,Option<u64>>(9)?,r.get::<_,String>(10)?)))
        .optional()?.context("not_found")?;
    let definition = document(&row.0, &row.1)?;
    let fixture = definition["fixture"].as_str().context("integrity_failed")?;
    if let Some(study) = study_registration(owner, fixture, &row.10)
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?
    {
        ensure!(
            definition["execution_admission"]["study_instance_sha256"] == study.instance_sha256
                && row.2 == 1,
            "integrity_failed"
        );
    } else {
        ensure!(
            definition["execution_admission"]
                .get("study_instance_sha256")
                .is_none(),
            "integrity_failed"
        );
    }
    ensure!(
        definition["budget_units"].as_u64() == Some(row.2) && (1..=10).contains(&row.2),
        "integrity_failed"
    );
    Ok(Run {
        id: id.into(),
        owner: owner.into(),
        definition,
        digest: row.1,
        limit: row.2,
        status: row.3,
        created: row.4,
        updated: row.5,
        active: row.6,
        lease: row.7,
        started: row.8,
        deadline: row.9,
    })
}
fn approvals(db: &Connection, run: &Run) -> Result<Vec<(Value, String)>> {
    let mut statement = db.prepare("SELECT attempt,document,sha256,retry_of FROM run_approvals WHERE run_id=? ORDER BY attempt")?;
    let rows = statement
        .query_map([&run.id], |r| {
            Ok((
                r.get::<_, u64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, Option<u64>>(3)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    rows.into_iter()
        .enumerate()
        .map(|(index, (attempt, raw, sha, retry_of))| {
            let value = document(&raw, &sha)?;
            ensure!(
                attempt == index as u64 + 1
                    && value["attempt"] == attempt
                    && value["run_id"] == run.id
                    && value["owner"] == run.owner
                    && value["definition_sha256"] == run.digest
                    && value["retry_of"] == json!(retry_of)
                    && number(&value, "expires_at")?
                        == number(&value, "approved_at")? + APPROVAL_TTL,
                "integrity_failed"
            );
            Ok((value, sha))
        })
        .collect()
}
fn event(db: &Connection, run: &Run, action: &str, attempt: u64, at: u64) -> Result<()> {
    let previous: Option<String> = db
        .query_row(
            "SELECT sha256 FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1",
            [&run.id],
            |r| r.get(0),
        )
        .optional()?;
    let value = json!({"run_id":run.id,"definition_sha256":run.digest,"action":action,"attempt":attempt,"at":at});
    let sha = policy::digest(&json!({"previous":previous,"event":value}));
    db.execute(
        "INSERT INTO events(run_id,document,previous_sha256,sha256) VALUES (?,?,?,?)",
        params![run.id, policy::canonical(&value), previous, sha],
    )?;
    Ok(())
}
fn check_events(db: &Connection, run: &Run) -> Result<()> {
    let mut statement = db.prepare(
        "SELECT document,previous_sha256,sha256 FROM events WHERE run_id=? ORDER BY seq",
    )?;
    let mut rows = statement.query([&run.id])?;
    let mut previous: Option<String> = None;
    let mut count = 0;
    while let Some(row) = rows.next()? {
        let raw: String = row.get(0)?;
        ensure!(raw.len() <= MAX_DOCUMENT, "integrity_failed");
        let value: Value =
            serde_json::from_str(&raw).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
        let saved: Option<String> = row.get(1)?;
        let sha: String = row.get(2)?;
        ensure!(
            saved == previous
                && value["run_id"] == run.id
                && value["definition_sha256"] == run.digest
                && sha == policy::digest(&json!({"previous":previous,"event":value})),
            "integrity_failed"
        );
        previous = Some(sha);
        count += 1;
    }
    ensure!(count > 0, "integrity_failed");
    Ok(())
}
pub(crate) fn usage(db: &Connection, owner: &str, id: Option<&str>) -> Result<(u64, u64)> {
    let (reserved,running):(u64,u64)=db.query_row(
        "SELECT COALESCE(SUM(status='queued'),0),COALESCE(SUM(status='running'),0) FROM runs WHERE owner=? AND (? IS NULL OR id=?)",
        params![owner,id,id], |r|Ok((r.get(0)?,r.get(1)?)))?;
    let finished:u64=db.query_row(
        "SELECT COALESCE(SUM(a.spent_units),0) FROM run_attempts a JOIN runs r ON r.id=a.run_id WHERE r.owner=? AND (? IS NULL OR r.id=?)",
        params![owner,id,id],|r|r.get(0))?;
    Ok((reserved, finished + running))
}

fn cancellation_receipt(db: &Connection, run: &Run, attempts: &[Value]) -> Result<Value> {
    let row: Option<(String, String)> = if cancellation_enabled(db)? {
        db.query_row(
            "SELECT document,sha256 FROM run_cancellations WHERE run_id=?",
            [&run.id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?
    } else {
        None
    };
    let Some((raw, sha)) = row else {
        ensure!(run.status != "cancelled", "integrity_failed");
        return Ok(Value::Null);
    };
    let receipt = document(&raw, &sha)?;
    let previous = receipt["previous_status"]
        .as_str()
        .context("integrity_failed")?;
    let expected = number(&receipt, "expected_attempt")?;
    let attempt = if previous == "awaiting_approval" {
        ensure!(expected == 0 && attempts.is_empty(), "integrity_failed");
        None
    } else {
        ensure!(previous == "queued" && expected > 0, "integrity_failed");
        let last = attempts.last().context("integrity_failed")?;
        ensure!(
            last["attempt"] == expected
                && last["status"] == "cancelled"
                && last["spent_units"] == 0
                && last["started_at"].is_null()
                && last["finished_at"] == run.updated
                && last["result"].is_null()
                && last["manifest"]["error"] == "owner_cancelled",
            "integrity_failed"
        );
        Some(expected)
    };
    ensure!(
        run.status == "cancelled"
            && receipt
                == json!({
                            "schema_version":1,"scope":"synthetic_research_cancellation","run_id":run.id,
                            "owner":run.owner,"definition_sha256":run.digest,"status":"cancelled",
                            "previous_status":previous,"expected_attempt":expected,"attempt":attempt,
                "cancelled_at":run.updated,"request_accepted":true,"run_terminal":true,"execution_terminated":false,
                            "execution_state":"never_started","work_units":0,
                            "synthetic_only":true,"research_validated":false,"deployment_permitted":false
                        }),
        "integrity_failed"
    );
    Ok(json!({"receipt":receipt,"sha256":sha}))
}
pub(crate) fn read_receipt(db: &Connection, owner: &str, id: &str) -> Result<Value> {
    let run = load(db, owner, id)?;
    let approvals = approvals(db, &run)?;
    let mut statement=db.prepare("SELECT attempt,spent_units,manifest,sha256,result FROM run_attempts WHERE run_id=? ORDER BY attempt")?;
    let rows = statement
        .query_map([id], |r| {
            Ok((
                r.get::<_, u64>(0)?,
                r.get::<_, u64>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, Option<String>>(4)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut attempts = Vec::new();
    for (index, (attempt, spent, raw, sha, result_raw)) in rows.into_iter().enumerate() {
        let (approval, approval_sha) = approvals.get(index).context("integrity_failed")?;
        let manifest = document(&raw, &sha)?;
        ensure!(
            attempt == index as u64 + 1
                && manifest["attempt"] == attempt
                && manifest["run_id"] == id
                && manifest["definition_sha256"] == run.digest
                && manifest["approval_sha256"] == *approval_sha
                && manifest["approved_at"] == approval["approved_at"]
                && manifest["work_units"] == spent
                && manifest["research_validated"] == false
                && manifest["deployment_permitted"] == false,
            "integrity_failed"
        );
        let result = match result_raw {
            Some(raw) => result_document(
                &run.definition,
                &raw,
                manifest["result_sha256"]
                    .as_str()
                    .context("integrity_failed")?,
            )?,
            None => {
                ensure!(manifest["result_sha256"].is_null(), "integrity_failed");
                Value::Null
            }
        };
        attempts.push(json!({"attempt":attempt,"status":manifest["status"],"approved_at":manifest["approved_at"],
            "started_at":manifest["started_at"],"finished_at":manifest["finished_at"],"spent_units":spent,
            "result":result,"manifest":manifest,"manifest_sha256":sha}));
    }
    let cancellation = cancellation_receipt(db, &run, &attempts)?;
    let active = if let Some(attempt) = run.active {
        ensure!(
            attempt == approvals.len() as u64 && attempt == attempts.len() as u64 + 1,
            "integrity_failed"
        );
        let approval = &approvals.last().context("integrity_failed")?.0;
        ensure!(
            (run.status == "queued"
                && run.started.is_none()
                && run.lease.is_none()
                && run.deadline.is_none())
                || (run.status == "running"
                    && run.started.is_some()
                    && run.lease.is_some()
                    && run.deadline.is_some()),
            "integrity_failed"
        );
        json!({"attempt":attempt,"approved_at":approval["approved_at"],"approval_expires_at":approval["expires_at"],"started_at":run.started})
    } else {
        ensure!(
            approvals.len() == attempts.len()
                && run.started.is_none()
                && run.lease.is_none()
                && run.deadline.is_none()
                && !["queued", "running"].contains(&run.status.as_str()),
            "integrity_failed"
        );
        if let Some(last) = attempts.last() {
            ensure!(last["status"] == run.status, "integrity_failed");
        } else {
            ensure!(
                run.status == "awaiting_approval"
                    || (run.status == "cancelled" && !cancellation.is_null()),
                "integrity_failed"
            );
        }
        Value::Null
    };
    check_events(db, &run)?;
    let (reserved, spent) = usage(db, owner, Some(id))?;
    let (owner_reserved, owner_spent) = usage(db, owner, None)?;
    ensure!(
        reserved + spent <= run.limit && owner_reserved + owner_spent <= OWNER_LIMIT,
        "integrity_failed"
    );
    let latest = attempts.last().cloned().unwrap_or(Value::Null);
    let mut receipt = json!({"schema_version":1,"scope":"synthetic_research_run","run_id":id,"definition_sha256":run.digest,
        "status":run.status,"definition":run.definition,"budget":{"limit_units":run.limit,"reserved_units":reserved,"spent_units":spent},
        "owner_budget":{"limit_units":OWNER_LIMIT,"reserved_units":owner_reserved,"spent_units":owner_spent},
        "attempt_number":approvals.len(),"active_attempt":active,"attempts":attempts,
        "result":latest["result"],"manifest":latest["manifest"],"manifest_sha256":latest["manifest_sha256"],
        "error":latest["manifest"]["error"],"created_at":run.created,"updated_at":run.updated,
        "costs":{"currency":"USD","paid_api_cost":0,"work_unit":"fixed_synthetic_invocation"},
        "research_validated":false,"deployment_permitted":false});
    if !cancellation.is_null() {
        receipt["cancellation"] = cancellation;
    }
    Ok(receipt)
}

pub fn status(db: &Connection, owner: &str, id: &str) -> Result<Value> {
    let tx = db.unchecked_transaction()?;
    let value = read_receipt(&tx, owner, id)?;
    tx.commit()?;
    Ok(value)
}

fn bind_registered_study(
    db: &Connection,
    owner: &str,
    fixture: &str,
    key: &str,
    definition: &mut Value,
) -> Result<()> {
    let Some(study) = study_registration(owner, fixture, key)? else {
        return Ok(());
    };
    research_fixtures::bind_study_instance(definition, &study.instance_sha256)?;
    for sibling_key in study.sibling_keys {
        let sibling_id: Option<String> = db
            .query_row(
                "SELECT id FROM runs WHERE owner=? AND idem=?",
                params![owner, sibling_key],
                |row| row.get(0),
            )
            .optional()?;
        let Some(sibling_id) = sibling_id else {
            continue;
        };
        let sibling = load(db, owner, &sibling_id)?.definition;
        ensure!(
            sibling["execution_admission"]["study_instance_sha256"] == study.instance_sha256
                && sibling["question"] == definition["question"],
            "idempotency_conflict"
        );
        ensure!(
            sibling["code"]["manifest"]["executable"]
                == definition["code"]["manifest"]["executable"]
                && sibling["execution_admission"]["grid_plan_sha256"]
                    == definition["execution_admission"]["grid_plan_sha256"]
                && sibling["execution_admission"]["component_plan_sha256"]
                    == definition["execution_admission"]["component_plan_sha256"],
            "version_conflict"
        );
    }
    Ok(())
}

pub fn submit(db: &mut Connection, owner: &str, body: &Value) -> Result<Value> {
    // External callers cannot claim a selection's private idempotency key.
    ensure!(
        body["idempotency_key"]
            .as_str()
            .is_some_and(|key| identifier(key, 120)),
        "invalid_input"
    );
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let result = submit_in_transaction(&tx, owner, body)?;
    tx.commit()?;
    Ok(result)
}

/// Direction selections commit all their drafts together, without reserving budget.
pub(crate) fn submit_in_transaction(
    tx: &rusqlite::Transaction<'_>,
    owner: &str,
    body: &Value,
) -> Result<Value> {
    ensure!(identifier(owner, 200), "invalid_input");
    let object = body.as_object().context("invalid_input")?;
    ensure!(
        object.len() == 4 + usize::from(object.contains_key("component_campaign"))
            && ["idempotency_key", "question", "fixture", "budget_units"]
                .iter()
                .all(|k| object.contains_key(*k)),
        "invalid_input"
    );
    let key = body["idempotency_key"].as_str().context("invalid_input")?;
    let question = body["question"].as_str().context("invalid_input")?;
    let fixture = body["fixture"].as_str().context("invalid_input")?;
    let budget = body["budget_units"].as_u64().context("invalid_input")?;
    let campaign = object
        .get("component_campaign")
        .map(|value| value.as_str().context("invalid_input"))
        .transpose()?;
    ensure!(
        identifier(key.strip_prefix("direction/").unwrap_or(key), 120)
            && (1..=500).contains(&question.chars().count())
            && !question.trim().is_empty()
            && !question.chars().any(char::is_control)
            && (1..=10).contains(&budget)
            && campaign.is_none_or(
                |name| identifier(name, 100) && research_component::arm(fixture).is_some()
            )
            && research_fixtures::is_registered(fixture),
        "invalid_input"
    );
    let request_hash = policy::digest(body);
    let existing: Option<(String, String)> = tx
        .query_row(
            "SELECT id,request_sha256 FROM runs WHERE owner=? AND idem=?",
            params![owner, key],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let id = if let Some((id, hash)) = existing {
        ensure!(hash == request_hash, "idempotency_conflict");
        id
    } else {
        let count: u64 = tx.query_row("SELECT COUNT(*) FROM runs WHERE owner=?", [owner], |r| {
            r.get(0)
        })?;
        ensure!(count < MAX_RUNS_PER_OWNER, "owner_record_limit");
        let mut definition = research_fixtures::definition(question, fixture, budget)
            .map_err(|_| anyhow::anyhow!("invalid_input"))?;
        bind_registered_study(tx, owner, fixture, key, &mut definition)?;
        if let Some(campaign) = campaign {
            let grant = crate::component_campaign::allocate(tx, owner, key, campaign, &definition)?;
            research_fixtures::bind_component_campaign(&mut definition, &grant)?;
        } else {
            crate::component_campaign::check_unenrolled_slot(tx, owner, key)?;
        }
        let raw = policy::canonical(&definition);
        ensure!(
            raw.len() <= MAX_DOCUMENT && definition["budget_units"] == budget,
            "invalid_input"
        );
        let id = policy::id();
        let at = now();
        tx.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated) VALUES (?,?,?,?,?,?,?,'awaiting_approval',?,?)",
            params![id,owner,key,request_hash,raw,policy::digest(&definition),budget,at,at])?;
        event(tx, &load(tx, owner, &id)?, "submitted", 0, at)?;
        id
    };
    read_receipt(tx, owner, &id)
}

/// Reconcile the immutable predecessor receipts again before reserving or
/// spending the invocation. A damaged archive cannot fund a numerical worker.
fn check_campaign_evidence(db: &Connection, run: &Run) -> Result<()> {
    if let Some(binding) = run.definition["execution_admission"].get("component_campaign") {
        let key = binding["campaign_key"]
            .as_str()
            .context("campaign_evidence_mismatch")?;
        if let Err(error) = crate::component_campaign::check_archived(db, &run.owner, key) {
            match error.to_string().as_str() {
                "invalid_input" | "not_found" | "integrity_failed" | "idempotency_conflict" => {
                    anyhow::bail!("campaign_evidence_mismatch")
                }
                _ => return Err(error),
            }
        }
    }
    Ok(())
}

fn approve_at(
    db: &mut Connection,
    owner: &str,
    id: &str,
    sha: &str,
    expected: Option<u64>,
    at: u64,
) -> Result<Value> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let before = read_receipt(&tx, owner, id)?;
    let run = load(&tx, owner, id)?;
    ensure!(run.digest == sha, "definition_conflict");
    ensure!(run.status != "cancelled", "state_conflict");
    let count = number(&before, "attempt_number")?;
    let create = if let Some(expected) = expected {
        ensure!(expected > 0, "invalid_input");
        ensure!(
            run.definition["execution_admission"]
                .get("study_instance_sha256")
                .is_none()
                && !research_fixtures::is_single_portfolio_case(
                    run.definition["fixture"]
                        .as_str()
                        .context("integrity_failed")?
                ),
            "state_conflict"
        );
        if count > expected {
            let retry_of: Option<u64> = tx.query_row(
                "SELECT retry_of FROM run_approvals WHERE run_id=? AND attempt=?",
                params![id, expected + 1],
                |r| r.get(0),
            )?;
            ensure!(retry_of == Some(expected), "state_conflict");
            false
        } else {
            ensure!(
                count == expected && ["failed", "interrupted"].contains(&run.status.as_str()),
                "state_conflict"
            );
            true
        }
    } else {
        run.status == "awaiting_approval"
    };
    if create {
        check_campaign_evidence(&tx, &run)?;
        ensure!(
            run.definition["code"]["manifest"]["executable"]
                == research_fixtures::executable_identity()?,
            "version_conflict"
        );
        ensure!(count < MAX_ATTEMPTS, "attempt_history_limit");
        let (reserved, spent) = usage(&tx, owner, Some(id))?;
        ensure!(reserved + spent < run.limit, "run_budget_exhausted");
        let (reserved, spent) = usage(&tx, owner, None)?;
        ensure!(reserved + spent < OWNER_LIMIT, "owner_budget_exhausted");
        let attempt = count + 1;
        let approval = json!({"run_id":id,"owner":owner,"attempt":attempt,"retry_of":expected,"definition_sha256":sha,"approved_at":at,"expires_at":at+APPROVAL_TTL});
        tx.execute(
            "INSERT INTO run_approvals(run_id,attempt,retry_of,document,sha256) VALUES (?,?,?,?,?)",
            params![
                id,
                attempt,
                expected,
                policy::canonical(&approval),
                policy::digest(&approval)
            ],
        )?;
        tx.execute(
            "UPDATE runs SET status='queued',active_attempt=?,updated=? WHERE id=?",
            params![attempt, at, id],
        )?;
        event(
            &tx,
            &run,
            if expected.is_some() {
                "retry_approved"
            } else {
                "approved"
            },
            attempt,
            at,
        )?;
    }
    let result = read_receipt(&tx, owner, id)?;
    tx.commit()?;
    Ok(result)
}
pub fn approve(db: &mut Connection, owner: &str, id: &str, sha: &str) -> Result<Value> {
    approve_at(db, owner, id, sha, None, now())
}
/// The caller must explicitly name the failed/interrupted attempt being retried.
pub fn retry(
    db: &mut Connection,
    owner: &str,
    id: &str,
    sha: &str,
    expected_attempt: u64,
) -> Result<Value> {
    approve_at(db, owner, id, sha, Some(expected_attempt), now())
}

/// The host must authenticate a dedicated cancellation grant before calling.
/// Only unstarted work is cancelled; no running-process termination is attempted.
pub(crate) fn cancel(
    db: &mut Connection,
    owner: &str,
    id: &str,
    sha: &str,
    expected_attempt: u64,
) -> Result<Value> {
    ensure!(expected_attempt <= MAX_ATTEMPTS, "invalid_input");
    ensure!(cancellation_enabled(db)?, "cancellation_disabled");
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let before = read_receipt(&tx, owner, id)?;
    let run = load(&tx, owner, id)?;
    ensure!(run.digest == sha, "definition_conflict");
    let receipt = if run.status == "cancelled" {
        let saved = before["cancellation"]["receipt"].clone();
        ensure!(
            saved["expected_attempt"] == expected_attempt,
            "state_conflict"
        );
        saved
    } else {
        ensure!(
            (run.status == "awaiting_approval" && expected_attempt == 0)
                || (run.status == "queued" && run.active == Some(expected_attempt)),
            "state_conflict"
        );
        ensure!(
            run.started.is_none() && run.lease.is_none(),
            "integrity_failed"
        );
        let at = now();
        let receipt = json!({
            "schema_version":1,"scope":"synthetic_research_cancellation","run_id":id,
            "owner":owner,"definition_sha256":sha,"status":"cancelled",
            "previous_status":run.status,"expected_attempt":expected_attempt,"attempt":run.active,
            "cancelled_at":at,"request_accepted":true,"run_terminal":true,"execution_terminated":false,
            "execution_state":"never_started","work_units":0,
            "synthetic_only":true,"research_validated":false,"deployment_permitted":false
        });
        if run.status == "queued" {
            seal(
                &tx,
                &run,
                "cancelled",
                None,
                Some("owner_cancelled"),
                None,
                at,
            )?;
        } else {
            tx.execute(
                "UPDATE runs SET status='cancelled',updated=? WHERE id=? AND owner=?",
                params![at, id, owner],
            )?;
            event(&tx, &run, "cancelled", 0, at)?;
        }
        tx.execute(
            "INSERT INTO run_cancellations(run_id,document,sha256) VALUES (?,?,?)",
            params![id, policy::canonical(&receipt), policy::digest(&receipt)],
        )?;
        // Verify all linked original records before publishing the transaction.
        read_receipt(&tx, owner, id)?;
        receipt
    };
    let mut response = receipt.clone();
    response["cancellation_sha256"] = json!(policy::digest(&receipt));
    tx.commit()?;
    Ok(response)
}

fn seal(
    db: &Connection,
    run: &Run,
    state: &str,
    result: Option<Value>,
    error: Option<&str>,
    resource_usage: Option<&Value>,
    at: u64,
) -> Result<()> {
    let attempt = run.active.context("integrity_failed")?;
    let approvals = approvals(db, run)?;
    let (approval, approval_sha) = approvals.last().context("integrity_failed")?;
    let spent = u64::from(run.started.is_some());
    let raw = result.as_ref().map(policy::canonical);
    ensure!(
        raw.as_ref().is_none_or(|r| r.len() <= MAX_DOCUMENT),
        "result_too_large"
    );
    let mut manifest = json!({"schema_version":1,"scope":"synthetic_research_attempt","run_id":run.id,"attempt":attempt,
        "definition_sha256":run.digest,"approval_sha256":approval_sha,"status":state,"approved_at":approval["approved_at"],
        "started_at":run.started,"finished_at":at,"work_units":spent,"paid_api_cost_usd":0,
        "result_sha256":raw.as_ref().map(|s|policy::hash(s.as_bytes())),"error":error,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    if let Some(usage) = resource_usage {
        ensure!(run.started.is_some(), "integrity_failed");
        manifest["resource_usage"] = usage.clone();
    }
    tx_insert_attempt(db, &run.id, attempt, spent, &manifest, raw.as_deref())?;
    db.execute("UPDATE runs SET status=?,updated=?,active_attempt=NULL,lease=NULL,started=NULL,deadline=NULL WHERE id=?",params![state,at,run.id])?;
    event(db, run, state, attempt, at)?;
    Ok(())
}
fn tx_insert_attempt(
    db: &Connection,
    id: &str,
    attempt: u64,
    spent: u64,
    manifest: &Value,
    result: Option<&str>,
) -> Result<()> {
    db.execute("INSERT INTO run_attempts(run_id,attempt,spent_units,manifest,sha256,result) VALUES (?,?,?,?,?,?)",
        params![id,attempt,spent,policy::canonical(manifest),policy::digest(manifest),result])?;
    Ok(())
}
struct Claim {
    run: Run,
    lease: String,
}
fn claim(db: &mut Connection, at: u64) -> Result<Option<Claim>> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let running: u64 = tx.query_row(
        "SELECT COUNT(*) FROM runs WHERE status='running'",
        [],
        |r| r.get(0),
    )?;
    if running > 0 {
        tx.commit()?;
        return Ok(None);
    }
    let candidates = {
        let mut statement =
            tx.prepare("SELECT owner,id FROM runs WHERE status='queued' ORDER BY created,id")?;
        let result = statement
            .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        result
    };
    for (owner, id) in candidates {
        read_receipt(&tx, &owner, &id)?;
        let run = load(&tx, &owner, &id)?;
        let approvals = approvals(&tx, &run)?;
        if number(
            &approvals.last().context("integrity_failed")?.0,
            "expires_at",
        )? <= at
        {
            seal(
                &tx,
                &run,
                "failed",
                None,
                Some("approval_expired"),
                None,
                at,
            )?;
            continue;
        }
        if run.definition["code"]["manifest"]["executable"]
            != research_fixtures::executable_identity()?
        {
            // An approval names the binary that may run it. Seal before the claim
            // so an upgrade cannot consume a unit on work it cannot execute.
            seal(
                &tx,
                &run,
                "failed",
                None,
                Some("worker_build_mismatch"),
                None,
                at,
            )?;
            continue;
        }
        if let Err(error) = check_campaign_evidence(&tx, &run) {
            if error.to_string() != "campaign_evidence_mismatch" {
                return Err(error);
            }
            seal(
                &tx,
                &run,
                "failed",
                None,
                Some("campaign_evidence_mismatch"),
                None,
                at,
            )?;
            continue;
        }
        let lease = policy::id();
        tx.execute(
            "UPDATE runs SET status='running',lease=?,started=?,deadline=?,updated=? WHERE id=?",
            params![lease, at, at + LEASE_TTL, at, id],
        )?;
        let run = load(&tx, &owner, &id)?;
        event(
            &tx,
            &run,
            "started",
            run.active.context("integrity_failed")?,
            at,
        )?;
        tx.commit()?;
        return Ok(Some(Claim { run, lease }));
    }
    tx.commit()?;
    Ok(None)
}
fn finish(
    db: &mut Connection,
    claimed: &Claim,
    outcome: Result<Value>,
    resource_usage: Option<&Value>,
    at: u64,
) -> Result<bool> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let run = load(&tx, &claimed.run.owner, &claimed.run.id)?;
    if run.status != "running"
        || run.lease.as_deref() != Some(&claimed.lease)
        || run.active != claimed.run.active
    {
        tx.commit()?;
        return Ok(false);
    }
    read_receipt(&tx, &run.owner, &run.id)?;
    ensure!(run.digest == claimed.run.digest, "integrity_failed");
    let approval = approvals(&tx, &run)?;
    let worker_stop = outcome
        .as_ref()
        .err()
        .and_then(|error| error.downcast_ref::<crate::fixed_python::ComponentLimit>())
        .map(|limit| limit.error_code());
    let error = if run.deadline.unwrap_or(0) <= at {
        Some("lease_expired")
    } else if number(
        &approval.last().context("integrity_failed")?.0,
        "expires_at",
    )? <= at
    {
        Some("approval_expired")
    } else {
        None
    };
    if let Some(error) = error {
        if let Some(observed_stop) = worker_stop {
            // Keep the observed cause even when the authorization deadline
            // takes precedence in the public attempt manifest.
            event(
                &tx,
                &run,
                observed_stop,
                run.active.context("integrity_failed")?,
                at,
            )?;
        }
        seal(&tx, &run, "failed", None, Some(error), resource_usage, at)?;
    } else {
        match outcome {
            Ok(value)
                if value["deployment_permitted"]==false && value["research_validated"]==false
                && [Some("computed"),Some("blocked")].contains(&value["status"].as_str())
                // Publish only receipts whose stored JSON reads back exactly.
                && result_roundtrips(&run.definition, &value) =>
            {
                let state = if value["status"] == "computed" {
                    "succeeded"
                } else {
                    "blocked"
                };
                seal(&tx, &run, state, Some(value), None, resource_usage, at)?;
            }
            _ => seal(
                &tx,
                &run,
                "failed",
                None,
                Some(worker_stop.unwrap_or("worker_failed")),
                resource_usage,
                at,
            )?,
        }
    }
    tx.commit()?;
    Ok(true)
}
pub fn perform_next(db: &mut Connection) -> Result<bool> {
    let Some(claimed) = claim(db, now())? else {
        return Ok(false);
    };
    // The claim transaction has committed. No SQLite write lock covers computation.
    let (outcome, usage) =
        crate::attempt_usage::measure(|| research_fixtures::execute(&claimed.run.definition));
    finish(db, &claimed, outcome, Some(&usage), now())?;
    Ok(true)
}

fn recover_at(db: &mut Connection, at: u64) -> Result<()> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let active = {
        let mut statement = tx.prepare(
            "SELECT owner,id FROM runs WHERE status IN ('queued','running') ORDER BY created,id",
        )?;
        let rows = statement
            .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        rows
    };
    for (owner, id) in active {
        read_receipt(&tx, &owner, &id)?;
        let run = load(&tx, &owner, &id)?;
        if run.status == "running" {
            seal(
                &tx,
                &run,
                "interrupted",
                None,
                Some("service_restarted"),
                None,
                at,
            )?;
        } else {
            let approval = approvals(&tx, &run)?;
            if number(
                &approval.last().context("integrity_failed")?.0,
                "expires_at",
            )? <= at
            {
                seal(
                    &tx,
                    &run,
                    "failed",
                    None,
                    Some("approval_expired"),
                    None,
                    at,
                )?;
            }
        }
    }
    tx.commit()?;
    Ok(())
}
/// Call only while holding the service's exclusive lifetime lock, before workers start.
pub fn recover(db: &mut Connection) -> Result<()> {
    recover_at(db, now())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn cancellable_database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(&cancellation_schema()).unwrap();
        db
    }

    #[test]
    fn draft_cancellation_is_atomic_idempotent_and_never_creates_an_approval() {
        let mut db = cancellable_database();
        let (id, sha) = create(&mut db, "draft-cancel", 2);
        let receipt = cancel(&mut db, "owner", &id, &sha, 0).unwrap();
        assert_eq!(receipt["execution_state"], "never_started");
        assert_eq!(receipt["run_terminal"], true);
        assert_eq!(receipt["execution_terminated"], false);
        assert!(receipt["attempt"].is_null());
        let changes = db.total_changes();
        assert_eq!(receipt, cancel(&mut db, "owner", &id, &sha, 0).unwrap());
        assert_eq!(
            cancel(&mut db, "owner", &id, &sha, 1)
                .unwrap_err()
                .to_string(),
            "state_conflict"
        );
        assert_eq!(db.total_changes(), changes);
        recover(&mut db).unwrap();
        assert!(claim(&mut db, now()).unwrap().is_none());
        let run = status(&db, "owner", &id).unwrap();
        assert_eq!(run["status"], "cancelled");
        assert_eq!(run["attempt_number"], 0);
        assert_eq!(run["attempts"], json!([]));
        assert_eq!(
            run["budget"],
            json!({"limit_units":2,"reserved_units":0,"spent_units":0})
        );
        assert_eq!(
            run["cancellation"]["sha256"],
            receipt["cancellation_sha256"]
        );
        assert_eq!(
            submit(&mut db, "owner", &body("draft-cancel", 2)).unwrap(),
            run
        );
        assert!(approve(&mut db, "owner", &id, &sha).is_err());
        assert!(retry(&mut db, "owner", &id, &sha, 1).is_err());
        let history =
            crate::research_history::search(&db, "owner", br#"{"status":"cancelled"}"#).unwrap();
        assert_eq!(history["matches"], json!([]));
    }

    #[test]
    fn queued_retry_cancellation_preserves_spent_history_and_is_queryable() {
        let mut db = cancellable_database();
        let (id, sha) = create(&mut db, "queue-cancel", 3);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        let work = claim(&mut db, 101).unwrap().unwrap();
        finish(
            &mut db,
            &work,
            Err(anyhow::anyhow!("fixture failure")),
            None,
            102,
        )
        .unwrap();
        let old = status(&db, "owner", &id).unwrap()["attempts"][0].clone();
        approve_at(&mut db, "owner", &id, &sha, Some(1), 103).unwrap();
        assert_eq!(
            status(&db, "owner", &id).unwrap()["budget"]["reserved_units"],
            1
        );
        let receipt = cancel(&mut db, "owner", &id, &sha, 2).unwrap();
        assert_eq!(receipt["attempt"], 2);
        let run = status(&db, "owner", &id).unwrap();
        assert_eq!(run["attempts"][0], old);
        assert_eq!(run["attempts"][1]["spent_units"], 0);
        assert_eq!(run["attempts"][1]["status"], "cancelled");
        assert_eq!(
            run["budget"],
            json!({"limit_units":3,"reserved_units":0,"spent_units":1})
        );
        assert!(retry(&mut db, "owner", &id, &sha, 1).is_err());
        assert!(retry(&mut db, "owner", &id, &sha, 2).is_err());
        recover(&mut db).unwrap();
        assert!(claim(&mut db, now()).unwrap().is_none());
        let history =
            crate::research_history::search(&db, "owner", br#"{"status":"cancelled"}"#).unwrap();
        assert_eq!(history["matches"][0]["attempt"], 2);
        assert_eq!(
            history["matches"][0]["outcome_hint"]["error_code"],
            "owner_cancelled"
        );
        let lineage = crate::research_lineage::search(
            &db,
            "owner",
            br#"{"anchor":{"fixture":"pit_ic_v1"},"status":"cancelled"}"#,
        )
        .unwrap();
        assert_eq!(lineage["matches"][0]["attempt"], 2);
        let comparison = crate::research_compare::compare(
            &db,
            "owner",
            policy::canonical(
                &json!({"left":{"run_id":id,"attempt":1},"right":{"run_id":id,"attempt":2}}),
            )
            .as_bytes(),
        )
        .unwrap();
        assert_eq!(comparison["status"], "not_comparable");
        assert_eq!(comparison["right"]["attempt_status"], "cancelled");
    }

    #[test]
    fn cancellation_releases_reserved_owner_budget_without_erasing_consumption() {
        let mut db = cancellable_database();
        let mut first = None;
        for index in 0..10 {
            let pair = create(&mut db, &format!("reserve-{index}"), 1);
            approve_at(&mut db, "owner", &pair.0, &pair.1, None, 100).unwrap();
            if first.is_none() {
                first = Some(pair);
            }
        }
        let (extra, extra_sha) = create(&mut db, "extra", 1);
        assert!(approve_at(&mut db, "owner", &extra, &extra_sha, None, 100).is_err());
        let (id, sha) = first.unwrap();
        cancel(&mut db, "owner", &id, &sha, 1).unwrap();
        let approved = approve_at(&mut db, "owner", &extra, &extra_sha, None, 100).unwrap();
        assert_eq!(
            approved["owner_budget"],
            json!({"limit_units":10,"reserved_units":10,"spent_units":0})
        );
    }

    #[test]
    fn cancellation_rejects_running_terminal_wrong_owner_and_stale_revision() {
        let mut db = cancellable_database();
        let (id, sha) = create(&mut db, "bound", 1);
        let changes = db.total_changes();
        for (owner, digest, attempt, error) in [
            ("other", sha.as_str(), 0, "not_found"),
            ("owner", "bad", 0, "definition_conflict"),
            ("owner", sha.as_str(), 1, "state_conflict"),
        ] {
            assert_eq!(
                cancel(&mut db, owner, &id, digest, attempt)
                    .unwrap_err()
                    .to_string(),
                error
            );
        }
        assert_eq!(db.total_changes(), changes);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        let work = claim(&mut db, 101).unwrap().unwrap();
        let running = status(&db, "owner", &id).unwrap();
        assert_eq!(
            cancel(&mut db, "owner", &id, &sha, 1)
                .unwrap_err()
                .to_string(),
            "state_conflict"
        );
        assert_eq!(status(&db, "owner", &id).unwrap(), running);
        finish(&mut db, &work, Ok(computed()), None, 102).unwrap();
        let finished = status(&db, "owner", &id).unwrap();
        assert_eq!(
            cancel(&mut db, "owner", &id, &sha, 1)
                .unwrap_err()
                .to_string(),
            "state_conflict"
        );
        assert_eq!(status(&db, "owner", &id).unwrap(), finished);
        for state in ["failed", "blocked", "interrupted"] {
            let (id, sha) = create(&mut db, state, 1);
            approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
            let work = claim(&mut db, 101).unwrap().unwrap();
            match state {
                "failed" => {
                    finish(
                        &mut db,
                        &work,
                        Err(anyhow::anyhow!("fixture failure")),
                        None,
                        102,
                    )
                    .unwrap();
                }
                "blocked" => {
                    finish(&mut db,&work,Ok(json!({"status":"blocked","research_validated":false,"deployment_permitted":false})), None, 102).unwrap();
                }
                _ => recover_at(&mut db, 102).unwrap(),
            }
            let before = status(&db, "owner", &id).unwrap();
            assert_eq!(before["status"], state);
            let changes = db.total_changes();
            assert_eq!(
                cancel(&mut db, "owner", &id, &sha, 1)
                    .unwrap_err()
                    .to_string(),
                "state_conflict"
            );
            assert_eq!(db.total_changes(), changes);
            assert_eq!(status(&db, "owner", &id).unwrap(), before);
        }
    }

    #[test]
    fn cancellation_originals_are_immutable_checked_and_not_added_to_v1() {
        let mut old = database();
        let (id, sha) = create(&mut old, "old-v1", 1);
        let changes = old.total_changes();
        assert_eq!(
            cancel(&mut old, "owner", &id, &sha, 0)
                .unwrap_err()
                .to_string(),
            "cancellation_disabled"
        );
        assert_eq!(old.total_changes(), changes);
        assert!(!cancellation_enabled(&old).unwrap());
        let mut db = cancellable_database();
        let (id, sha) = create(&mut db, "immutable", 1);
        cancel(&mut db, "owner", &id, &sha, 0).unwrap();
        assert!(db
            .execute("UPDATE run_cancellations SET document='{}'", [])
            .is_err());
        assert!(db.execute("DELETE FROM run_cancellations", []).is_err());
        db.execute_batch(
            "DROP TRIGGER cancellations_no_update; UPDATE run_cancellations SET document='{}'",
        )
        .unwrap();
        assert_eq!(
            status(&db, "owner", &id).unwrap_err().to_string(),
            "integrity_failed"
        );
    }

    #[test]
    fn cancellation_and_worker_claim_have_one_atomic_winner() {
        use std::{
            sync::{Arc, Barrier},
            thread,
            time::Duration,
        };
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("race.sqlite3");
        let mut db = Connection::open(&path).unwrap();
        db.execute_batch(&cancellation_schema()).unwrap();
        let (id, sha) = create(&mut db, "claim-race", 1);
        approve(&mut db, "owner", &id, &sha).unwrap();
        let barrier = Arc::new(Barrier::new(2));
        let worker_barrier = barrier.clone();
        let worker_path = path.clone();
        let worker = thread::spawn(move || {
            let mut db = Connection::open(worker_path).unwrap();
            db.busy_timeout(Duration::from_secs(3)).unwrap();
            worker_barrier.wait();
            claim(&mut db, now()).unwrap().is_some()
        });
        db.busy_timeout(Duration::from_secs(3)).unwrap();
        barrier.wait();
        let cancellation = cancel(&mut db, "owner", &id, &sha, 1);
        let claimed = worker.join().unwrap();
        let run = status(&db, "owner", &id).unwrap();
        if claimed {
            assert_eq!(cancellation.unwrap_err().to_string(), "state_conflict");
            assert_eq!(run["status"], "running");
            assert_eq!(run["budget"]["spent_units"], 1);
        } else {
            assert_eq!(cancellation.unwrap()["execution_state"], "never_started");
            assert_eq!(run["status"], "cancelled");
            assert_eq!(run["budget"]["spent_units"], 0);
        }
    }
    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(SCHEMA).unwrap();
        db
    }
    fn body(key: &str, limit: u64) -> Value {
        json!({"idempotency_key":key,"question":"Synthetic comparison","fixture":"pit_ic_v1","budget_units":limit})
    }
    fn create(db: &mut Connection, key: &str, limit: u64) -> (String, String) {
        let r = submit(db, "owner", &body(key, limit)).unwrap();
        (
            r["run_id"].as_str().unwrap().into(),
            r["definition_sha256"].as_str().unwrap().into(),
        )
    }
    fn computed() -> Value {
        json!({"status":"computed","research_validated":false,"deployment_permitted":false})
    }

    #[test]
    fn study_registration_binds_both_arms_and_scopes_the_instance_to_its_owner() {
        let mut db = database();
        let request = |key: &str, arm: &str| {
            json!({"idempotency_key":key,"fixture":format!("portfolio_study_{arm}_v1"),
                "question":"Measure the fixed overlay after fees.","budget_units":1})
        };
        let baseline = request("batch.1.baseline", "baseline");
        let candidate = request("batch.1.candidate", "candidate");
        let first = submit(&mut db, "owner", &candidate).unwrap();
        let mut conflict = baseline.clone();
        conflict["question"] = json!("A different study.");
        assert_eq!(
            submit(&mut db, "owner", &conflict).unwrap_err().to_string(),
            "idempotency_conflict"
        );
        let second = submit(&mut db, "owner", &baseline).unwrap();
        let other = submit(&mut db, "other", &baseline).unwrap();
        let digest = |run: &Value| {
            run["definition"]["execution_admission"]["study_instance_sha256"]
                .as_str()
                .unwrap()
                .to_owned()
        };
        assert_eq!(digest(&first), digest(&second));
        assert_ne!(digest(&first), digest(&other));
        assert_eq!(submit(&mut db, "owner", &candidate).unwrap(), first);
        for key in [
            "batch.1.candidate",
            "batch",
            ".baseline",
            &format!("{}.baseline", "x".repeat(111)),
        ] {
            assert!(submit(&mut db, "other", &request(key, "baseline")).is_err());
        }
        let mut over = request("large.baseline", "baseline");
        over["budget_units"] = json!(2);
        assert!(submit(&mut db, "owner", &over).is_err());
    }

    #[test]
    fn ic_component_keys_bind_one_plan_and_fit_both_arms() {
        let mut db = database();
        let request = |key: &str, arm: &str, question: &str| {
            json!({
                "idempotency_key":format!("{key}.ic_{arm}"), "fixture":format!("component_{arm}_v1"),
                "question":question, "budget_units":1
            })
        };
        let key = "x".repeat(108);
        let baseline = request(&key, "baseline", "Compare the IC kernels.");
        let current = request(&key, "current", "Compare the IC kernels.");
        let first = submit(&mut db, "owner", &baseline).unwrap();
        assert_eq!(submit(&mut db, "owner", &baseline).unwrap(), first);
        assert_eq!(
            submit(&mut db, "owner", &request(&key, "current", "Other purpose"))
                .unwrap_err()
                .to_string(),
            "idempotency_conflict"
        );
        let second = submit(&mut db, "owner", &current).unwrap();
        let plan = &first["definition"]["execution_admission"];
        assert_eq!(
            plan["study_instance_sha256"],
            component_instance_digest("owner", &key).unwrap()
        );
        assert_eq!(
            plan["component_plan_sha256"],
            policy::digest(&plan["component_plan"])
        );
        assert_eq!(
            second["definition"]["execution_admission"]["component_plan_sha256"],
            plan["component_plan_sha256"]
        );
        assert_eq!(second["owner_budget"]["reserved_units"], 0);
        assert!(submit(
            &mut db,
            "owner",
            &request(&"x".repeat(109), "current", "Too long")
        )
        .is_err());
        let mut wrong_suffix = request("trial", "baseline", "Wrong suffix");
        wrong_suffix["idempotency_key"] = json!("trial.ic_current");
        assert!(submit(&mut db, "owner", &wrong_suffix).is_err());
    }

    #[test]
    fn interrupted_campaign_keeps_its_charge_and_blocks_only_that_arm() {
        let mut db = database();
        let request = |arm: &str, round: u64| {
            json!({
                "question":"Test interruption recovery","budget_units":1,
                "idempotency_key":format!("recovery.r{round}.ic_{arm}"),
                "fixture":format!("component_{arm}_v1"),"component_campaign":"recovery"
            })
        };
        let first = submit(&mut db, "owner", &request("baseline", 1)).unwrap();
        let id = first["run_id"].as_str().unwrap();
        let sha = first["definition_sha256"].as_str().unwrap();
        approve_at(&mut db, "owner", id, sha, None, 100).unwrap();
        claim(&mut db, 101).unwrap().unwrap();
        recover_at(&mut db, 102).unwrap();
        let interrupted = status(&db, "owner", id).unwrap();
        assert_eq!(interrupted["status"], "interrupted");
        assert_eq!(interrupted["budget"]["spent_units"], 1);
        assert!(interrupted["manifest"].get("resource_usage").is_none());
        let writes = db.total_changes();
        assert_eq!(
            submit(&mut db, "owner", &request("baseline", 2))
                .unwrap_err()
                .to_string(),
            "campaign_usage_unavailable"
        );
        assert_eq!(writes, db.total_changes());
        let other = submit(&mut db, "owner", &request("current", 1)).unwrap();
        assert_eq!(
            other["definition"]["execution_admission"]["component_campaign"]["allocated_cpu_us"],
            5_000_000
        );
    }

    #[test]
    fn concurrent_enrollment_cannot_mix_a_legacy_slot_into_a_campaign() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("runs.sqlite3");
        let db = Connection::open(&path).unwrap();
        db.execute_batch(SCHEMA).unwrap();
        let barrier = std::sync::Barrier::new(2);
        let register = |request: Value| {
            let mut conn = Connection::open(&path).unwrap();
            conn.busy_timeout(std::time::Duration::from_secs(5))
                .unwrap();
            barrier.wait();
            submit(&mut conn, "owner", &request)
        };
        let campaign = json!({"question":"Concurrent enrollment","budget_units":1,
            "fixture":"component_current_v1","idempotency_key":"race.r1.ic_current",
            "component_campaign":"race"});
        std::thread::scope(|scope| {
            let enrollment = scope.spawn(|| register(campaign));
            let plain = register(body("race.r3.ic_baseline", 1));
            let results = [enrollment.join().unwrap(), plain];
            assert_eq!(results.iter().filter(|r| r.is_ok()).count(), 1);
            assert_eq!(
                results
                    .into_iter()
                    .find_map(Result::err)
                    .unwrap()
                    .to_string(),
                "idempotency_conflict"
            );
        });
        assert_eq!(usage(&db, "owner", None).unwrap(), (0, 0));
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM runs", [], |r| r.get::<_, u64>(0))
                .unwrap(),
            1
        );
    }

    #[test]
    fn damaged_predecessor_cannot_fund_an_approved_worker() {
        for already_approved in [false, true] {
            let mut db = database();
            let request = |round| {
                json!({
                    "question":"Check the predecessor receipt","budget_units":1,
                    "idempotency_key":format!("archive.r{round}.ic_current"),
                    "fixture":"component_current_v1","component_campaign":"archive"
                })
            };
            let first = submit(&mut db, "owner", &request(1)).unwrap();
            let first_id = first["run_id"].as_str().unwrap();
            approve_at(
                &mut db,
                "owner",
                first_id,
                first["definition_sha256"].as_str().unwrap(),
                None,
                100,
            )
            .unwrap();
            assert!(claim(&mut db, 401).unwrap().is_none()); // Expired before launch.
            let second = submit(&mut db, "owner", &request(2)).unwrap();
            let id = second["run_id"].as_str().unwrap();
            let sha = second["definition_sha256"].as_str().unwrap();
            if already_approved {
                approve_at(&mut db, "owner", id, sha, None, 402).unwrap();
            }
            // Deliberately damage only this test's in-memory archive after freezing round 2.
            db.execute_batch("DROP TRIGGER attempts_no_update").unwrap();
            db.execute(
                "UPDATE run_attempts SET sha256=? WHERE run_id=?",
                params!["0".repeat(64), first_id],
            )
            .unwrap();
            if already_approved {
                let (unrelated, other_sha) = create(&mut db, "other-work", 1);
                approve_at(&mut db, "owner", &unrelated, &other_sha, None, 403).unwrap();
                let started = claim(&mut db, 404).unwrap().unwrap();
                assert_eq!(started.run.id, unrelated);
                // The unrelated run can sort first; after it finishes, drain the queue.
                finish(&mut db, &started, Ok(computed()), None, 405).unwrap();
                assert!(claim(&mut db, 406).unwrap().is_none());
                let closed = status(&db, "owner", id).unwrap();
                assert_eq!(closed["error"], "campaign_evidence_mismatch");
                assert_eq!(closed["manifest"]["work_units"], 0);
                assert!(closed["manifest"]["started_at"].is_null());
            } else {
                let error = approve_at(&mut db, "owner", id, sha, None, 403).unwrap_err();
                assert_eq!(error.to_string(), "campaign_evidence_mismatch");
                assert_eq!(
                    status(&db, "owner", id).unwrap()["status"],
                    "awaiting_approval"
                );
            }
            assert_eq!(usage(&db, "owner", Some(id)).unwrap(), (0, 0));
        }
    }

    #[test]
    fn study_never_retries_a_failed_arm_even_if_its_approval_expired_before_claim() {
        let mut db = database();
        let draft = submit(&mut db, "owner", &json!({"idempotency_key":"one.baseline",
            "question":"One predeclared attempt","fixture":"portfolio_study_baseline_v1","budget_units":1})).unwrap();
        let id = draft["run_id"].as_str().unwrap();
        let sha = draft["definition_sha256"].as_str().unwrap();
        approve_at(&mut db, "owner", id, sha, None, 100).unwrap();
        assert!(claim(&mut db, 100 + APPROVAL_TTL + 1).unwrap().is_none());
        let before = status(&db, "owner", id).unwrap();
        assert_eq!(before["status"], "failed");
        assert_eq!(before["budget"]["spent_units"], 0);
        assert_eq!(
            retry(&mut db, "owner", id, sha, 1).unwrap_err().to_string(),
            "state_conflict"
        );
        assert_eq!(status(&db, "owner", id).unwrap(), before);
    }

    #[test]
    fn factor_grid_checks_all_siblings_and_keeps_portfolio_keys_in_a_separate_namespace() {
        let mut db = database();
        let request = |fixture: &str, suffix: &str, question: &str| {
            json!({
                "idempotency_key":format!("trial.{suffix}"), "fixture":fixture,
                "question":question, "budget_units":1
            })
        };
        let members = research_weighted_difference::GRID_MEMBERS;
        let (last, suffix) = members[2];
        let first = submit(&mut db, "owner", &request(last, suffix, "Grid question")).unwrap();
        let (middle, suffix) = members[1];
        assert_eq!(
            submit(
                &mut db,
                "owner",
                &request(middle, suffix, "Different question")
            )
            .unwrap_err()
            .to_string(),
            "idempotency_conflict"
        );
        let grid = &first["definition"]["execution_admission"];
        assert_eq!(
            grid["study_instance_sha256"],
            grid_instance_digest("owner", "trial").unwrap()
        );
        for (fixture, suffix) in members {
            let row = submit(&mut db, "owner", &request(fixture, suffix, "Grid question")).unwrap();
            let frozen = &row["definition"]["execution_admission"];
            assert_eq!(
                grid["study_instance_sha256"],
                frozen["study_instance_sha256"]
            );
            assert_eq!(grid["grid_plan_sha256"], frozen["grid_plan_sha256"]);
        }
        let pair = submit(
            &mut db,
            "owner",
            &request("portfolio_study_baseline_v1", "baseline", "Pair question"),
        )
        .unwrap();
        assert_ne!(
            grid["study_instance_sha256"],
            pair["definition"]["execution_admission"]["study_instance_sha256"]
        );
        submit(
            &mut db,
            "another",
            &request("pit_ic_v1", "w12", "Legacy key"),
        )
        .unwrap();
        let (fixture, suffix) = members[0];
        assert_eq!(
            submit(
                &mut db,
                "another",
                &request(fixture, suffix, "Grid question")
            )
            .unwrap_err()
            .to_string(),
            "idempotency_conflict"
        );
    }

    #[test]
    fn concurrent_opposite_arms_cannot_register_conflicting_study_questions() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("pair.sqlite3");
        let db = Connection::open(&path).unwrap();
        db.execute_batch(SCHEMA).unwrap();
        let barrier = std::sync::Barrier::new(2);
        let register = |arm: &str| {
            let mut conn = Connection::open(&path).unwrap();
            conn.busy_timeout(std::time::Duration::from_secs(5))
                .unwrap();
            let request = json!({"idempotency_key":format!("one.{arm}"),
                "question":format!("Question for {arm}"),"fixture":format!("portfolio_study_{arm}_v1"),
                "budget_units":1});
            barrier.wait();
            submit(&mut conn, "owner", &request)
        };
        std::thread::scope(|scope| {
            let baseline = scope.spawn(|| register("baseline"));
            let candidate = register("candidate");
            let attempts = [baseline.join().unwrap(), candidate];
            assert_eq!(attempts.iter().filter(|r| r.is_ok()).count(), 1);
            assert_eq!(
                attempts
                    .into_iter()
                    .find_map(Result::err)
                    .unwrap()
                    .to_string(),
                "idempotency_conflict"
            );
        });
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM runs", [], |row| row.get::<_, u32>(0))
                .unwrap(),
            1
        );
    }

    #[test]
    fn definitions_idempotency_and_ownership() {
        let mut db = database();
        let (id, sha) = create(&mut db, "same", 2);
        assert_eq!(
            submit(&mut db, "owner", &body("same", 2)).unwrap()["run_id"],
            id
        );
        assert!(submit(&mut db, "owner", &body("same", 1))
            .unwrap_err()
            .to_string()
            .contains("idempotency_conflict"));
        assert!(status(&db, "other", &id).is_err());
        assert!(approve(&mut db, "other", &id, &sha).is_err());
        assert!(approve(&mut db, "owner", &id, &"0".repeat(64)).is_err());
        assert!(db
            .execute("UPDATE runs SET definition='{}' WHERE id=?", [&id])
            .is_err());
    }
    #[test]
    fn reservation_claim_finish_and_repeated_approval_charge_once() {
        let mut db = database();
        let (id, sha) = create(&mut db, "budget", 2);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        approve_at(&mut db, "owner", &id, &sha, None, 101).unwrap();
        assert_eq!(
            status(&db, "owner", &id).unwrap()["budget"],
            json!({"limit_units":2,"reserved_units":1,"spent_units":0})
        );
        let claimed = claim(&mut db, 102).unwrap().unwrap();
        assert!(db.is_autocommit());
        assert!(claim(&mut db, 103).unwrap().is_none());
        finish(&mut db, &claimed, Ok(computed()), None, 104).unwrap();
        let done = approve_at(&mut db, "owner", &id, &sha, None, 105).unwrap();
        assert_eq!(done["status"], "succeeded");
        assert_eq!(done["attempts"].as_array().unwrap().len(), 1);
        assert_eq!(
            done["budget"],
            json!({"limit_units":2,"reserved_units":0,"spent_units":1})
        );
        assert!(!finish(&mut db, &claimed, Ok(computed()), None, 106).unwrap());
        assert!(db
            .execute("UPDATE run_attempts SET result='{}'", [])
            .is_err());
    }
    #[test]
    fn owner_cap_reserves_across_runs_and_isolates_other_owners() {
        let mut db = database();
        for index in 0..10 {
            let (id, sha) = create(&mut db, &index.to_string(), 1);
            approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        }
        let (id, sha) = create(&mut db, "overflow", 1);
        assert!(approve_at(&mut db, "owner", &id, &sha, None, 100)
            .unwrap_err()
            .to_string()
            .contains("owner_budget_exhausted"));
        let other = submit(&mut db, "other", &body("other", 1)).unwrap();
        assert!(approve_at(
            &mut db,
            "other",
            other["run_id"].as_str().unwrap(),
            other["definition_sha256"].as_str().unwrap(),
            None,
            100
        )
        .is_ok());
    }
    #[test]
    fn valid_queue_survives_restart_expired_queue_retains_unspent_failure() {
        let mut db = database();
        let (id, sha) = create(&mut db, "queue", 1);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        recover_at(&mut db, 200).unwrap();
        assert_eq!(status(&db, "owner", &id).unwrap()["status"], "queued");
        recover_at(&mut db, 400).unwrap();
        let expired = status(&db, "owner", &id).unwrap();
        assert_eq!(expired["error"], "approval_expired");
        assert!(expired["manifest"].get("resource_usage").is_none());
        assert_eq!(expired["budget"]["spent_units"], 0);
        assert_eq!(expired["budget"]["reserved_units"], 0);
        assert_eq!(
            approve_at(&mut db, "owner", &id, &sha, None, 401).unwrap()["attempt_number"],
            1
        );
        approve_at(&mut db, "owner", &id, &sha, Some(1), 402).unwrap();
        assert_eq!(status(&db, "owner", &id).unwrap()["attempt_number"], 2);
    }
    #[test]
    fn interrupted_work_requires_explicit_retry_and_stale_result_cannot_overwrite() {
        let mut db = database();
        let (id, sha) = create(&mut db, "restart", 2);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        let old = claim(&mut db, 101).unwrap().unwrap();
        recover_at(&mut db, 102).unwrap();
        let interrupted = status(&db, "owner", &id).unwrap();
        assert_eq!(interrupted["status"], "interrupted");
        assert_eq!(interrupted["budget"]["spent_units"], 1);
        assert!(interrupted["manifest"].get("resource_usage").is_none());
        assert_eq!(
            approve_at(&mut db, "owner", &id, &sha, None, 103).unwrap()["attempt_number"],
            1
        );
        approve_at(&mut db, "owner", &id, &sha, Some(1), 104).unwrap();
        assert_eq!(
            approve_at(&mut db, "owner", &id, &sha, Some(1), 105).unwrap()["attempt_number"],
            2
        );
        let current = claim(&mut db, 106).unwrap().unwrap();
        let (outcome, stale_usage) = crate::attempt_usage::measure(computed);
        assert!(!finish(&mut db, &old, Ok(outcome), Some(&stale_usage), 107).unwrap());
        let (failure, usage) =
            crate::attempt_usage::measure(|| Err(anyhow::anyhow!("private internal detail")));
        finish(&mut db, &current, failure, Some(&usage), 108).unwrap();
        let failed = status(&db, "owner", &id).unwrap();
        assert_eq!(failed["error"], "worker_failed");
        assert_eq!(failed["manifest"]["resource_usage"], usage);
        assert!(!failed.to_string().contains("private internal detail"));
        assert_eq!(
            approve_at(&mut db, "owner", &id, &sha, Some(1), 109).unwrap()["attempt_number"],
            2
        );
        assert!(approve_at(&mut db, "owner", &id, &sha, Some(2), 110)
            .unwrap_err()
            .to_string()
            .contains("run_budget_exhausted"));
        assert_eq!(failed["attempts"][0], interrupted["attempts"][0]);
    }
    #[test]
    fn finished_work_keeps_its_observations_when_the_lease_expires() {
        let mut db = database();
        let (id, sha) = create(&mut db, "late-measurement", 1);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        let claimed = claim(&mut db, 101).unwrap().unwrap();
        let (result, usage) = crate::attempt_usage::measure(computed);
        finish(&mut db, &claimed, Ok(result), Some(&usage), 101 + LEASE_TTL).unwrap();
        let run = status(&db, "owner", &id).unwrap();
        assert_eq!(run["status"], "failed");
        assert_eq!(run["error"], "lease_expired");
        assert!(run["result"].is_null());
        assert_eq!(run["manifest"]["resource_usage"], usage);
        assert_eq!(run["manifest_sha256"], policy::digest(&run["manifest"]));
        assert_eq!(run["budget"]["spent_units"], 1);
    }

    #[test]
    fn expired_component_attempt_preserves_observed_stop_in_the_event_chain() {
        let mut db = database();
        let request = json!({"question":"Check the elapsed budget.",
            "fixture":"component_current_v1","budget_units":1,
            "idempotency_key":"expired.ic_current"});
        let draft = submit(&mut db, "owner", &request).unwrap();
        let id = draft["run_id"].as_str().unwrap();
        let sha = draft["definition_sha256"].as_str().unwrap();
        approve_at(&mut db, "owner", id, sha, None, 100).unwrap();
        let work = claim(&mut db, 399).unwrap().unwrap();
        let stopped = Err(crate::fixed_python::ComponentLimit::Wall.into());
        finish(&mut db, &work, stopped, None, 401).unwrap();
        let run = status(&db, "owner", id).unwrap();
        assert_eq!(run["error"], "approval_expired");
        assert_eq!(run["budget"]["spent_units"], 1);
        assert!(run["result"].is_null());
        let actions: Vec<String> = db.prepare(
            "SELECT json_extract(document,'$.action') FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 2",
        ).unwrap().query_map([id], |row| row.get(0)).unwrap()
            .collect::<rusqlite::Result<_>>().unwrap();
        assert_eq!(actions, ["failed", "component_wall_limit"]);
    }

    #[test]
    fn blocked_is_terminal_and_corrupted_artifact_is_rejected() {
        let mut db = database();
        let (id, sha) = create(&mut db, "blocked", 2);
        approve_at(&mut db, "owner", &id, &sha, None, 100).unwrap();
        let claimed = claim(&mut db, 101).unwrap().unwrap();
        let result =
            json!({"status":"blocked","research_validated":false,"deployment_permitted":false});
        finish(&mut db, &claimed, Ok(result), None, 102).unwrap();
        let receipt = approve_at(&mut db, "owner", &id, &sha, None, 103).unwrap();
        assert_eq!(receipt["status"], "blocked");
        assert_eq!(receipt["budget"]["spent_units"], 1);
        assert!(approve_at(&mut db, "owner", &id, &sha, Some(1), 104).is_err());
        db.execute_batch("DROP TRIGGER attempts_no_update; UPDATE run_attempts SET result='{}';")
            .unwrap();
        assert!(status(&db, "owner", &id)
            .unwrap_err()
            .to_string()
            .contains("integrity_failed"));
    }
    #[test]
    fn record_cap_does_not_break_existing_idempotency() {
        let mut db = database();
        let (id, _) = create(&mut db, "first", 1);
        for index in 1..MAX_RUNS_PER_OWNER {
            db.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated) SELECT ?,owner,?,request_sha256,definition,digest,limit_units,status,created,updated FROM runs WHERE id=?",
                params![policy::id(),format!("seed-{index}"),id]).unwrap();
        }
        assert_eq!(
            submit(&mut db, "owner", &body("first", 1)).unwrap()["run_id"],
            id
        );
        assert!(submit(&mut db, "owner", &body("new", 1))
            .unwrap_err()
            .to_string()
            .contains("owner_record_limit"));
        assert!(submit(&mut db, "other", &body("new", 1)).is_ok());
    }
    #[test]
    fn uncharged_expirations_have_a_separate_retention_limit() {
        let mut db = database();
        let (id, sha) = create(&mut db, "expirations", 1);
        for previous in 0..MAX_ATTEMPTS {
            let at = 100 + previous * 400;
            approve_at(
                &mut db,
                "owner",
                &id,
                &sha,
                if previous == 0 { None } else { Some(previous) },
                at,
            )
            .unwrap();
            recover_at(&mut db, at + APPROVAL_TTL).unwrap();
        }
        let value = status(&db, "owner", &id).unwrap();
        assert_eq!(value["attempts"].as_array().unwrap().len(), 30);
        assert_eq!(value["budget"]["spent_units"], 0);
        assert!(approve_at(&mut db, "owner", &id, &sha, Some(30), 20000)
            .unwrap_err()
            .to_string()
            .contains("attempt_history_limit"));
        assert_eq!(
            approve_at(&mut db, "owner", &id, &sha, Some(29), 20000).unwrap()["attempt_number"],
            30
        );
    }
}
