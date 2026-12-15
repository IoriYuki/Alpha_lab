//! Immutable independent audit assignments, separate from the original run database.
//! The host owns state-format validation, authentication/grants and the service lock.
use crate::{policy, research_audit_metrics, research_runs, research_weighted_difference};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub const POLICY_VERSION: &str = "independent-audit-v1";
const MAX_SOURCE_BYTES: usize = 512 * 1024;
const MAX_DOCUMENT: usize = 2 * 1024 * 1024;
pub const SCHEMA: &str = r#"
CREATE TABLE reviews(
 id TEXT PRIMARY KEY, author TEXT NOT NULL, reviewer TEXT NOT NULL,
 run_id TEXT NOT NULL, attempt INTEGER NOT NULL CHECK(attempt BETWEEN 1 AND 30),
 document TEXT NOT NULL,sha256 TEXT NOT NULL,
 CHECK(author != reviewer), UNIQUE(author,run_id,attempt,reviewer));
CREATE INDEX reviews_author ON reviews(author);
CREATE INDEX reviews_reviewer ON reviews(reviewer);
CREATE TABLE review_verifications(
 review_id TEXT PRIMARY KEY REFERENCES reviews(id),document TEXT NOT NULL,sha256 TEXT NOT NULL);
CREATE TRIGGER reviews_no_update BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT,'immutable_review'); END;
CREATE TRIGGER reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT,'immutable_review'); END;
CREATE TRIGGER verifications_no_update BEFORE UPDATE ON review_verifications BEGIN SELECT RAISE(ABORT,'immutable_verification'); END;
CREATE TRIGGER verifications_no_delete BEFORE DELETE ON review_verifications BEGIN SELECT RAISE(ABORT,'immutable_verification'); END;
"#;

fn identifier(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 200
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._:-".contains(&c))
}
fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn fields(body: &Value, keys: &[&str]) -> Result<()> {
    let object = body.as_object().context("invalid_input")?;
    ensure!(
        object.len() == keys.len() && keys.iter().all(|k| object.contains_key(*k)),
        "invalid_input"
    );
    Ok(())
}
fn hashes(body: &Value) -> Result<(&str, &str)> {
    let definition = body["definition_sha256"]
        .as_str()
        .context("invalid_input")?;
    let manifest = body["manifest_sha256"].as_str().context("invalid_input")?;
    ensure!(hex(definition, 64) && hex(manifest, 64), "invalid_input");
    Ok((definition, manifest))
}
pub(crate) fn document(raw: &str, sha: &str) -> Result<Value> {
    ensure!(
        raw.len() <= MAX_DOCUMENT && hex(sha, 64) && policy::hash(raw.as_bytes()) == sha,
        "integrity_failed"
    );
    exact_json(raw)
}
// The crate's ordinary serde_json configuration does not enable float_roundtrip.
// Audit oracle coefficients can therefore move by one ULP on Value deserialization.
// Preserve each validated JSON numeric token and use Rust's correctly rounded
// decimal parser locally; do not change global parsing, scientific tolerances,
// archived bytes, or the values calculated by the independent oracle.
fn exact_json(raw: &str) -> Result<Value> {
    use serde_json::value::RawValue;
    fn decode(raw: &RawValue, depth: usize) -> Result<Value> {
        ensure!(depth <= 128, "integrity_failed");
        let text = raw.get();
        Ok(match text.as_bytes().first() {
            Some(b'{') => {
                let fields: BTreeMap<String, Box<RawValue>> = serde_json::from_str(text)?;
                let mut value = serde_json::Map::new();
                for (key, raw) in fields {
                    value.insert(key, decode(&raw, depth + 1)?);
                }
                Value::Object(value)
            }
            Some(b'[') => {
                let values: Vec<Box<RawValue>> = serde_json::from_str(text)?;
                Value::Array(
                    values
                        .iter()
                        .map(|raw| decode(raw, depth + 1))
                        .collect::<Result<_>>()?,
                )
            }
            Some(b'"') => Value::String(serde_json::from_str(text)?),
            Some(b'n') => Value::Null,
            Some(b't') => Value::Bool(true),
            Some(b'f') => Value::Bool(false),
            _ => {
                let integer = !text.contains(['.', 'e', 'E']) && text != "-0";
                if integer && text.parse::<u64>().is_ok() {
                    Value::from(text.parse::<u64>()?)
                } else if integer && text.parse::<i64>().is_ok() {
                    Value::from(text.parse::<i64>()?)
                } else {
                    Value::Number(
                        serde_json::Number::from_f64(text.parse::<f64>()?)
                            .context("integrity_failed")?,
                    )
                }
            }
        })
    }
    let token: Box<RawValue> =
        serde_json::from_str(raw).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    decode(&token, 0).map_err(|_| anyhow::anyhow!("integrity_failed"))
}
fn serialize(value: &Value) -> Result<String> {
    let raw = policy::canonical(value);
    ensure!(
        raw.len() <= MAX_DOCUMENT && exact_json(&raw).ok().as_ref() == Some(value),
        "integrity_failed"
    );
    Ok(raw)
}

/// Original bytes, rather than a re-encoding of parsed floating point JSON, are pinned.
fn source(runs: &Connection, author: &str, id: &str, attempt: u64) -> Result<Value> {
    let receipt = research_runs::status(runs, author, id)?;
    let fixture = receipt["definition"]["fixture"]
        .as_str()
        .context("integrity_failed")?;
    // Keep the author gate separate from planning. Single portfolio cases
    // additionally require the exact embedded originals checked below.
    ensure!(
        crate::research_fixtures::FIXTURES.contains(&fixture)
            || crate::research_fixtures::is_single_portfolio_case(fixture),
        "evidence_release_denied"
    );
    let selected = receipt["attempts"]
        .as_array()
        .context("integrity_failed")?
        .iter()
        .find(|a| a["attempt"] == attempt)
        .context("state_conflict")?;
    ensure!(
        matches!(
            selected["status"].as_str(),
            Some("succeeded" | "blocked" | "failed" | "interrupted" | "cancelled")
        ),
        "state_conflict"
    );
    // The attempt and its definition/approval are immutable. The joined read also
    // binds the raw bytes to the same owner and attempt in one SQLite snapshot.
    let row = runs.query_row("SELECT r.definition,r.digest,a.manifest,a.sha256,a.result,p.document,p.sha256 FROM runs r JOIN run_attempts a ON a.run_id=r.id JOIN run_approvals p ON p.run_id=a.run_id AND p.attempt=a.attempt WHERE r.id=? AND r.owner=? AND a.attempt=? AND length(CAST(r.definition AS BLOB))+length(CAST(a.manifest AS BLOB))+COALESCE(length(CAST(a.result AS BLOB)),0)+length(CAST(p.document AS BLOB))<=?",
        params![id,author,attempt,MAX_SOURCE_BYTES], |r| Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,Option<String>>(4)?,r.get::<_,String>(5)?,r.get::<_,String>(6)?)))
        .optional()?.context("integrity_failed")?;
    let definition = document(&row.0, &row.1)?;
    crate::research_fixtures::check_audit_inputs(&definition)
        .map_err(|_| anyhow::anyhow!("evidence_release_denied"))?;
    let manifest = document(&row.2, &row.3)?;
    let approval = document(&row.5, &row.6)?;
    let result = match &row.4 {
        Some(raw) => document(
            raw,
            manifest["result_sha256"]
                .as_str()
                .context("integrity_failed")?,
        )?,
        None => {
            ensure!(manifest["result_sha256"].is_null(), "integrity_failed");
            Value::Null
        }
    };
    ensure!(
        receipt["definition"] == definition
            && receipt["definition_sha256"] == row.1
            && selected["manifest"] == manifest
            && selected["manifest_sha256"] == row.3
            && selected["result"] == result
            && manifest["run_id"] == id
            && manifest["attempt"] == attempt
            && manifest["definition_sha256"] == row.1
            && manifest["approval_sha256"] == row.6
            && approval["run_id"] == id
            && approval["attempt"] == attempt
            && approval["owner"] == author
            && approval["definition_sha256"] == row.1,
        "integrity_failed"
    );
    let mut evidence = json!({"definition":definition,"manifest":manifest,"result":result,"approval":approval,
        "original_bytes":{"definition":row.0,"manifest":row.2,"result":row.4,"approval":row.5},
        "definition_sha256":row.1,"manifest_sha256":row.3,"result_sha256":manifest["result_sha256"],"approval_sha256":row.6});
    evidence["input_sha256"] = json!(policy::digest(&evidence));
    Ok(evidence)
}

