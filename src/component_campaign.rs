//! Cumulative admission and archived accounting for the two fixed IC arms.
use crate::{policy, research_component, research_runs, workspace};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};

const ROUNDS: usize = 3;
const CPU_US: u64 = 5_000_000;
const WALL_NS: u64 = 15_000_000_000;
const ALLOCATION_SCOPE: &str = "synthetic_ic_campaign_allocation";

#[derive(Clone, Copy, PartialEq, Eq)]
enum Arm {
    Baseline,
    Current,
}

impl Arm {
    const ALL: [Self; 2] = [Self::Baseline, Self::Current];

    fn name(self) -> &'static str {
        match self {
            Self::Baseline => "baseline",
            Self::Current => "current",
        }
    }

    fn index(self) -> usize {
        match self {
            Self::Baseline => 0,
            Self::Current => 1,
        }
    }

    fn fixture(self) -> &'static str {
        match self {
            Self::Baseline => "component_baseline_v1",
            Self::Current => "component_current_v1",
        }
    }
}

fn valid_key(key: &str) -> bool {
    (1..=100).contains(&key.len())
        && key
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._:-".contains(&byte))
}

fn slot_key(key: &str) -> Option<(&str, usize, Arm)> {
    let (prefix, suffix) = key.rsplit_once(".ic_")?;
    let (campaign, round) = prefix.rsplit_once(".r")?;
    let arm = match suffix {
        "baseline" => Arm::Baseline,
        "current" => Arm::Current,
        _ => return None,
    };
    let round = match round {
        "1" => 1,
        "2" => 2,
        "3" => 3,
        _ => return None,
    };
    valid_key(campaign).then_some((campaign, round, arm))
}

pub(crate) fn campaign_digest(owner: &str, key: &str) -> Result<String> {
    ensure!(
        workspace::owner_valid(owner) && valid_key(key),
        "invalid_input"
    );
    Ok(policy::digest(
        &json!({"version":"ic-component-campaign-v1","owner":owner,"campaign_key":key}),
    ))
}