fn load(audit: &Connection, principal: &str, id: &str) -> Result<Value> {
    ensure!(identifier(principal) && hex(id, 32), "not_found");
    let row = audit.query_row("SELECT author,reviewer,run_id,attempt,document,sha256 FROM reviews WHERE id=? AND (author=? OR reviewer=?)",
        params![id,principal,principal], |r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,u64>(3)?,r.get::<_,String>(4)?,r.get::<_,String>(5)?)))
        .optional()?.context("not_found")?;
    let value = document(&row.4, &row.5)?;
    let a = &value["assignment"];
    ensure!(
        a["schema_version"] == 1
            && a["scope"] == "synthetic_audit_assignment"
            && a["review_id"] == id
            && a["author_principal"] == row.0
            && a["reviewer_principal"] == row.1
            && row.0 != row.1
            && a["run_id"] == row.2
            && a["attempt"] == row.3
            && (1..=30).contains(&row.3)
            && a["synthetic_only"] == true
            && a["research_validated"] == false
            && a["deployment_permitted"] == false
            && value["assignment_sha256"] == policy::digest(a),
        "integrity_failed"
    );
    let mut evidence = value["evidence"].clone();
    let input_sha = evidence
        .as_object_mut()
        .context("integrity_failed")?
        .remove("input_sha256")
        .context("integrity_failed")?;
    ensure!(
        input_sha == policy::digest(&evidence)
            && a["input_sha256"] == input_sha
            && a["definition_sha256"] == evidence["definition_sha256"]
            && a["manifest_sha256"] == evidence["manifest_sha256"],
        "integrity_failed"
    );
    // Stored source bytes are validated again; the external source comparison in
    // checked() detects original-state corruption as well as audit corruption.
    for name in ["definition", "manifest", "approval", "result"] {
        let raw = &evidence["original_bytes"][name];
        let hash_name = format!("{name}_sha256");
        if name == "result" && raw.is_null() {
            ensure!(
                evidence[name].is_null() && evidence[&hash_name].is_null(),
                "integrity_failed"
            );
        } else {
            ensure!(
                document(
                    raw.as_str().context("integrity_failed")?,
                    evidence[&hash_name].as_str().context("integrity_failed")?
                )? == evidence[name],
                "integrity_failed"
            );
        }
    }
    Ok(value)
}
fn checked(audit: &Connection, runs: &Connection, principal: &str, id: &str) -> Result<Value> {
    let value = load(audit, principal, id)?;
    let a = &value["assignment"];
    let current = source(
        runs,
        a["author_principal"].as_str().context("integrity_failed")?,
        a["run_id"].as_str().context("integrity_failed")?,
        a["attempt"].as_u64().context("integrity_failed")?,
    )
    .map_err(|error| {
        if error.to_string() == "evidence_release_denied" {
            anyhow::anyhow!("evidence_release_denied")
        } else {
            anyhow::anyhow!("integrity_failed")
        }
    })?;
    ensure!(current == value["evidence"], "integrity_failed");
    Ok(value)
}
fn saved_verification(audit: &Connection, assigned: &Value) -> Result<Option<(Value, String)>> {
    let a = &assigned["assignment"];
    let row: Option<(String, String)> = audit
        .query_row(
            "SELECT document,sha256 FROM review_verifications WHERE review_id=?",
            [a["review_id"].as_str().context("integrity_failed")?],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    row.map(|(raw, sha)| {
        let v = document(&raw, &sha)?;
        ensure!(
            v["schema_version"] == 1
                && v["scope"] == "synthetic_independent_verification"
                && v["assignment_sha256"] == assigned["assignment_sha256"]
                && v["input_sha256"] == a["input_sha256"]
                && v["approval_sha256"] == assigned["evidence"]["approval_sha256"]
                && v["research_validated"] == false
                && v["deployment_permitted"] == false
                && v["synthetic_only"] == true
                && matches!(
                    v["metrics"]["verdict"].as_str(),
                    Some("matched" | "mismatch" | "blocked")
                ),
            "integrity_failed"
        );
        for field in [
            "review_id",
            "author_principal",
            "reviewer_principal",
            "run_id",
            "attempt",
            "definition_sha256",
            "manifest_sha256",
            "policy_version",
        ] {
            ensure!(v[field] == a[field], "integrity_failed");
        }
        ensure!(
            v["metrics"]["definition_sha256"]
                == policy::digest(&assigned["evidence"]["definition"])
                && v["metrics"]["result_sha256"] == policy::digest(&assigned["evidence"]["result"]),
            "integrity_failed"
        );
        Ok((v, sha))
    })
    .transpose()
}

/// Resolve only the configured independent reviewer for the immutable first
/// attempt of a fixed grid point. The caller supplies an owner-checked run.
pub(crate) fn grid_review(
    audit: &Connection,
    owner: &str,
    reviewer: &str,
    run: &Value,
) -> Result<Value> {
    const ORACLE: &str = "independent_weighted_difference_pit_oracle";
    let run_id = run["run_id"].as_str().context("integrity_failed")?;
    let definition = &run["definition"];
    ensure!(
        identifier(owner)
            && identifier(reviewer)
            && hex(run_id, 32)
            && run["schema_version"] == 1
            && run["scope"] == "synthetic_research_run"
            && definition["fixture"]
                .as_str()
                .and_then(research_weighted_difference::grid)
                .is_some(),
        "integrity_failed"
    );
    let mut projection = json!({"status":"not_assigned","review_id":null,
        "assignment_sha256":null,"verification_sha256":null,"method":null});
    if owner == reviewer {
        return Ok(projection);
    }
    let id: Option<String> = audit
        .query_row(
            "SELECT id FROM reviews WHERE author=? AND run_id=? AND attempt=1 AND reviewer=?",
            params![owner, run_id, reviewer],
            |row| row.get(0),
        )
        .optional()?;
    let Some(id) = id else {
        return Ok(projection);
    };
    let assigned = load(audit, owner, &id)?;
    let assignment = &assigned["assignment"];
    let evidence = &assigned["evidence"];
    let [attempt] = run["attempts"]
        .as_array()
        .context("integrity_failed")?
        .as_slice()
    else {
        anyhow::bail!("integrity_failed");
    };
    let manifest = &attempt["manifest"];
    let approval = &evidence["approval"];
    ensure!(
        assignment["author_principal"] == owner
            && assignment["reviewer_principal"] == reviewer
            && assignment["run_id"] == run_id
            && assignment["attempt"] == 1
            && assignment["policy_version"] == POLICY_VERSION
            && assignment["definition_sha256"] == run["definition_sha256"]
            && assignment["manifest_sha256"] == attempt["manifest_sha256"]
            && attempt["manifest_sha256"] == run["manifest_sha256"]
            && attempt["attempt"] == 1
            && attempt["status"] == run["status"]
            && matches!(
                attempt["status"].as_str(),
                Some("succeeded" | "blocked" | "failed" | "interrupted" | "cancelled")
            )
            && manifest["run_id"] == run_id
            && manifest["definition_sha256"] == run["definition_sha256"]
            && manifest["attempt"] == 1
            && manifest["status"] == attempt["status"]
            && evidence["manifest"]["status"] == attempt["status"]
            && evidence["definition"]["fixture"] == definition["fixture"]
            && evidence["approval_sha256"] == manifest["approval_sha256"]
            && evidence["result_sha256"] == manifest["result_sha256"]
            && approval["run_id"] == run_id
            && approval["owner"] == owner
            && approval["attempt"] == 1
            && approval["definition_sha256"] == run["definition_sha256"]
            && approval["approved_at"] == manifest["approved_at"],
        "integrity_failed"
    );
    projection["status"] = json!("assigned");
    projection["review_id"] = json!(id);
    projection["assignment_sha256"] = assigned["assignment_sha256"].clone();
    let Some((verification, sha)) = saved_verification(audit, &assigned)? else {
        return Ok(projection);
    };
    let metrics = &verification["metrics"];
    let verdict = metrics["verdict"].as_str().context("integrity_failed")?;
    let method = metrics["method"].as_str().context("integrity_failed")?;
    ensure!(
        metrics["schema_version"] == 1
            && metrics["scope"] == "synthetic_metric_audit"
            && metrics["verifier_version"] == research_audit_metrics::version_for(definition)
            && metrics["synthetic_only"] == true
            && metrics["research_validated"] == false
            && metrics["deployment_permitted"] == false
            && matches!(method, ORACLE | "none" | "independent_pit_oracle"),
        "integrity_failed"
    );
    // Both definitions are bound to a recognized grid fixture above. This
    // verifier path uses only frozen inputs and the Rust oracle. It cannot
    // execute a worker or write a second verification to the archive.
    let expected = research_audit_metrics::verify(&evidence["definition"], &evidence["result"])
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    ensure!(
        policy::digest(&expected) == policy::digest(metrics),
        "integrity_failed"
    );
    if verdict == "matched" {
        ensure!(
            attempt["status"] == "succeeded"
                && evidence["result"]["status"] == "computed"
                && method == ORACLE,
            "integrity_failed"
        );
    }
    projection["status"] = json!(verdict);
    projection["verification_sha256"] = json!(sha);
    projection["method"] = json!(method);
    Ok(projection)
}

fn receipt(audit: &Connection, assigned: &Value) -> Result<Value> {
    let a = &assigned["assignment"];
    let saved = saved_verification(audit, assigned)?;
    let (verification, sha) = saved
        .map(|(v, s)| (v, json!(s)))
        .unwrap_or((Value::Null, Value::Null));
    let value = json!({"schema_version":1,"scope":"synthetic_independent_audit","policy_version":a["policy_version"],
        "review_id":a["review_id"],"author_principal":a["author_principal"],"reviewer_principal":a["reviewer_principal"],
        "run_id":a["run_id"],"attempt":a["attempt"],"definition_sha256":a["definition_sha256"],"manifest_sha256":a["manifest_sha256"],
        "created_at":a["created_at"],"verified_at":verification["verified_at"],
        "status":if verification.is_null(){"assigned"}else{"reviewed"},"verdict":verification["metrics"]["verdict"],
        "assignment":a,"assignment_sha256":assigned["assignment_sha256"],"evidence":assigned["evidence"],
        "verification":verification,"verification_sha256":sha,"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    serialize(&value)?;
    Ok(value)
}
fn matching(assigned: &Value, definition: &str, manifest: &str) -> Result<()> {
    ensure!(
        assigned["assignment"]["definition_sha256"] == definition,
        "definition_conflict"
    );
    ensure!(
        assigned["assignment"]["manifest_sha256"] == manifest,
        "manifest_conflict"
    );
    Ok(())
}

/// Called only with authenticated run owner and a separately configured reviewer grant.
pub fn assign(
    audit: &mut Connection,
    runs: &Connection,
    author: &str,
    run_id: &str,
    body: &Value,
    permitted_reviewer: &str,
) -> Result<Value> {
    fields(
        body,
        &[
            "reviewer_principal",
            "attempt",
            "definition_sha256",
            "manifest_sha256",
        ],
    )?;
    let reviewer = body["reviewer_principal"]
        .as_str()
        .context("invalid_input")?;
    let attempt = body["attempt"].as_u64().context("invalid_input")?;
    let (definition, manifest) = hashes(body)?;
    ensure!(
        identifier(author)
            && identifier(reviewer)
            && hex(run_id, 32)
            && (1..=30).contains(&attempt),
        "invalid_input"
    );
    // Verify ownership before any mutation or review creation.
    let evidence = source(runs, author, run_id, attempt)?;
    ensure!(author != reviewer, "self_review_forbidden");
    ensure!(
        identifier(permitted_reviewer) && reviewer == permitted_reviewer,
        "reviewer_forbidden"
    );
    ensure!(
        evidence["definition_sha256"] == definition,
        "definition_conflict"
    );
    ensure!(evidence["manifest_sha256"] == manifest, "manifest_conflict");
    let tx = audit.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let existing: Option<String> = tx
        .query_row(
            "SELECT id FROM reviews WHERE author=? AND run_id=? AND attempt=? AND reviewer=?",
            params![author, run_id, attempt, reviewer],
            |r| r.get(0),
        )
        .optional()?;
    let assigned = if let Some(id) = existing {
        let value = load(&tx, author, &id)?;
        matching(&value, definition, manifest)?;
        ensure!(value["evidence"] == evidence, "integrity_failed");
        value
    } else {
        let id = policy::id();
        let assignment = json!({"schema_version":1,"scope":"synthetic_audit_assignment","policy_version":POLICY_VERSION,
            "review_id":id,"author_principal":author,"reviewer_principal":reviewer,"run_id":run_id,"attempt":attempt,
            "definition_sha256":definition,"manifest_sha256":manifest,"input_sha256":evidence["input_sha256"],
            "created_at":policy::now() as u64,"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
        let value = json!({"assignment_sha256":policy::digest(&assignment),"assignment":assignment,"evidence":evidence});
        let raw = serialize(&value)?;
        tx.execute("INSERT INTO reviews(id,author,reviewer,run_id,attempt,document,sha256) VALUES (?,?,?,?,?,?,?)",params![id,author,reviewer,run_id,attempt,raw,policy::hash(raw.as_bytes())])?;
        value
    };
    let value = receipt(&tx, &assigned)?;
    tx.commit()?;
    Ok(value)
}

pub fn read(
    audit: &Connection,
    runs: &Connection,
    principal: &str,
    review_id: &str,
) -> Result<Value> {
    let tx = audit.unchecked_transaction()?;
    let assigned = checked(&tx, runs, principal, review_id)?;
    let result = receipt(&tx, &assigned)?;
    tx.commit()?;
    Ok(result)
}

/// Reviewer authentication and its dedicated role grant are enforced by the host.
/// Numerical verification runs outside the audit write transaction. A concurrent
/// duplicate can compute twice, but only the first immutable verdict is published.
pub fn verify(
    audit: &mut Connection,
    runs: &Connection,
    reviewer: &str,
    review_id: &str,
    body: &Value,
) -> Result<Value> {
    fields(body, &["definition_sha256", "manifest_sha256"])?;
    let (definition, manifest) = hashes(body)?;
    let assigned = checked(audit, runs, reviewer, review_id)?;
    let a = &assigned["assignment"];
    ensure!(
        a["reviewer_principal"] == reviewer && a["author_principal"] != reviewer,
        "reviewer_forbidden"
    );
    matching(&assigned, definition, manifest)?;
    ensure!(a["policy_version"] == POLICY_VERSION, "version_conflict");
    if saved_verification(audit, &assigned)?.is_some() {
        return receipt(audit, &assigned);
    }
    let metrics = research_audit_metrics::verify(
        &assigned["evidence"]["definition"],
        &assigned["evidence"]["result"],
    )?;
    ensure!(
        metrics["schema_version"] == 1
            && metrics["scope"] == "synthetic_metric_audit"
            && metrics["verifier_version"]
                == research_audit_metrics::version_for(&assigned["evidence"]["definition"])
            && matches!(
                metrics["verdict"].as_str(),
                Some("matched" | "mismatch" | "blocked")
            )
            && metrics["synthetic_only"] == true
            && metrics["research_validated"] == false
            && metrics["deployment_permitted"] == false
            && metrics["definition_sha256"] == policy::digest(&assigned["evidence"]["definition"])
            && metrics["result_sha256"] == policy::digest(&assigned["evidence"]["result"]),
        "integrity_failed"
    );
    let verification = json!({"schema_version":1,"scope":"synthetic_independent_verification","policy_version":POLICY_VERSION,
        "review_id":a["review_id"],"author_principal":a["author_principal"],"reviewer_principal":a["reviewer_principal"],
        "run_id":a["run_id"],"attempt":a["attempt"],"definition_sha256":a["definition_sha256"],"manifest_sha256":a["manifest_sha256"],
        "assignment_sha256":assigned["assignment_sha256"],"input_sha256":a["input_sha256"],
        "approval_sha256":assigned["evidence"]["approval_sha256"],"verified_at":policy::now() as u64,
        "metrics":metrics,"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    let raw = serialize(&verification)?;
    let tx = audit.transaction_with_behavior(TransactionBehavior::Immediate)?;
    ensure!(
        checked(&tx, runs, reviewer, review_id)? == assigned,
        "integrity_failed"
    );
    if saved_verification(&tx, &assigned)?.is_none() {
        tx.execute(
            "INSERT INTO review_verifications(review_id,document,sha256) VALUES (?,?,?)",
            params![review_id, raw, policy::hash(raw.as_bytes())],
        )?;
    }
    let value = receipt(&tx, &assigned)?;
    tx.commit()?;
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn weighted_v2_verification_preserves_existing_v1_audit_receipts() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let old_run = terminal(&mut runs);
        let old_assignment = assign_run(&mut audit, &runs, &old_run);
        let old_id = old_assignment["review_id"].as_str().unwrap();
        let old = verify(
            &mut audit,
            &runs,
            "reviewer",
            old_id,
            &verification(&old_run),
        )
        .unwrap();
        assert_eq!(
            old["verification"]["metrics"]["verifier_version"],
            "research-audit-metrics-v1"
        );
        let run=research_runs::submit(&mut runs,"author",&json!({"idempotency_key":"generated-audit","question":"Audit original weighted operands","fixture":"weighted_difference_v1","budget_units":1})).unwrap();
        let id = run["run_id"].as_str().unwrap();
        research_runs::approve(
            &mut runs,
            "author",
            id,
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        research_runs::perform_next(&mut runs).unwrap();
        let run = research_runs::status(&runs, "author", id).unwrap();
        assert_eq!(run["status"], "succeeded");
        let assigned = assign_run(&mut audit, &runs, &run);
        let review_id = assigned["review_id"].as_str().unwrap();
        let done = verify(
            &mut audit,
            &runs,
            "reviewer",
            review_id,
            &verification(&run),
        )
        .unwrap();
        assert_eq!(done["verdict"], "matched");
        assert_eq!(
            done["verification"]["metrics"]["verifier_version"],
            "research-audit-metrics-v2"
        );
        assert_eq!(
            done["verification"]["metrics"]["method"],
            "independent_weighted_difference_pit_oracle"
        );
        assert_eq!(read(&audit, &runs, "author", old_id).unwrap(), old);
        assert_eq!(
            verify(
                &mut audit,
                &runs,
                "reviewer",
                old_id,
                &verification(&old_run)
            )
            .unwrap(),
            old
        );
        assert_eq!(read(&audit, &runs, "reviewer", review_id).unwrap(), done);
    }
    fn db(schema: &str) -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(schema).unwrap();
        db
    }
    #[test]
    fn audit_json_preserves_numeric_tokens_without_rounding_coefficients() {
        let numbers = json!({"rank_ic":0.9999999999999999,"negative_zero":-0.0,
            "smallest":f64::from_bits(1),"largest":f64::MAX,"unsigned":u64::MAX,"signed":i64::MIN});
        let raw = serialize(&numbers).unwrap();
        assert_eq!(exact_json(&raw).unwrap(), numbers);
        assert_eq!(
            exact_json(&raw).unwrap()["rank_ic"]
                .as_f64()
                .unwrap()
                .to_bits(),
            0.9999999999999999_f64.to_bits()
        );
        assert!(exact_json("{\"rank_ic\":NaN}").is_err());
        assert!(exact_json("[1e999]").is_err());
    }
    fn terminal(runs: &mut Connection) -> Value {
        let r=research_runs::submit(runs,"author",&json!({"idempotency_key":"audit-example","question":"Bounded synthetic audit","fixture":"pit_ic_late_v1","budget_units":2})).unwrap();
        let id = r["run_id"].as_str().unwrap();
        let sha = r["definition_sha256"].as_str().unwrap();
        research_runs::approve(runs, "author", id, sha).unwrap();
        research_runs::perform_next(runs).unwrap();
        let r = research_runs::status(runs, "author", id).unwrap();
        assert_eq!(r["status"], "blocked");
        r
    }
    fn assignment(run: &Value) -> Value {
        json!({"reviewer_principal":"reviewer","attempt":1,"definition_sha256":run["definition_sha256"],"manifest_sha256":run["manifest_sha256"]})
    }
    fn verification(run: &Value) -> Value {
        json!({"definition_sha256":run["definition_sha256"],"manifest_sha256":run["manifest_sha256"]})
    }
    fn assign_run(audit: &mut Connection, runs: &Connection, run: &Value) -> Value {
        assign(
            audit,
            runs,
            "author",
            run["run_id"].as_str().unwrap(),
            &assignment(run),
            "reviewer",
        )
        .unwrap()
    }

    fn approved_grid_point(runs: &mut Connection) -> Value {
        let run = research_runs::submit(runs, "author", &json!({"idempotency_key":"grid-audit.w11",
            "question":"Read one archived independent grid review.","fixture":"factor_grid_11_v1","budget_units":1})).unwrap();
        research_runs::approve(
            runs,
            "author",
            run["run_id"].as_str().unwrap(),
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        run
    }

    #[test]
    fn grid_lookup_uses_only_the_configured_reviewers_archived_verification() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = approved_grid_point(&mut runs);
        assert!(research_runs::perform_next(&mut runs).unwrap());
        let run = research_runs::status(&runs, "author", run["run_id"].as_str().unwrap()).unwrap();
        assert_eq!(run["status"], "succeeded");
        let missing = grid_review(&audit, "author", "reviewer", &run).unwrap();
        assert_eq!(
            missing,
            json!({"status":"not_assigned","review_id":null,
            "assignment_sha256":null,"verification_sha256":null,"method":null})
        );
        let assigned = assign_run(&mut audit, &runs, &run);
        let id = assigned["review_id"].as_str().unwrap();
        assert_eq!(
            grid_review(&audit, "author", "reviewer", &run).unwrap(),
            json!({
            "status":"assigned","review_id":id,"assignment_sha256":assigned["assignment_sha256"],
            "verification_sha256":null,"method":null})
        );
        let complete = verify(&mut audit, &runs, "reviewer", id, &verification(&run)).unwrap();
        assert_eq!(complete["verdict"], "matched");
        let before = audit.total_changes();
        audit.execute_batch("PRAGMA query_only=ON").unwrap();
        let snapshot = audit.unchecked_transaction().unwrap();
        assert_eq!(
            grid_review(&snapshot, "author", "reviewer", &run).unwrap(),
            json!({
            "status":"matched","review_id":id,"assignment_sha256":assigned["assignment_sha256"],
            "verification_sha256":complete["verification_sha256"],"method":"independent_weighted_difference_pit_oracle"})
        );
        for (owner, reviewer) in [
            ("author", "rotated-reviewer"),
            ("foreign", "reviewer"),
            ("author", "author"),
        ] {
            assert_eq!(
                grid_review(&snapshot, owner, reviewer, &run).unwrap(),
                missing
            );
        }
        snapshot.commit().unwrap();
        assert_eq!(audit.total_changes(), before);
    }

    #[test]
    fn missing_result_remains_assigned_then_blocked_for_an_interrupted_grid_attempt() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = approved_grid_point(&mut runs);
        let id = run["run_id"].as_str().unwrap();
        runs.execute(
            "UPDATE runs SET status='running',lease='test-claim',started=?,deadline=? WHERE id=?",
            params![policy::now() as u64, policy::now() as u64 + 60, id],
        )
        .unwrap();
        research_runs::recover(&mut runs).unwrap();
        let run = research_runs::status(&runs, "author", id).unwrap();
        assert_eq!(run["status"], "interrupted");
        assert_eq!(
            grid_review(&audit, "author", "reviewer", &run).unwrap()["status"],
            "not_assigned"
        );
        let assignment = assign_run(&mut audit, &runs, &run);
        let review_id = assignment["review_id"].as_str().unwrap();
        assert_eq!(
            grid_review(&audit, "author", "reviewer", &run).unwrap()["status"],
            "assigned"
        );
        let complete = verify(
            &mut audit,
            &runs,
            "reviewer",
            review_id,
            &verification(&run),
        )
        .unwrap();
        assert_eq!(
            grid_review(&audit, "author", "reviewer", &run).unwrap(),
            json!({
            "status":"blocked","review_id":review_id,"assignment_sha256":assignment["assignment_sha256"],
            "verification_sha256":complete["verification_sha256"],"method":"none"})
        );
    }

    #[test]
    fn grid_lookup_refuses_rehashed_stale_results_and_incomplete_independent_attestations() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = approved_grid_point(&mut runs);
        assert!(research_runs::perform_next(&mut runs).unwrap());
        let run = research_runs::status(&runs, "author", run["run_id"].as_str().unwrap()).unwrap();
        let assigned = assign_run(&mut audit, &runs, &run);
        let id = assigned["review_id"].as_str().unwrap();
        let reviewed = verify(&mut audit, &runs, "reviewer", id, &verification(&run)).unwrap();
        for field in ["manifest_sha256", "approval_sha256", "result_sha256"] {
            let mut stale = run.clone();
            if field == "manifest_sha256" {
                stale["attempts"][0][field] = json!("0".repeat(64));
            } else {
                stale["attempts"][0]["manifest"][field] = json!("0".repeat(64));
            }
            assert_eq!(
                grid_review(&audit, "author", "reviewer", &stale)
                    .unwrap_err()
                    .to_string(),
                "integrity_failed"
            );
        }
        let original = load(&audit, "author", id).unwrap();
        let archived = serialize(&original).unwrap();
        let run_id = run["run_id"].as_str().unwrap();
        for field in [
            "attempt",
            "run_id",
            "input_sha256",
            "approval_sha256",
            "method",
            "verified_metrics",
            "result_sha256",
            "duplicate_check",
            "missing_check",
            "null_check",
            "duplicate_metric",
            "wrong_count",
            "wrong_ic",
            "null_ic",
            "wrong_tolerance",
        ] {
            let other = db(SCHEMA);
            other.execute("INSERT INTO reviews(id,author,reviewer,run_id,attempt,document,sha256) VALUES (?,'author','reviewer',?,1,?,?)",
                params![id, run_id, archived, policy::hash(archived.as_bytes())]).unwrap();
            let mut forged = reviewed["verification"].clone();
            match field {
                "attempt" => forged[field] = json!(2),
                "run_id" => forged[field] = json!("1".repeat(32)),
                "method" => forged["metrics"][field] = json!("independent_pit_oracle"),
                "verified_metrics" => forged["metrics"][field] = json!([]),
                "result_sha256" => forged["metrics"][field] = json!("0".repeat(64)),
                "duplicate_check" => {
                    forged["metrics"]["checks"][1] = forged["metrics"]["checks"][0].clone()
                }
                "missing_check" => {
                    forged["metrics"]["checks"].as_array_mut().unwrap().pop();
                }
                "null_check" | "wrong_count" | "wrong_ic" | "null_ic" => {
                    let (id, wrong) = match field {
                        "null_check" => ("raw_input_bindings_and_roster", Value::Null),
                        "wrong_count" => ("sample_size", json!(4)),
                        "null_ic" => ("rank_ic", Value::Null),
                        _ => ("pearson_ic", json!(2.0)),
                    };
                    let check = forged["metrics"]["checks"]
                        .as_array_mut()
                        .unwrap()
                        .iter_mut()
                        .find(|check| check["id"] == id)
                        .unwrap();
                    check["observed"] = wrong.clone();
                    check["expected"] = wrong;
                }
                "duplicate_metric" => {
                    forged["metrics"]["verified_metrics"][1] =
                        forged["metrics"]["verified_metrics"][0].clone()
                }
                "wrong_tolerance" => {
                    forged["metrics"]["numeric_tolerance"]["absolute"] = json!(0.1)
                }
                _ => forged[field] = json!("0".repeat(64)),
            }
            let raw = serialize(&forged).unwrap();
            other
                .execute(
                    "INSERT INTO review_verifications(review_id,document,sha256) VALUES (?,?,?)",
                    params![id, raw, policy::hash(raw.as_bytes())],
                )
                .unwrap();
            assert_eq!(
                grid_review(&other, "author", "reviewer", &run)
                    .unwrap_err()
                    .to_string(),
                "integrity_failed",
                "{field}"
            );
        }

        // A different original result with its own complete digest chain can
        // have a genuine independent mismatch. Preserve that stored verdict.
        let mut disputed = original;
        let evidence = &mut disputed["evidence"];
        let coefficient = &mut evidence["result"]["calculation"]["periods"][0]["pearson_ic"];
        *coefficient = json!(if coefficient.as_f64().unwrap() >= 0.0 {
            -0.9
        } else {
            0.9
        });
        let result_raw = serialize(&evidence["result"]).unwrap();
        evidence["result_sha256"] = json!(policy::hash(result_raw.as_bytes()));
        evidence["original_bytes"]["result"] = json!(result_raw);
        evidence["manifest"]["result_sha256"] = evidence["result_sha256"].clone();
        let manifest_raw = serialize(&evidence["manifest"]).unwrap();
        evidence["manifest_sha256"] = json!(policy::hash(manifest_raw.as_bytes()));
        evidence["original_bytes"]["manifest"] = json!(manifest_raw);
        evidence.as_object_mut().unwrap().remove("input_sha256");
        evidence["input_sha256"] = json!(policy::digest(evidence));
        let metrics =
            research_audit_metrics::verify(&evidence["definition"], &evidence["result"]).unwrap();
        assert_eq!(metrics["verdict"], "mismatch");
        let mut disputed_run = run.clone();
        for field in ["manifest", "manifest_sha256", "result"] {
            disputed_run[field] = evidence[field].clone();
            disputed_run["attempts"][0][field] = evidence[field].clone();
        }
        disputed["assignment"]["manifest_sha256"] = disputed["evidence"]["manifest_sha256"].clone();
        disputed["assignment"]["input_sha256"] = disputed["evidence"]["input_sha256"].clone();
        disputed["assignment_sha256"] = json!(policy::digest(&disputed["assignment"]));
        let other = db(SCHEMA);
        let raw = serialize(&disputed).unwrap();
        other.execute("INSERT INTO reviews(id,author,reviewer,run_id,attempt,document,sha256) VALUES (?,'author','reviewer',?,1,?,?)",
            params![id, run_id, raw, policy::hash(raw.as_bytes())]).unwrap();
        let mut stored = reviewed["verification"].clone();
        stored["metrics"] = metrics;
        stored["assignment_sha256"] = disputed["assignment_sha256"].clone();
        stored["manifest_sha256"] = disputed["assignment"]["manifest_sha256"].clone();
        stored["input_sha256"] = disputed["assignment"]["input_sha256"].clone();
        let raw = serialize(&stored).unwrap();
        other
            .execute(
                "INSERT INTO review_verifications(review_id,document,sha256) VALUES (?,?,?)",
                params![id, raw, policy::hash(raw.as_bytes())],
            )
            .unwrap();
        assert_eq!(
            grid_review(&other, "author", "reviewer", &disputed_run).unwrap()["status"],
            "mismatch"
        );
    }

    #[test]
    fn separate_principals_strict_inputs_and_owner_scoped_reads() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = terminal(&mut runs);
        let id = run["run_id"].as_str().unwrap();
        let body = assignment(&run);
        assert_eq!(
            assign(&mut audit, &runs, "foreign", id, &body, "reviewer")
                .unwrap_err()
                .to_string(),
            "not_found"
        );
        let mut self_body = body.clone();
        self_body["reviewer_principal"] = json!("author");
        assert_eq!(
            assign(&mut audit, &runs, "author", id, &self_body, "author")
                .unwrap_err()
                .to_string(),
            "self_review_forbidden"
        );
        assert_eq!(
            assign(&mut audit, &runs, "author", id, &body, "different")
                .unwrap_err()
                .to_string(),
            "reviewer_forbidden"
        );
        let mut extra = body.clone();
        extra["approved"] = json!(true);
        assert_eq!(
            assign(&mut audit, &runs, "author", id, &extra, "reviewer")
                .unwrap_err()
                .to_string(),
            "invalid_input"
        );
        let review = assign_run(&mut audit, &runs, &run);
        let rid = review["review_id"].as_str().unwrap();
        assert_eq!(read(&audit, &runs, "author", rid).unwrap(), review);
        assert_eq!(read(&audit, &runs, "reviewer", rid).unwrap(), review);
        assert_eq!(
            read(&audit, &runs, "foreign", rid).unwrap_err().to_string(),
            "not_found"
        );
        assert_eq!(
            verify(&mut audit, &runs, "author", rid, &verification(&run))
                .unwrap_err()
                .to_string(),
            "reviewer_forbidden"
        );
        assert_eq!(
            verify(&mut audit, &runs, "foreign", rid, &verification(&run))
                .unwrap_err()
                .to_string(),
            "not_found"
        );
    }
    #[test]
    fn frozen_originals_idempotent_verification_and_digest_conflicts() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = terminal(&mut runs);
        let review = assign_run(&mut audit, &runs, &run);
        let rid = review["review_id"].as_str().unwrap();
        assert_eq!(assign_run(&mut audit, &runs, &run), review);
        for name in ["definition", "manifest", "approval", "result"] {
            let raw = review["evidence"]["original_bytes"][name].as_str().unwrap();
            assert_eq!(
                serde_json::from_str::<Value>(raw).unwrap(),
                review["evidence"][name]
            );
            assert_eq!(
                policy::hash(raw.as_bytes()),
                review["evidence"][format!("{name}_sha256")]
            );
        }
        let done = verify(&mut audit, &runs, "reviewer", rid, &verification(&run)).unwrap();
        assert_eq!(done["status"], "reviewed");
        assert_eq!(done["verdict"], "blocked");
        assert_eq!(done["research_validated"], false);
        assert_eq!(done["deployment_permitted"], false);
        assert_eq!(
            verify(&mut audit, &runs, "reviewer", rid, &verification(&run)).unwrap(),
            done
        );
        assert_eq!(assign_run(&mut audit, &runs, &run), done);
        let mut wrong = verification(&run);
        wrong["definition_sha256"] = json!("0".repeat(64));
        assert_eq!(
            verify(&mut audit, &runs, "reviewer", rid, &wrong)
                .unwrap_err()
                .to_string(),
            "definition_conflict"
        );
        wrong = verification(&run);
        wrong["manifest_sha256"] = json!("0".repeat(64));
        assert_eq!(
            verify(&mut audit, &runs, "reviewer", rid, &wrong)
                .unwrap_err()
                .to_string(),
            "manifest_conflict"
        );
        assert_eq!(
            research_runs::status(&runs, "author", run["run_id"].as_str().unwrap()).unwrap(),
            run
        );
        assert!(audit.execute("DELETE FROM reviews", []).is_err());
        assert!(audit
            .execute("UPDATE review_verifications SET document='{}'", [])
            .is_err());
    }
    #[test]
    fn pending_attempt_is_not_assignable() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let r=research_runs::submit(&mut runs,"author",&json!({"idempotency_key":"pending","question":"Pending","fixture":"pit_ic_v1","budget_units":1})).unwrap();
        let mut b = assignment(&r);
        b["manifest_sha256"] = json!("0".repeat(64));
        assert_eq!(
            assign(
                &mut audit,
                &runs,
                "author",
                r["run_id"].as_str().unwrap(),
                &b,
                "reviewer"
            )
            .unwrap_err()
            .to_string(),
            "state_conflict"
        );
        assert_eq!(
            audit
                .query_row("SELECT COUNT(*) FROM reviews", [], |r| r.get::<_, u64>(0))
                .unwrap(),
            0
        );
    }
    #[test]
    fn rehashed_synthetic_label_does_not_authorize_original_release() {
        let runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let mut definition =
            crate::research_fixtures::definition("Release gate", "pit_ic_v1", 1).unwrap();
        let doc = &mut definition["inputs"]["documents"][0];
        let content = format!("{}\n", doc["content"].as_str().unwrap());
        doc["content"] = json!(content);
        doc["sha256"] = json!(policy::hash(content.as_bytes()));
        doc["bytes"] = json!(content.len());
        definition["inputs"]["sha256"] = json!(policy::digest(&definition["inputs"]["documents"]));
        let id = policy::id();
        let digest = policy::digest(&definition);
        let approval = json!({"run_id":id,"owner":"author","attempt":1,"retry_of":null,"definition_sha256":digest,"approved_at":100,"expires_at":400});
        let manifest = json!({"schema_version":1,"scope":"synthetic_research_attempt","run_id":id,"attempt":1,
            "definition_sha256":digest,"approval_sha256":policy::digest(&approval),"status":"failed","approved_at":100,
            "started_at":101,"finished_at":102,"work_units":1,"paid_api_cost_usd":0,"result_sha256":null,"error":"worker_failed",
            "synthetic_only":true,"research_validated":false,"deployment_permitted":false});
        runs.execute("INSERT INTO runs(id,owner,idem,request_sha256,definition,digest,limit_units,status,created,updated) VALUES (?,'author','fixture',?,?,?,1,'failed',100,102)", params![id,"0".repeat(64),policy::canonical(&definition),digest]).unwrap();
        runs.execute("INSERT INTO run_approvals(run_id,attempt,retry_of,document,sha256) VALUES (?,1,NULL,?,?)",params![id,policy::canonical(&approval),policy::digest(&approval)]).unwrap();
        runs.execute("INSERT INTO run_attempts(run_id,attempt,spent_units,manifest,sha256,result) VALUES (?,1,1,?,?,NULL)",params![id,policy::canonical(&manifest),policy::digest(&manifest)]).unwrap();
        let event = json!({"run_id":id,"definition_sha256":digest,"action":"synthetic_test_fixture","attempt":1,"at":102});
        runs.execute(
            "INSERT INTO events(run_id,document,previous_sha256,sha256) VALUES (?,?,NULL,?)",
            params![
                id,
                policy::canonical(&event),
                policy::digest(&json!({"previous":null,"event":event}))
            ],
        )
        .unwrap();
        let run = research_runs::status(&runs, "author", &id).unwrap();
        assert_eq!(
            assign(
                &mut audit,
                &runs,
                "author",
                &id,
                &assignment(&run),
                "reviewer"
            )
            .unwrap_err()
            .to_string(),
            "evidence_release_denied"
        );
        assert_eq!(
            audit
                .query_row("SELECT COUNT(*) FROM reviews", [], |r| r.get::<_, u64>(0))
                .unwrap(),
            0
        );
    }
    #[test]
    fn source_and_audit_corruption_are_refused() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run = terminal(&mut runs);
        let review = assign_run(&mut audit, &runs, &run);
        let rid = review["review_id"].as_str().unwrap();
        audit
            .execute_batch("DROP TRIGGER reviews_no_update; UPDATE reviews SET sha256='bad';")
            .unwrap();
        assert_eq!(
            read(&audit, &runs, "author", rid).unwrap_err().to_string(),
            "integrity_failed"
        );
        let mut audit = db(SCHEMA);
        let review = assign_run(&mut audit, &runs, &run);
        let rid = review["review_id"].as_str().unwrap();
        runs.execute_batch("DROP TRIGGER attempts_no_update; UPDATE run_attempts SET result='{}';")
            .unwrap();
        assert_eq!(
            read(&audit, &runs, "reviewer", rid)
                .unwrap_err()
                .to_string(),
            "integrity_failed"
        );
        assert_eq!(
            verify(&mut audit, &runs, "reviewer", rid, &verification(&run))
                .unwrap_err()
                .to_string(),
            "integrity_failed"
        );
    }
    #[test]
    fn failed_attempt_remains_reviewable_after_explicit_retry() {
        let mut runs = db(research_runs::SCHEMA);
        let mut audit = db(SCHEMA);
        let run=research_runs::submit(&mut runs,"author",&json!({"idempotency_key":"interrupted","question":"Preserve failure","fixture":"pit_ic_late_v1","budget_units":2})).unwrap();
        let id = run["run_id"].as_str().unwrap();
        let sha = run["definition_sha256"].as_str().unwrap();
        research_runs::approve(&mut runs, "author", id, sha).unwrap();
        runs.execute(
            "UPDATE runs SET status='running',lease='test-claim',started=?,deadline=? WHERE id=?",
            params![policy::now() as u64, policy::now() as u64 + 60, id],
        )
        .unwrap();
        research_runs::recover(&mut runs).unwrap();
        let failed = research_runs::status(&runs, "author", id).unwrap();
        assert_eq!(failed["status"], "interrupted");
        let assigned = assign_run(&mut audit, &runs, &failed);
        let rid = assigned["review_id"].as_str().unwrap();
        research_runs::retry(&mut runs, "author", id, sha, 1).unwrap();
        assert_eq!(read(&audit, &runs, "author", rid).unwrap(), assigned);
        let verified = verify(&mut audit, &runs, "reviewer", rid, &verification(&failed)).unwrap();
        assert_eq!(verified["verdict"], "blocked");
        assert!(verified["evidence"]["result"].is_null());
        assert_eq!(
            verified["evidence"]["manifest"]["error"],
            "service_restarted"
        );
    }
    #[test]
    fn concurrent_assign_and_verify_remain_single_and_survive_reopen() {
        let dir = tempfile::tempdir().unwrap();
        let rp = dir.path().join("runs.sqlite");
        let ap = dir.path().join("audit.sqlite");
        let mut runs = Connection::open(&rp).unwrap();
        runs.execute_batch(research_runs::SCHEMA).unwrap();
        let run = terminal(&mut runs);
        let audit = Connection::open(&ap).unwrap();
        audit.execute_batch(SCHEMA).unwrap();
        drop(audit);
        drop(runs);
        let barrier = std::sync::Arc::new(std::sync::Barrier::new(2));
        let mut handles = Vec::new();
        for _ in 0..2 {
            let rp = rp.clone();
            let ap = ap.clone();
            let run = run.clone();
            let barrier = barrier.clone();
            handles.push(std::thread::spawn(move || {
                let runs = Connection::open(rp).unwrap();
                let mut audit = Connection::open(ap).unwrap();
                audit
                    .busy_timeout(std::time::Duration::from_secs(5))
                    .unwrap();
                barrier.wait();
                let assigned = assign_run(&mut audit, &runs, &run);
                verify(
                    &mut audit,
                    &runs,
                    "reviewer",
                    assigned["review_id"].as_str().unwrap(),
                    &verification(&run),
                )
                .unwrap()
            }));
        }
        let a = handles.remove(0).join().unwrap();
        let b = handles.remove(0).join().unwrap();
        assert_eq!(a, b);
        let runs = Connection::open(rp).unwrap();
        let audit = Connection::open(ap).unwrap();
        assert_eq!(
            read(&audit, &runs, "author", a["review_id"].as_str().unwrap()).unwrap(),
            a
        );
        assert_eq!(
            audit
                .query_row("SELECT COUNT(*) FROM reviews", [], |r| r.get::<_, u64>(0))
                .unwrap(),
            1
        );
        assert_eq!(
            audit
                .query_row("SELECT COUNT(*) FROM review_verifications", [], |r| r
                    .get::<_, u64>(0))
                .unwrap(),
            1
        );
    }
    #[test]
    fn computed_pit_verification_persists_exactly_and_reopens() {
        let dir = tempfile::tempdir().unwrap();
        let rp = dir.path().join("runs.sqlite");
        let ap = dir.path().join("audit.sqlite");
        let mut runs = Connection::open(&rp).unwrap();
        runs.execute_batch(research_runs::SCHEMA).unwrap();
        let mut audit = Connection::open(&ap).unwrap();
        audit.execute_batch(SCHEMA).unwrap();
        let run = research_runs::submit(&mut runs,"author",&json!({"idempotency_key":"positive-pit","question":"Persist the independent numerical audit","fixture":"pit_ic_v1","budget_units":1})).unwrap();
        let id = run["run_id"].as_str().unwrap();
        research_runs::approve(
            &mut runs,
            "author",
            id,
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        research_runs::perform_next(&mut runs).unwrap();
        let run = research_runs::status(&runs, "author", id).unwrap();
        assert_eq!(run["status"], "succeeded");
        let original = run.clone();
        let assigned = assign_run(&mut audit, &runs, &run);
        let expected = research_audit_metrics::verify(
            &assigned["evidence"]["definition"],
            &assigned["evidence"]["result"],
        )
        .unwrap();
        assert_eq!(expected["verdict"], "matched");
        let rid = assigned["review_id"].as_str().unwrap();
        let done = verify(&mut audit, &runs, "reviewer", rid, &verification(&run)).unwrap();
        assert_eq!(done["verification"]["metrics"], expected);
        assert_eq!(done["status"], "reviewed");
        assert_eq!(done["verdict"], "matched");
        let raw: String = audit
            .query_row(
                "SELECT document FROM review_verifications WHERE review_id=?",
                [rid],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(policy::canonical(&done["verification"]), raw);
        assert_eq!(policy::hash(raw.as_bytes()), done["verification_sha256"]);
        let rid = rid.to_owned();
        drop(audit);
        drop(runs);
        let runs = Connection::open(rp).unwrap();
        let mut audit = Connection::open(ap).unwrap();
        assert_eq!(read(&audit, &runs, "author", &rid).unwrap(), done);
        assert_eq!(
            verify(&mut audit, &runs, "reviewer", &rid, &verification(&run)).unwrap(),
            done
        );
        assert_eq!(
            research_runs::status(&runs, "author", run["run_id"].as_str().unwrap()).unwrap(),
            original
        );
    }
}