fn hash(value: &Value) -> Result<&str> {
    value
        .as_str()
        .filter(|s| {
            s.len() == 64
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .context("integrity_failed")
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct Usage {
    cpu: u64,
    wall: u64,
}

impl Usage {
    fn add(self, rhs: Self) -> Option<Self> {
        Some(Self {
            cpu: self.cpu.checked_add(rhs.cpu)?,
            wall: self.wall.checked_add(rhs.wall)?,
        })
    }

    fn remaining(self) -> Self {
        Self {
            cpu: CPU_US.saturating_sub(self.cpu),
            wall: WALL_NS.saturating_sub(self.wall),
        }
    }

    fn exhausted(self) -> bool {
        self.cpu == 0 || self.wall == 0
    }
}

fn allocation(
    key: &str,
    digest: &str,
    instance: &str,
    arm: Arm,
    round: usize,
    spent: Usage,
    evidence: &[Value],
) -> Value {
    let remaining = spent.remaining();
    json!({"schema_version":1,"scope":ALLOCATION_SCOPE,"campaign_key":key,"campaign_sha256":digest,
        "study_instance_sha256":instance,"arm":arm.name(),"round":round,
        "cpu_limit_us":CPU_US,"wall_limit_ns":WALL_NS,"max_rounds":ROUNDS,
        "prior_spent_cpu_us":spent.cpu,"prior_spent_wall_ns":spent.wall,
        "allocated_cpu_us":remaining.cpu,"allocated_wall_ns":remaining.wall,
        "prior_evidence_sha256":policy::digest(&json!(evidence))})
}

pub(crate) fn validate_binding(
    binding: &Value,
    fixture: &str,
    study_instance_sha256: &str,
) -> Result<()> {
    let key = binding["campaign_key"]
        .as_str()
        .context("integrity_failed")?;
    let arm = research_component::arm(fixture).context("integrity_failed")?;
    let round = binding["round"].as_u64().context("integrity_failed")?;
    let spent = Usage {
        cpu: binding["prior_spent_cpu_us"]
            .as_u64()
            .context("integrity_failed")?,
        wall: binding["prior_spent_wall_ns"]
            .as_u64()
            .context("integrity_failed")?,
    };
    let remaining = spent.remaining();
    let prior_hash = hash(&binding["prior_evidence_sha256"])?;
    let campaign_hash = hash(&binding["campaign_sha256"])?;
    let saved_instance = hash(&binding["study_instance_sha256"])?;
    ensure!(
        valid_key(key)
            && (1..=ROUNDS as u64).contains(&round)
            && saved_instance == study_instance_sha256
            && !remaining.exhausted()
            && (round != 1
                || (spent == Usage::default() && prior_hash == policy::digest(&json!([]))))
            && *binding
                == json!({"schema_version":1,"scope":ALLOCATION_SCOPE,"campaign_key":key,
            "campaign_sha256":campaign_hash,"study_instance_sha256":saved_instance,"arm":arm,"round":round,
            "cpu_limit_us":CPU_US,"wall_limit_ns":WALL_NS,"max_rounds":ROUNDS,
            "prior_spent_cpu_us":spent.cpu,"prior_spent_wall_ns":spent.wall,
            "allocated_cpu_us":remaining.cpu,"allocated_wall_ns":remaining.wall,"prior_evidence_sha256":prior_hash}),
        "integrity_failed"
    );
    Ok(())
}

enum Slot {
    Missing,
    Occupied,
    Registered(Value),
}

fn locate(
    db: &Connection,
    owner: &str,
    key: &str,
    arm: Arm,
    round: usize,
) -> Result<Option<(String, bool)>> {
    db.query_row(
        "SELECT id,json_type(definition,'$.execution_admission.component_campaign') IS NOT NULL
         FROM runs WHERE owner=? AND idem=?",
        params![owner, format!("{key}.r{round}.ic_{}", arm.name())],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )
    .optional()
    .map_err(|_| anyhow::anyhow!("integrity_failed"))
}

/// Existing exact idempotency retrieval is performed before this check.
pub(crate) fn check_unenrolled_slot(db: &Connection, owner: &str, key: &str) -> Result<()> {
    let Some((campaign, _, _)) = slot_key(key) else {
        return Ok(());
    };
    for arm in Arm::ALL {
        for round in 1..=ROUNDS {
            ensure!(
                !locate(db, owner, campaign, arm, round)?.is_some_and(|(_, enrolled)| enrolled),
                "idempotency_conflict"
            );
        }
    }
    Ok(())
}

fn study_instance(owner: &str, key: &str, round: usize) -> Result<String> {
    research_runs::component_instance_digest(owner, &format!("{key}.r{round}"))
}

#[derive(PartialEq, Eq)]
struct Identity<'a> {
    question: &'a str,
    executable: &'a str,
    plan: &'a str,
}

fn identity<'a>(definition: &'a Value, arm: Arm, instance: &str) -> Result<Identity<'a>> {
    let admission = &definition["execution_admission"];
    let plan = &admission["component_plan"];
    let question = definition["question"]
        .as_str()
        .context("integrity_failed")?;
    let executable = hash(&definition["code"]["manifest"]["executable"]["sha256"])?;
    let digest = hash(&admission["component_plan_sha256"])?;
    ensure!(
        definition["fixture"] == arm.fixture()
            && definition["budget_units"] == 1
            && admission["study_instance_sha256"] == instance
            && plan["policy_version"] == "fixed-ic-component-v2"
            && plan["executor"]["binary_sha256"] == executable
            && plan["arms"][arm.name()]["fixture"] == arm.fixture()
            && hash(&plan["arms"][arm.name()]["worker_sha256"]).is_ok()
            && digest == policy::digest(plan),
        "integrity_failed"
    );
    Ok(Identity {
        question,
        executable,
        plan: digest,
    })
}

fn load_slots(db: &Connection, owner: &str, key: &str, digest: &str) -> Result<[Vec<Slot>; 2]> {
    let mut arms = [Vec::with_capacity(ROUNDS), Vec::with_capacity(ROUNDS)];
    for arm in Arm::ALL {
        for round in 1..=ROUNDS {
            let slot = match locate(db, owner, key, arm, round)? {
                None => Slot::Missing,
                Some((_, false)) => Slot::Occupied,
                Some((id, true)) => {
                    let run = research_runs::read_receipt(db, owner, &id)?;
                    let grant = &run["definition"]["execution_admission"]["component_campaign"];
                    let instance = study_instance(owner, key, round)?;
                    validate_binding(grant, arm.fixture(), &instance)?;
                    ensure!(
                        grant["campaign_key"] == key
                            && grant["campaign_sha256"] == digest
                            && grant["round"] == round,
                        "integrity_failed"
                    );
                    Slot::Registered(run)
                }
            };
            arms[arm.index()].push(slot);
        }
    }
    Ok(arms)
}

enum Progress {
    Waiting,
    Running,
    Terminal(Option<Usage>),
}

fn measured(run: &Value, arm: Arm, grant: &Value) -> Option<Usage> {
    let manifest = &run["manifest"];
    let usage = &manifest["resource_usage"];
    if manifest["work_units"] != 1
        || manifest["started_at"].as_u64().is_none()
        || usage["schema_version"] != 1
        || usage["method"] != "linux_rusage_thread_wait4"
    {
        return None;
    }
    let [worker] = usage["subprocesses"].as_array()?.as_slice() else {
        return None;
    };
    let pin = &run["definition"]["execution_admission"]["component_plan"]["arms"][arm.name()]
        ["worker_sha256"];
    if worker["worker_sha256"] != *pin
        || worker["state"] != "exited"
        || worker["sequence"] != 1
        || !worker["reason"].is_null()
    {
        return None;
    }
    let exit_code = worker["exit_code"].as_i64()?;
    let cpu = worker["user_cpu_us"]
        .as_u64()?
        .checked_add(worker["system_cpu_us"].as_u64()?)?;
    let wall = worker["wall_ns"].as_u64()?;
    let hit_cpu = cpu >= grant["allocated_cpu_us"].as_u64()?;
    let hit_wall = wall >= grant["allocated_wall_ns"].as_u64()?;
    if (run["status"] == "succeeded" && (exit_code != 0 || hit_cpu || hit_wall))
        || (manifest["error"] == "component_cpu_limit" && (run["status"] != "failed" || !hit_cpu))
        || (manifest["error"] == "component_wall_limit" && (run["status"] != "failed" || !hit_wall))
    {
        return None;
    }
    Some(Usage { cpu, wall })
}

fn registered_row(run: &Value, arm: Arm, round: usize) -> Result<(Value, Progress)> {
    let status = run["status"].as_str().context("integrity_failed")?;
    let work = run["budget"]["spent_units"]
        .as_u64()
        .context("integrity_failed")?;
    let count = run["attempt_number"].as_u64().context("integrity_failed")?;
    let saved = run["attempts"].as_array().context("integrity_failed")?;
    let active = &run["active_attempt"];
    let manifest = &run["manifest"];
    let grant = &run["definition"]["execution_admission"]["component_campaign"];
    ensure!(
        work <= 1
            && count <= 1
            && run["budget"]["limit_units"] == 1
            && count == saved.len() as u64 + u64::from(!active.is_null()),
        "integrity_failed"
    );
    if !manifest.is_null() {
        ensure!(
            manifest["schema_version"] == 1
                && manifest["scope"] == "synthetic_research_attempt"
                && manifest["synthetic_only"] == true
                && manifest["paid_api_cost_usd"] == 0
                && manifest["work_units"] == work
                && manifest["attempt"] == 1,
            "integrity_failed"
        );
    }
    let progress = match status {
        "awaiting_approval" if work == 0 && count == 0 => Progress::Waiting,
        "queued" if work == 0 && active["attempt"] == 1 => Progress::Waiting,
        "running" if work == 1 && active["attempt"] == 1 => Progress::Running,
        "cancelled" if work == 0 && hash(&run["cancellation"]["sha256"]).is_ok() => {
            Progress::Terminal(Some(Usage::default()))
        }
        "failed" if work == 0 && count == 1 => {
            let known_zero = manifest["started_at"].is_null()
                && matches!(
                    manifest["error"].as_str(),
                    Some(
                        "approval_expired" | "worker_build_mismatch" | "campaign_evidence_mismatch"
                    )
                );
            Progress::Terminal(known_zero.then_some(Usage::default()))
        }
        "interrupted" if count == 1 => Progress::Terminal(None),
        "succeeded" | "blocked" | "failed" if work == 1 && count == 1 => {
            Progress::Terminal(measured(run, arm, grant))
        }
        _ => anyhow::bail!("integrity_failed"),
    };
    let usage = match progress {
        Progress::Waiting => Some(Usage::default()),
        Progress::Running => None,
        Progress::Terminal(usage) => usage,
    };
    Ok((
        json!({"round":round,"status":status,"run_id":run["run_id"],
        "definition_sha256":run["definition_sha256"],"manifest_sha256":run["manifest_sha256"],
        "result_sha256":manifest["result_sha256"],"cancellation_sha256":run["cancellation"]["sha256"],
        "attempt":(count == 1).then_some(1),"work_units":work,
        "allocated_cpu_us":grant["allocated_cpu_us"],"allocated_wall_ns":grant["allocated_wall_ns"],
        "spent_cpu_us":usage.map(|u|u.cpu),"spent_wall_ns":usage.map(|u|u.wall)}),
        progress,
    ))
}

fn empty_row(round: usize, state: &str) -> Value {
    json!({"round":round,"status":state,"run_id":null,"definition_sha256":null,
        "manifest_sha256":null,"result_sha256":null,"cancellation_sha256":null,"attempt":null,"work_units":null,
        "allocated_cpu_us":null,"allocated_wall_ns":null,"spent_cpu_us":null,"spent_wall_ns":null})
}

struct ArmLedger {
    spent: Option<Usage>,
    pending: bool,
    uncertain: bool,
    registered: usize,
    rows: Vec<Value>,
}

impl ArmLedger {
    fn projection(&self, collision: bool) -> Value {
        let remaining = self.spent.map(Usage::remaining);
        let status = if collision {
            "conflict"
        } else if self.uncertain {
            "uncertain"
        } else if self.pending {
            "pending"
        } else if self.registered == ROUNDS {
            "complete"
        } else if remaining.is_some_and(Usage::exhausted) {
            "exhausted"
        } else {
            "ready"
        };
        json!({"status":status,"next_round":(self.registered < ROUNDS).then_some(self.registered + 1),
            "can_submit_next":status == "ready","spent_cpu_us":self.spent.map(|u|u.cpu),"spent_wall_ns":self.spent.map(|u|u.wall),
            "remaining_cpu_us":remaining.map(|u|u.cpu),"remaining_wall_ns":remaining.map(|u|u.wall),"rounds":self.rows})
    }
}

fn arm_ledger(slots: &[Slot], arm: Arm, key: &str, digest: &str) -> Result<ArmLedger> {
    let mut ledger = ArmLedger {
        spent: Some(Usage::default()),
        pending: false,
        uncertain: false,
        registered: 0,
        rows: Vec::with_capacity(ROUNDS),
    };
    for (index, slot) in slots.iter().enumerate() {
        let round = index + 1;
        match slot {
            Slot::Missing => ledger.rows.push(empty_row(round, "not_submitted")),
            Slot::Occupied => ledger.rows.push(empty_row(round, "unavailable")),
            Slot::Registered(run) => {
                ensure!(
                    ledger.registered == index && !ledger.pending && !ledger.uncertain,
                    "integrity_failed"
                );
                let prior = ledger.spent.context("integrity_failed")?;
                let grant = &run["definition"]["execution_admission"]["component_campaign"];
                let instance = hash(&grant["study_instance_sha256"])?;
                ensure!(
                    *grant == allocation(key, digest, instance, arm, round, prior, &ledger.rows),
                    "integrity_failed"
                );
                let (row, progress) = registered_row(run, arm, round)?;
                match progress {
                    Progress::Waiting => ledger.pending = true,
                    Progress::Running => {
                        ledger.pending = true;
                        ledger.spent = None;
                    }
                    Progress::Terminal(usage) => {
                        ledger.spent = usage.and_then(|u| prior.add(u));
                        ledger.uncertain = ledger.spent.is_none();
                    }
                }
                ledger.registered += 1;
                ledger.rows.push(row);
            }
        }
    }
    Ok(ledger)
}

fn identities<'a>(
    slots: &'a [Vec<Slot>; 2],
    owner: &str,
    key: &str,
) -> Result<Option<Identity<'a>>> {
    let mut previous = None;
    for arm in Arm::ALL {
        for (index, slot) in slots[arm.index()].iter().enumerate() {
            if let Slot::Registered(run) = slot {
                let instance = study_instance(owner, key, index + 1)?;
                let actual = identity(&run["definition"], arm, &instance)?;
                if let Some(prior) = &previous {
                    ensure!(*prior == actual, "integrity_failed");
                } else {
                    previous = Some(actual);
                }
            }
        }
    }
    Ok(previous)
}

/// The caller holds the submission's IMMEDIATE transaction until insertion.
pub(crate) fn allocate(
    db: &Connection,
    owner: &str,
    key: &str,
    campaign: &str,
    definition: &Value,
) -> Result<Value> {
    let digest = campaign_digest(owner, campaign)?;
    let (prefix, round, arm) = slot_key(key).context("invalid_input")?;
    ensure!(
        prefix == campaign && definition["fixture"] == arm.fixture(),
        "invalid_input"
    );
    let instance = study_instance(owner, campaign, round)?;
    let candidate = identity(definition, arm, &instance)?;
    let slots = load_slots(db, owner, campaign, &digest)?;
    ensure!(
        !slots
            .iter()
            .flatten()
            .any(|slot| matches!(slot, Slot::Occupied)),
        "idempotency_conflict"
    );
    if let Some(prior) = identities(&slots, owner, campaign)? {
        ensure!(prior.question == candidate.question, "idempotency_conflict");
        ensure!(
            prior.executable == candidate.executable && prior.plan == candidate.plan,
            "version_conflict"
        );
    }
    let arms = [
        arm_ledger(&slots[0], Arm::Baseline, campaign, &digest)?,
        arm_ledger(&slots[1], Arm::Current, campaign, &digest)?,
    ];
    let ledger = &arms[arm.index()];
    ensure!(round > ledger.registered, "idempotency_conflict");
    ensure!(
        round == ledger.registered + 1 && !ledger.pending,
        "campaign_predecessor_incomplete"
    );
    let spent = ledger.spent.context("campaign_usage_unavailable")?;
    ensure!(!spent.remaining().exhausted(), "campaign_budget_exhausted");
    Ok(allocation(
        campaign,
        &digest,
        &instance,
        arm,
        round,
        spent,
        &ledger.rows[..ledger.registered],
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReadRequest {
    campaign_key: String,
}

fn checked_campaign(
    db: &Connection,
    owner: &str,
    key: &str,
    digest: &str,
) -> Result<([ArmLedger; 2], bool)> {
    let slots = load_slots(db, owner, key, digest)?;
    identities(&slots, owner, key)?.context("not_found")?;
    let collision = slots
        .iter()
        .flatten()
        .any(|slot| matches!(slot, Slot::Occupied));
    let baseline = arm_ledger(&slots[0], Arm::Baseline, key, digest)?;
    let current = arm_ledger(&slots[1], Arm::Current, key, digest)?;
    Ok(([baseline, current], collision))
}

/// Recheck the allocation chains under the consumer's existing transaction.
pub(crate) fn check_archived(db: &Connection, owner: &str, key: &str) -> Result<()> {
    let digest = campaign_digest(owner, key)?;
    let (_, collision) = checked_campaign(db, owner, key, &digest)?;
    ensure!(!collision, "integrity_failed");
    Ok(())
}

pub(crate) fn read(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(body.len() <= 2048, "invalid_input");
    let request: ReadRequest = crate::research_service::request_object(body)?;
    let key = &request.campaign_key;
    let digest = campaign_digest(owner, key)?;
    let tx = db.unchecked_transaction()?;
    let ([baseline, current], collision) = checked_campaign(&tx, owner, key, &digest)?;
    let result = json!({"schema_version":1,"scope":"synthetic_ic_component_campaign",
        "policy_version":"fixed-ic-component-campaign-v1","campaign_key":key,"campaign_sha256":digest,
        "limits":{"cpu_us":CPU_US,"wall_ns":WALL_NS,"max_rounds_per_arm":ROUNDS},
        "arms":{"baseline":baseline.projection(collision),"current":current.projection(collision)},
        "read_only":true,"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    tx.commit()?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn body(key: &str, round: usize, arm: Arm) -> Value {
        json!({"idempotency_key":format!("{key}.r{round}.ic_{}",arm.name()),"fixture":arm.fixture(),
            "question":"Fixed isolated campaign tests", "budget_units":1,"component_campaign":key})
    }

    fn report(db: &Connection, owner: &str, key: &str) -> Result<Value> {
        let previous = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let result = read(
            db,
            owner,
            policy::canonical(&json!({"campaign_key":key})).as_bytes(),
        );
        assert_eq!(db.total_changes(), previous);
        db.execute_batch("PRAGMA query_only=OFF").unwrap();
        result
    }

    #[test]
    fn preclaim_cancellation_binds_known_zero_and_preserves_owner_and_arm_scope() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        let key = "zero";
        let arm = Arm::Baseline;
        let draft = research_runs::submit(&mut db, "owner", &body(key, 1, arm)).unwrap();
        assert_eq!(
            report(&db, "other", key).unwrap_err().to_string(),
            "not_found"
        );
        assert!(check_unenrolled_slot(&db, "other", "zero.r1.ic_current").is_ok());
        assert_eq!(
            check_unenrolled_slot(&db, "owner", "zero.r3.ic_current")
                .unwrap_err()
                .to_string(),
            "idempotency_conflict"
        );
        assert_eq!(
            research_runs::submit(&mut db, "owner", &body(key, 2, arm))
                .unwrap_err()
                .to_string(),
            "campaign_predecessor_incomplete"
        );
        let pending = report(&db, "owner", key).unwrap();
        assert_eq!(pending["arms"]["baseline"]["status"], "pending");
        assert_eq!(pending["arms"]["baseline"]["spent_cpu_us"], 0);
        assert_eq!(pending["arms"]["current"]["status"], "ready");
        assert!(research_runs::submit(&mut db, "owner", &body(key, 1, Arm::Current)).is_ok());

        research_runs::cancel(
            &mut db,
            "owner",
            draft["run_id"].as_str().unwrap(),
            draft["definition_sha256"].as_str().unwrap(),
            0,
        )
        .unwrap();
        let ready = report(&db, "owner", key).unwrap();
        let first = &ready["arms"]["baseline"]["rounds"][0];
        assert_eq!(ready["arms"]["baseline"]["status"], "ready");
        assert_eq!(first["status"], "cancelled");
        assert!(first["manifest_sha256"].is_null());
        assert!(hash(&first["cancellation_sha256"]).is_ok());
        assert_eq!(first["spent_wall_ns"], 0);
        let next = research_runs::submit(&mut db, "owner", &body(key, 2, arm)).unwrap();
        let binding = &next["definition"]["execution_admission"]["component_campaign"];
        assert_eq!(binding["allocated_cpu_us"], CPU_US);
        assert_eq!(binding["allocated_wall_ns"], WALL_NS);
        assert_eq!(
            binding["prior_evidence_sha256"],
            policy::digest(&json!([first]))
        );
        assert!(check_archived(&db, "owner", key).is_ok());
    }

    fn worker_archive(grant: Value, status: &str, error: &str, cpu: u64, wall: u64) -> Value {
        json!({"status":status,"run_id":"a".repeat(32),"definition_sha256":"b".repeat(64),
            "manifest_sha256":"c".repeat(64),"attempt_number":1,"active_attempt":null,"attempts":[{}],
            "budget":{"limit_units":1,"spent_units":1,"reserved_units":0},
            "definition":{"execution_admission":{"component_campaign":grant,
                "component_plan":{"arms":{"current":{"worker_sha256":"d".repeat(64)}}}}},
            "manifest":{"schema_version":1,"scope":"synthetic_research_attempt","status":status,"error":error,
                "work_units":1,"started_at":1,"attempt":1,"synthetic_only":true,"paid_api_cost_usd":0,
                "resource_usage":{"schema_version":1,"method":"linux_rusage_thread_wait4",
                    "subprocesses":[{"sequence":1,"worker_sha256":"d".repeat(64),"state":"exited","exit_code":-9,
                        "reason":null,"user_cpu_us":cpu,"system_cpu_us":0,"wall_ns":wall}]}}})
    }

    #[test]
    fn exact_limit_charges_failure_and_unverified_or_overflowing_samples_block_next() {
        let arm = Arm::Current;
        let digest = campaign_digest("owner", "bounds").unwrap();
        let instance = study_instance("owner", "bounds", 1).unwrap();
        let initial = allocation("bounds", &digest, &instance, arm, 1, Usage::default(), &[]);
        let inspect = |run| {
            arm_ledger(
                &[Slot::Registered(run), Slot::Missing, Slot::Missing],
                arm,
                "bounds",
                &digest,
            )
            .unwrap()
            .projection(false)
        };
        for (error, cpu, wall) in [
            ("component_cpu_limit", CPU_US, 1_000_000),
            ("component_wall_limit", 1_000, WALL_NS),
        ] {
            let accepted = inspect(worker_archive(initial.clone(), "failed", error, cpu, wall));
            assert_eq!(accepted["status"], "exhausted");
            assert_eq!(accepted["rounds"][0]["spent_cpu_us"], cpu);
            assert_eq!(accepted["rounds"][0]["spent_wall_ns"], wall);
            assert_eq!(accepted["can_submit_next"], false);
            let dishonest = inspect(worker_archive(
                initial.clone(),
                "failed",
                error,
                cpu - 1,
                wall - 1,
            ));
            assert_eq!(dishonest["status"], "uncertain");
            assert!(dishonest["remaining_cpu_us"].is_null());
        }
        let mut overflow = worker_archive(initial.clone(), "failed", "worker_failed", u64::MAX, 12);
        overflow["manifest"]["resource_usage"]["subprocesses"][0]["system_cpu_us"] = json!(1);
        let unknown = inspect(overflow);
        assert_eq!(unknown["status"], "uncertain");
        assert!(unknown["spent_cpu_us"].is_null());
        let interrupted = inspect(worker_archive(
            initial,
            "interrupted",
            "service_restarted",
            90,
            100,
        ));
        assert_eq!(interrupted["status"], "uncertain");
        assert!(interrupted["spent_wall_ns"].is_null());
    }

    #[test]
    fn archive_rechecks_frozen_remaining_against_ordered_terminal_evidence() {
        let key = "evidence";
        let arm = Arm::Current;
        let digest = campaign_digest("owner", key).unwrap();
        let first_instance = study_instance("owner", key, 1).unwrap();
        let first_grant = allocation(key, &digest, &first_instance, arm, 1, Usage::default(), &[]);
        let prior = Usage {
            cpu: 1_000,
            wall: 2_000,
        };
        let first = worker_archive(
            first_grant,
            "failed",
            "worker_failed",
            prior.cpu,
            prior.wall,
        );
        let evidence = registered_row(&first, arm, 1).unwrap().0;
        let next_instance = study_instance("owner", key, 2).unwrap();
        let next_grant = allocation(key, &digest, &next_instance, arm, 2, prior, &[evidence]);
        assert_eq!(next_grant["allocated_cpu_us"], CPU_US - prior.cpu);
        assert_eq!(next_grant["allocated_wall_ns"], WALL_NS - prior.wall);
        let second = worker_archive(next_grant, "failed", "worker_failed", 4, 8);
        let slots = [
            Slot::Registered(first.clone()),
            Slot::Registered(second.clone()),
            Slot::Missing,
        ];
        let ledger = arm_ledger(&slots, arm, key, &digest)
            .unwrap()
            .projection(false);
        assert_eq!(ledger["spent_cpu_us"], prior.cpu + 4);
        assert_eq!(ledger["spent_wall_ns"], prior.wall + 8);
        let mut tampered = second;
        tampered["definition"]["execution_admission"]["component_campaign"]
            ["prior_evidence_sha256"] = json!("f".repeat(64));
        assert!(arm_ledger(
            &[
                Slot::Registered(first),
                Slot::Registered(tampered),
                Slot::Missing
            ],
            arm,
            key,
            &digest
        )
        .is_err());
    }

    #[test]
    fn concurrent_idempotent_registration_keeps_one_round() {
        use std::{
            sync::{Arc, Barrier},
            thread,
            time::Duration,
        };
        let temporary = tempfile::tempdir().unwrap();
        let path = temporary.path().join("campaign.sqlite3");
        let db = Connection::open(&path).unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        let barrier = Arc::new(Barrier::new(2));
        let submit = |barrier: Arc<Barrier>| {
            let path = path.clone();
            thread::spawn(move || {
                let mut db = Connection::open(path).unwrap();
                db.busy_timeout(Duration::from_secs(5)).unwrap();
                barrier.wait();
                research_runs::submit(&mut db, "owner", &body("parallel", 1, Arm::Current)).unwrap()
            })
        };
        let first = submit(barrier.clone());
        let second = submit(barrier);
        let first = first.join().unwrap();
        let second = second.join().unwrap();
        assert_eq!(first["run_id"], second["run_id"]);
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM runs", [], |row| row.get::<_, u64>(0))
                .unwrap(),
            1
        );
        let view = report(&db, "owner", "parallel").unwrap();
        assert_eq!(view["arms"]["current"]["status"], "pending");
        assert_eq!(view["arms"]["current"]["next_round"], 2);
    }
}
