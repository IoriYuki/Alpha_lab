//! Read the two approved, archived IC component attempts without replaying either arm.
use crate::{component_campaign, policy, research_component as component, research_runs};
use anyhow::{ensure, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

// This byte identity belongs to the archived v1 input, independently of future wrappers.
const PANEL_SHA: &str = "04b81fe375e48a6daf9cf2dced2f8dd132026e3f6dff98e7c96e890e63bb18e7";
const V1_CURRENT_WORKER: &str = "f5ae27955e1ec49a6ba92bdeea6e4525b037db2dbfade8efa87358a28a673c77";
const V1_SOURCE_PINS: &str = "949754b9212d5edf85cc8d15037522520c9d92eca7eb34939d82bef3f35cf32e";
const RESOURCE_METHOD: &str = "linux_rusage_thread_wait4";
const VERSIONED_SOURCE_COUNT: usize = 6;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Protocol {
    V1,
    V2,
}

impl Protocol {
    fn archived(plan: &Value) -> Result<Self> {
        match plan["policy_version"].as_str() {
            Some("fixed-ic-component-v1") => Ok(Self::V1),
            Some("fixed-ic-component-v2") => Ok(Self::V2),
            _ => anyhow::bail!("integrity_failed"),
        }
    }

    fn report_version(self) -> &'static str {
        match self {
            Self::V1 => "fixed-ic-component-comparison-v1",
            Self::V2 => "fixed-ic-component-comparison-v2",
        }
    }
}

struct Arm {
    role: &'static str,
    key_suffix: &'static str,
    fixture: &'static str,
}

const ARMS: [Arm; 2] = [
    Arm {
        role: "baseline",
        key_suffix: "ic_baseline",
        fixture: "component_baseline_v1",
    },
    Arm {
        role: "current",
        key_suffix: "ic_current",
        fixture: "component_current_v1",
    },
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    study_key: String,
}

enum Slot {
    Missing,
    Occupied,
    Registered(Value),
}

fn lookup(db: &Connection, owner: &str, key: &str, arm: &Arm) -> Result<Slot> {
    let found: Option<(String, Option<String>)> = db
        .query_row(
            "SELECT id,json_extract(definition,'$.fixture') FROM runs WHERE owner=? AND idem=?",
            params![owner, format!("{key}.{}", arm.key_suffix)],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    match found {
        None => Ok(Slot::Missing),
        Some((id, fixture)) if fixture.as_deref() == Some(arm.fixture) => Ok(Slot::Registered(
            research_runs::read_receipt(db, owner, &id)?,
        )),
        Some(_) => Ok(Slot::Occupied),
    }
}

fn hash(value: &Value) -> Option<&str> {
    value.as_str().filter(|text| {
        text.len() == 64
            && text
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    })
}

fn checked_plan<'a>(run: &'a Value, arm: &Arm, instance: &str) -> Result<(&'a Value, Protocol)> {
    let definition = &run["definition"];
    let admission = &definition["execution_admission"];
    let plan = &admission["component_plan"];
    let protocol = Protocol::archived(plan)?;
    let code = &definition["code"];
    let executor = &code["manifest"]["executable"];
    let binary_sha = hash(&executor["sha256"]).context("integrity_failed")?;
    ensure!(
        definition["fixture"] == arm.fixture
            && definition["synthetic_only"] == true
            && definition["research_validated"] == false
            && definition["deployment_permitted"] == false
            && executor["kind"] == "running_linux_executable_bytes"
            && code["sha256"] == policy::digest(&code["manifest"])
            && admission["scope"] == "explicit_builtin_synthetic_recipe"
            && admission["units_per_attempt"] == 1
            && admission["requires_store_approval_and_budget_reservation"] == true
            && admission["scientific_execution_permitted"] == false
            && admission["study_instance_sha256"] == instance
            && admission["component_plan_sha256"] == policy::digest(plan),
        "integrity_failed"
    );
    // Keep the original v1 wire shape even when the running binary writes v2.
    // Local wrapper bytes may vary between builds with the same protocol.
    let mut expected =
        component::plan(binary_sha).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    if protocol == Protocol::V1 {
        expected["policy_version"] = json!("fixed-ic-component-v1");
        expected["executor"]["method"] = json!("fixed_python.run");
        expected
            .as_object_mut()
            .context("integrity_failed")?
            .remove("worker_limits");
    }
    let baseline_worker =
        hash(&plan["arms"]["baseline"]["worker_sha256"]).context("integrity_failed")?;
    expected["arms"]["baseline"]["worker_sha256"] = json!(baseline_worker);
    expected["arms"]["current"]["worker_sha256"] = json!(V1_CURRENT_WORKER);
    expected["input"]["sha256"] = json!(PANEL_SHA);
    expected["input"]["bytes"] = plan["input"]["bytes"].clone();
    let sources = plan["sources"].as_array().context("integrity_failed")?;
    let expected_sources = expected["sources"]
        .as_array_mut()
        .context("integrity_failed")?;
    let code_sources = code["manifest"]["embedded_source_manifest"]
        .as_array()
        .context("integrity_failed")?;
    let versioned = sources
        .get(..VERSIONED_SOURCE_COUNT)
        .context("integrity_failed")?;
    ensure!(
        sources.len() == expected_sources.len()
            && policy::digest(&json!(versioned)) == V1_SOURCE_PINS,
        "integrity_failed"
    );
    for (source, reference) in sources.iter().zip(expected_sources) {
        let sha = hash(&source["sha256"]).context("integrity_failed")?;
        let size = source["bytes"].as_u64().context("integrity_failed")?;
        let code_source = json!({"path":source["path"],"sha256":sha});
        ensure!(
            source.as_object().is_some_and(|fields| fields.len() == 3)
                && (1..=262_144).contains(&size)
                && source["path"] == reference["path"]
                && code_sources
                    .iter()
                    .filter(|entry| entry["path"] == source["path"])
                    .eq(std::iter::once(&code_source)),
            "integrity_failed"
        );
        *reference = source.clone();
    }
    ensure!(*plan == expected, "integrity_failed");
    checked_panel(definition, plan)?;
    let mut transformation =
        component::transformation(arm.role).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    transformation["component_plan_version"] = plan["policy_version"].clone();
    transformation["worker_sha256"] = plan["arms"][arm.role]["worker_sha256"].clone();
    let recipe = json!({"id":arm.fixture,"version":1,"calculator":"research_component::evaluate",
        "inputs_sha256":definition["inputs"]["sha256"],"transformation":transformation});
    ensure!(
        definition["recipe"] == json!({"manifest":recipe,"sha256":policy::digest(&recipe)}),
        "integrity_failed"
    );
    Ok((plan, protocol))
}

fn checked_panel(definition: &Value, plan: &Value) -> Result<()> {
    let documents = &definition["inputs"]["documents"];
    let entries = documents.as_array().context("integrity_failed")?;
    ensure!(
        entries.len() == 1 && definition["inputs"]["sha256"] == policy::digest(documents),
        "integrity_failed"
    );
    let panel = &entries[0];
    let original = panel["content"].as_str().context("integrity_failed")?;
    let size = original.len();
    ensure!(
        size <= 65_536
            && policy::hash(original.as_bytes()) == PANEL_SHA
            && plan["input"]
                == json!({"slot":"panel","source":component::PANEL_SOURCE,"sha256":PANEL_SHA,"bytes":size})
            && *panel
                == json!({"slot":"panel","source":component::PANEL_SOURCE,"sha256":PANEL_SHA,
                "embedded_source_sha256":PANEL_SHA,"bytes":size,"encoding":"utf-8","content":original}),
        "integrity_failed"
    );
    Ok(())
}

fn checked_campaign(
    run: &Value,
    arm: &Arm,
    owner: &str,
    study_key: &str,
    instance: &str,
    protocol: Protocol,
) -> Result<Option<Value>> {
    let Some(binding) = run["definition"]["execution_admission"].get("component_campaign") else {
        return Ok(None);
    };
    ensure!(protocol == Protocol::V2, "integrity_failed");
    component_campaign::validate_binding(binding, arm.fixture, instance)
        .map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    let key = binding["campaign_key"]
        .as_str()
        .context("integrity_failed")?;
    let round = binding["round"].as_u64().context("integrity_failed")?;
    ensure!(
        study_key == format!("{key}.r{round}")
            && binding["campaign_sha256"]
                == component_campaign::campaign_digest(owner, key)
                    .map_err(|_| anyhow::anyhow!("integrity_failed"))?,
        "integrity_failed"
    );
    Ok(Some(
        json!({"schema_version":1,"scope":"synthetic_ic_component_campaign_pair",
        "campaign_key":key,"campaign_sha256":binding["campaign_sha256"],"round":round}),
    ))
}

fn checked_pair_campaign(
    baseline: &Slot,
    current: &Slot,
    owner: &str,
    study_key: &str,
    instance: &str,
    protocol: Protocol,
) -> Result<Option<Value>> {
    let mut shared: Option<Option<Value>> = None;
    for (arm, slot) in ARMS.iter().zip([baseline, current]) {
        if let Slot::Registered(run) = slot {
            let campaign = checked_campaign(run, arm, owner, study_key, instance, protocol)?;
            if let Some(prior) = &shared {
                ensure!(*prior == campaign, "integrity_failed");
            } else {
                shared = Some(campaign);
            }
        }
    }
    shared.context("not_found")
}

// Campaign allocations are frozen in the approved definition. The underlying
// component plan keeps its single-worker ceilings; it is not the effective
// remaining allowance of a later campaign round.
fn allocated_grant(run: &Value, plan: &Value) -> Option<Value> {
    let admission = &run["definition"]["execution_admission"];
    if let Some(binding) = admission.get("component_campaign") {
        if Protocol::archived(plan).ok()? != Protocol::V2 {
            return None;
        }
        component_campaign::validate_binding(
            binding,
            run["definition"]["fixture"].as_str()?,
            admission["study_instance_sha256"].as_str()?,
        )
        .ok()?;
        Some(json!({"cpu_us":binding["allocated_cpu_us"],"wall_ns":binding["allocated_wall_ns"]}))
    } else {
        let limits = &plan["worker_limits"];
        Some(
            json!({"cpu_us":limits["cpu_seconds"].as_u64()?.checked_mul(1_000_000)?,
            "wall_ns":limits["wall_seconds"].as_u64()?.checked_mul(1_000_000_000)?}),
        )
    }
}

#[derive(Serialize)]
struct Period {
    decision_utc_s: u64,
    label_end_utc_s: u64,
    sample_size: u64,
    pearson_ic: f64,
    rank_ic: f64,
}

fn periods(result: &Value) -> Option<Vec<Period>> {
    let originals = result["periods"].as_array()?;
    let expected = component::periods();
    let expected = expected.as_array()?;
    if originals.len() != expected.len() {
        return None;
    }
    let ic = |value: &Value| value.as_f64().filter(|value| (-1.0..=1.0).contains(value));
    originals
        .iter()
        .zip(expected)
        .map(|(row, expected)| {
            if row.as_object()?.len() != 5
                || row["decision_utc_s"] != expected["decision_utc_s"]
                || row["label_end_utc_s"] != expected["label_end_utc_s"]
                || row["sample_size"] != expected["sample_size"]
            {
                return None;
            }
            Some(Period {
                decision_utc_s: expected["decision_utc_s"].as_u64()?,
                label_end_utc_s: expected["label_end_utc_s"].as_u64()?,
                sample_size: expected["sample_size"].as_u64()?,
                pearson_ic: ic(&row["pearson_ic"])?,
                rank_ic: ic(&row["rank_ic"])?,
            })
        })
        .collect()
}

fn difference(baseline: &[Period], current: &[Period]) -> (Vec<Value>, bool) {
    let direction = |value: f64| i8::from(value > 0.0) - i8::from(value < 0.0);
    let compare = |old: f64, new: f64| {
        let delta = (old - new).abs();
        let same = direction(old) == direction(new);
        (
            json!({"baseline":old,"current":new,"absolute_difference":delta,"direction_match":same}),
            delta <= component::TOLERANCE,
        )
    };
    let mut matched = true;
    let rows = baseline
        .iter()
        .zip(current)
        .map(|(old, new)| {
            let (pearson, pearson_match) = compare(old.pearson_ic, new.pearson_ic);
            let (rank, rank_match) = compare(old.rank_ic, new.rank_ic);
            matched &= pearson_match && rank_match;
            json!({"decision_utc_s":old.decision_utc_s,"label_end_utc_s":old.label_end_utc_s,
            "sample_size":old.sample_size,"pearson_ic":pearson,"rank_ic":rank})
        })
        .collect();
    (rows, matched)
}

fn budget(run: &Value) -> Result<Value> {
    let budget = &run["budget"];
    let spent = budget["spent_units"].as_u64().context("integrity_failed")?;
    let reserved = budget["reserved_units"]
        .as_u64()
        .context("integrity_failed")?;
    let count = run["attempt_number"].as_u64().context("integrity_failed")?;
    let attempts = run["attempts"].as_array().context("integrity_failed")?;
    let active = &run["active_attempt"];
    ensure!(
        count <= 1
            && budget["limit_units"] == 1
            && run["definition"]["budget_units"] == 1
            && spent.checked_add(reserved).is_some_and(|total| total <= 1)
            && count == attempts.len() as u64 + u64::from(!active.is_null())
            && run["costs"]
                == json!({"currency":"USD","paid_api_cost":0,"work_unit":"fixed_synthetic_invocation"}),
        "integrity_failed"
    );
    if let Some(attempt) = attempts.first() {
        let manifest = &attempt["manifest"];
        ensure!(
            attempt["attempt"] == 1
                && attempt["spent_units"] == spent
                && manifest["schema_version"] == 1
                && manifest["scope"] == "synthetic_research_attempt"
                && manifest["paid_api_cost_usd"] == 0
                && manifest["synthetic_only"] == true,
            "integrity_failed"
        );
    }
    let consistent = match run["status"].as_str() {
        Some("awaiting_approval") => count == 0 && spent == 0 && reserved == 0,
        Some("queued") => count == 1 && spent == 0 && reserved == 1 && active["attempt"] == 1,
        Some("running") => count == 1 && spent == 1 && reserved == 0 && active["attempt"] == 1,
        Some("succeeded" | "blocked") => attempts.len() == 1 && spent == 1 && reserved == 0,
        Some("failed" | "interrupted") => attempts.len() == 1 && reserved == 0,
        Some("cancelled") => active.is_null() && spent == 0 && reserved == 0,
        _ => false,
    };
    ensure!(consistent, "integrity_failed");
    Ok(budget.clone())
}

fn resource_usage(run: &Value) -> Option<Value> {
    let manifest = &run["manifest"];
    let usage = &manifest["resource_usage"];
    if manifest["work_units"] != 1
        || manifest["started_at"].as_u64().is_none()
        || !matches!(
            manifest["status"].as_str(),
            Some("succeeded" | "blocked" | "failed")
        )
        || usage["schema_version"] != 1
        || usage["method"] != RESOURCE_METHOD
    {
        return None;
    }
    let wall = usage["wall_ns"].as_u64()?;
    let cpu = match usage.get("total_cpu_us")? {
        Value::Null => None,
        value => Some(value.as_u64()?),
    };
    Some(json!({"method":RESOURCE_METHOD,"wall_ns":wall,"total_cpu_us":cpu}))
}

fn reaped_worker<'a>(run: &'a Value, arm: &Arm, plan: &Value) -> Option<&'a Value> {
    let [worker] = run["manifest"]["resource_usage"]["subprocesses"]
        .as_array()?
        .as_slice()
    else {
        return None;
    };
    (worker["worker_sha256"] == plan["arms"][arm.role]["worker_sha256"]
        && worker["state"] == "exited")
        .then_some(worker)
}

fn worker_cpu_us(worker: &Value) -> Option<u64> {
    worker["user_cpu_us"]
        .as_u64()?
        .checked_add(worker["system_cpu_us"].as_u64()?)
}

fn reached_limit(worker: &Value, run: &Value, plan: &Value, code: &str) -> Option<bool> {
    let limits = allocated_grant(run, plan)?;
    match code {
        "component_cpu_limit" => Some(worker_cpu_us(worker)? >= limits["cpu_us"].as_u64()?),
        "component_wall_limit" => Some(worker["wall_ns"].as_u64()? >= limits["wall_ns"].as_u64()?),
        _ => None,
    }
}

fn reason<'a>(
    status: &'a str,
    run: &'a Value,
    arm: &Arm,
    plan: &Value,
    protocol: Protocol,
) -> Result<&'a str> {
    Ok(match run["error"].as_str() {
        Some(code @ ("component_cpu_limit" | "component_wall_limit")) => {
            ensure!(
                protocol == Protocol::V2
                    && status == "failed"
                    && run["manifest"]["error"] == code
                    && resource_usage(run).is_some()
                    && reaped_worker(run, arm, plan).is_some_and(|worker| {
                        worker["sequence"] == 1
                            && worker["exit_code"].as_i64().is_some()
                            && reached_limit(worker, run, plan, code) == Some(true)
                    }),
                "integrity_failed"
            );
            code
        }
        Some("campaign_evidence_mismatch") => {
            ensure!(
                protocol == Protocol::V2
                    && run["definition"]["execution_admission"]
                        .get("component_campaign")
                        .is_some()
                    && allocated_grant(run, plan).is_some()
                    && status == "failed"
                    && run["manifest"]["status"] == "failed"
                    && run["manifest"]["error"] == "campaign_evidence_mismatch"
                    && run["manifest"]["work_units"] == 0
                    && run["manifest"]["started_at"].is_null()
                    && run["manifest"]["result_sha256"].is_null()
                    && run["result"].is_null(),
                "integrity_failed"
            );
            "campaign_evidence_mismatch"
        }
        Some("approval_expired") => "approval_expired",
        Some("worker_build_mismatch") => "worker_build_mismatch",
        Some("lease_expired") => "lease_expired",
        Some("worker_failed") => "worker_failed",
        Some("service_restarted") => "service_restarted",
        Some("owner_cancelled") => "owner_cancelled",
        _ => status,
    })
}

fn checked_result(run: &Value, arm: &Arm, plan: &Value) -> Option<Vec<Period>> {
    let result = &run["result"];
    let pin = &plan["arms"][arm.role];
    if result.as_object()?.len() != 15
        || result["schema_version"] != 1
        || result["scope"] != component::SCOPE
        || result["status"] != "computed"
        || result["arm"] != arm.role
        || result["engine"] != component::ENGINE
        || result["engine_commit"] != pin["engine_commit"]
        || result["worker_sha256"] != pin["worker_sha256"]
        || result["input_sha256"] != PANEL_SHA
        || result["runtime"] != plan["runtime"]
        || result["synthetic_only"] != true
        || result["research_validated"] != false
        || result["deployment_permitted"] != false
        || result["full_rdagent_workflow_executed"] != false
    {
        return None;
    }
    let expected_coverage = if arm.role == "baseline" {
        json!({"component":pin["coverage_component"],"rdagent_index_jaccard":1.0,"expected_rows":6,"candidate_rows":6,
            "expected_duplicate_rows":0,"candidate_duplicate_rows":0,"missing_keys":0,"extra_keys":0,"exact_unique_roster_match":true})
    } else {
        Value::Null
    };
    if result["coverage"] != expected_coverage {
        return None;
    }
    let bounded = Protocol::archived(plan).ok()? == Protocol::V2;
    if bounded || run["manifest"].get("resource_usage").is_some() {
        let worker = reaped_worker(run, arm, plan)?;
        if worker["exit_code"] != 0 {
            return None;
        }
        if bounded {
            resource_usage(run)?;
            if worker["sequence"] != 1
                || worker["reason"] != Value::Null
                || reached_limit(worker, run, plan, "component_cpu_limit") != Some(false)
                || reached_limit(worker, run, plan, "component_wall_limit") != Some(false)
            {
                return None;
            }
        }
    }
    periods(result)
}

fn row(
    slot: &Slot,
    arm: &Arm,
    plan: &Value,
    protocol: Protocol,
    enrolled: bool,
) -> Result<(Value, Option<Vec<Period>>)> {
    let mut row = json!({"fixture":arm.fixture,"status":"not_submitted","reason":"not_submitted",
        "run_id":null,"attempt":null,"definition_sha256":null,"manifest_sha256":null,"result_sha256":null,
        "engine_commit":null,"worker_sha256":null,"budget":null,"resource_usage":null,"periods":null});
    if enrolled {
        row["allocated_grant"] = Value::Null;
    }
    let run = match slot {
        Slot::Missing => return Ok((row, None)),
        Slot::Occupied => {
            row["status"] = json!("unavailable");
            row["reason"] = json!("key_occupied");
            return Ok((row, None));
        }
        Slot::Registered(run) => run,
    };
    if enrolled {
        row["allocated_grant"] = allocated_grant(run, plan).context("integrity_failed")?;
    }
    row["budget"] = budget(run)?;
    let status = run["status"].as_str().context("integrity_failed")?;
    row["status"] = json!(status);
    row["run_id"] = run["run_id"].clone();
    row["definition_sha256"] = run["definition_sha256"].clone();
    row["attempt"] = if run["attempt_number"] == 1 {
        json!(1)
    } else {
        Value::Null
    };
    row["manifest_sha256"] = run["manifest_sha256"].clone();
    row["result_sha256"] = run["manifest"]["result_sha256"].clone();
    row["resource_usage"] = json!(resource_usage(run));
    if status != "succeeded" {
        row["reason"] = json!(reason(status, run, arm, plan, protocol)?);
        return Ok((row, None));
    }
    let Some(periods) = checked_result(run, arm, plan) else {
        row["reason"] = json!("result_contract_mismatch");
        return Ok((row, None));
    };
    row["reason"] = Value::Null;
    row["engine_commit"] = plan["arms"][arm.role]["engine_commit"].clone();
    row["worker_sha256"] = plan["arms"][arm.role]["worker_sha256"].clone();
    row["periods"] = json!(periods);
    Ok((row, Some(periods)))
}

pub(crate) fn read(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(
        body.len() <= 2048 && crate::workspace::owner_valid(owner),
        "invalid_input"
    );
    let request: Request = crate::research_service::request_object(body)?;
    let instance = research_runs::component_instance_digest(owner, &request.study_key)?;
    let tx = db.unchecked_transaction()?;
    let baseline = lookup(&tx, owner, &request.study_key, &ARMS[0])?;
    let current = lookup(&tx, owner, &request.study_key, &ARMS[1])?;
    let mut shared = None;
    for (arm, slot) in ARMS.iter().zip([&baseline, &current]) {
        if let Slot::Registered(run) = slot {
            let (plan, protocol) = checked_plan(run, arm, &instance)?;
            let question = run["definition"]["question"]
                .as_str()
                .context("integrity_failed")?;
            if let Some(prior) = shared {
                ensure!(prior == (plan, protocol, question), "integrity_failed");
            } else {
                shared = Some((plan, protocol, question));
            }
        }
    }
    let (plan, protocol, _) = shared.context("not_found")?;
    let campaign = checked_pair_campaign(
        &baseline,
        &current,
        owner,
        &request.study_key,
        &instance,
        protocol,
    )?;
    if let Some(campaign) = &campaign {
        component_campaign::check_archived(
            &tx,
            owner,
            campaign["campaign_key"]
                .as_str()
                .context("integrity_failed")?,
        )?;
    }
    let (baseline_row, baseline_metrics) =
        row(&baseline, &ARMS[0], plan, protocol, campaign.is_some())?;
    let (current_row, current_metrics) =
        row(&current, &ARMS[1], plan, protocol, campaign.is_some())?;
    let (status, reason, periods) = match (baseline_metrics, current_metrics) {
        (Some(baseline), Some(current)) => {
            let (diff, matches) = difference(&baseline, &current);
            (
                if matches { "matched" } else { "mismatched" },
                (!matches).then_some("metrics_differ"),
                Some(diff),
            )
        }
        _ => ("incomplete", Some("arms_incomplete"), None),
    };
    let used = |field: &str| {
        [&baseline_row, &current_row]
            .iter()
            .filter_map(|row| row["budget"][field].as_u64())
            .sum::<u64>()
    };
    let mut response = json!({
        "schema_version":1,"scope":"synthetic_ic_component_comparison","policy_version":protocol.report_version(),
        "status":status,"reason":reason,"study_key":request.study_key,"study_instance_sha256":instance,
        "plan_sha256":policy::digest(plan),"input_sha256":PANEL_SHA,"absolute_tolerance":component::TOLERANCE,
        "budget":{"limit_units":2,"reserved_units":used("reserved_units"),"spent_units":used("spent_units"),"retries":0},
        "arms":{"baseline":baseline_row,"current":current_row},"periods":periods,
        "costs":{"model_calls":0,"paid_api_cost_usd":0,"data_downloads":0},
        "read_only":true,"full_rdagent_workflow_executed":false,"synthetic_only":true,
        "research_validated":false,"deployment_permitted":false
    });
    if protocol == Protocol::V2 {
        response["worker_limits"] = plan["worker_limits"].clone();
    }
    if let Some(campaign) = campaign {
        response["policy_version"] = json!("fixed-ic-component-comparison-v3");
        response["campaign"] = campaign;
    }
    tx.commit()?;
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(&research_runs::cancellation_schema())
            .unwrap();
        db
    }

    fn submit(db: &mut Connection, owner: &str, key: &str, fixture: &str) -> Value {
        research_runs::submit(db, owner, &json!({"idempotency_key":key,
            "question":"Compare the predeclared IC component outputs.","fixture":fixture,"budget_units":1})).unwrap()
    }

    fn report(db: &Connection, owner: &str, key: &str) -> Result<Value> {
        let before = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let body = policy::canonical(&json!({"study_key":key}));
        let response = read(db, owner, body.as_bytes());
        assert_eq!(db.total_changes(), before);
        db.execute_batch("PRAGMA query_only=OFF").unwrap();
        response
    }

    fn approve(db: &mut Connection, run: &Value) {
        research_runs::approve(
            db,
            "owner",
            run["run_id"].as_str().unwrap(),
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
    }

    fn enroll(db: &mut Connection, key: &str, round: u64, arm: &Arm) -> Value {
        research_runs::submit(
            db,
            "owner",
            &json!({
                "idempotency_key":format!("{key}.r{round}.{}",arm.key_suffix),
                "question":"Compare the predeclared IC component outputs.",
                "fixture":arm.fixture,"budget_units":1,"component_campaign":key,
            }),
        )
        .unwrap()
    }

    #[test]
    fn campaign_reports_frozen_grants_and_missing_arms_without_worker_execution() {
        let mut db = database();
        let run = enroll(&mut db, "campaign", 1, &ARMS[0]);
        let binding = &run["definition"]["execution_admission"]["component_campaign"];
        let pending = report(&db, "owner", "campaign.r1").unwrap();
        assert_eq!(
            pending["policy_version"],
            "fixed-ic-component-comparison-v3"
        );
        assert_eq!(
            pending["campaign"],
            json!({"schema_version":1,
            "scope":"synthetic_ic_component_campaign_pair","campaign_key":"campaign",
            "campaign_sha256":binding["campaign_sha256"],"round":1})
        );
        assert_eq!(
            pending["arms"]["baseline"]["allocated_grant"],
            json!({"cpu_us":5_000_000,"wall_ns":15_000_000_000_u64})
        );
        assert!(pending["arms"]["current"]["allocated_grant"].is_null());
        assert!(pending["periods"].is_null());
        assert_eq!(pending["arms"]["baseline"]["status"], "awaiting_approval");
        assert_eq!(pending["budget"]["spent_units"], 0);
        assert_eq!(
            report(&db, "other", "campaign.r1").unwrap_err().to_string(),
            "not_found"
        );

        submit(
            &mut db,
            "owner",
            "standalone.ic_current",
            "component_current_v1",
        );
        let standalone = report(&db, "owner", "standalone").unwrap();
        assert_eq!(
            standalone["policy_version"],
            "fixed-ic-component-comparison-v2"
        );
        assert!(standalone.get("campaign").is_none());
        for arm in &ARMS {
            assert!(standalone["arms"][arm.role]
                .get("allocated_grant")
                .is_none());
        }
    }

    #[test]
    fn campaign_pair_rejects_mixed_enrollment_rounds_and_owner_bindings() {
        let mut db = database();
        let baseline = enroll(&mut db, "bound", 1, &ARMS[0]);
        let current = enroll(&mut db, "bound", 1, &ARMS[1]);
        let instance = research_runs::component_instance_digest("owner", "bound.r1").unwrap();
        let check = |left: Value, right: Value| {
            checked_pair_campaign(
                &Slot::Registered(left),
                &Slot::Registered(right),
                "owner",
                "bound.r1",
                &instance,
                Protocol::V2,
            )
        };
        assert!(check(baseline.clone(), current.clone()).unwrap().is_some());
        let mut standalone = current.clone();
        standalone["definition"]["execution_admission"]
            .as_object_mut()
            .unwrap()
            .remove("component_campaign");
        assert_eq!(
            check(baseline.clone(), standalone).unwrap_err().to_string(),
            "integrity_failed"
        );
        for (field, value) in [
            ("campaign_key", json!("other")),
            (
                "campaign_sha256",
                json!(component_campaign::campaign_digest("other", "bound").unwrap()),
            ),
            ("round", json!(2)),
            ("allocated_cpu_us", json!(0)),
            ("allocated_wall_ns", json!(15_000_000_001_u64)),
        ] {
            let mut altered = current.clone();
            altered["definition"]["execution_admission"]["component_campaign"][field] = value;
            assert_eq!(
                check(baseline.clone(), altered).unwrap_err().to_string(),
                "integrity_failed"
            );
        }
        assert!(checked_campaign(
            &baseline,
            &ARMS[0],
            "owner",
            "bound.r1",
            &instance,
            Protocol::V1
        )
        .is_err());

        let plan = &baseline["definition"]["execution_admission"]["component_plan"];
        let mut failed = baseline.clone();
        failed["error"] = json!("campaign_evidence_mismatch");
        failed["manifest"] = json!({"status":"failed","error":"campaign_evidence_mismatch",
            "work_units":0,"started_at":null,"result_sha256":null});
        assert_eq!(
            reason("failed", &failed, &ARMS[0], plan, Protocol::V2).unwrap(),
            "campaign_evidence_mismatch"
        );
        failed["manifest"]["work_units"] = json!(1);
        assert!(reason("failed", &failed, &ARMS[0], plan, Protocol::V2).is_err());
        failed["manifest"]["work_units"] = json!(0);
        failed["definition"]["execution_admission"]
            .as_object_mut()
            .unwrap()
            .remove("component_campaign");
        assert!(reason("failed", &failed, &ARMS[0], plan, Protocol::V2).is_err());
    }

    #[test]
    fn later_campaign_grants_bound_success_and_stop_evidence_below_worker_ceiling() {
        let mut db = database();
        let mut originals = Vec::new();
        for arm in &ARMS {
            let run = enroll(&mut db, "remaining", 1, arm);
            approve(&mut db, &run);
            assert!(research_runs::perform_next(&mut db).unwrap());
            originals.push(
                research_runs::status(&db, "owner", run["run_id"].as_str().unwrap()).unwrap(),
            );
        }
        let complete = report(&db, "owner", "remaining.r1").unwrap();
        assert_eq!(complete["status"], "matched");
        assert_eq!(
            complete["policy_version"],
            "fixed-ic-component-comparison-v3"
        );
        assert_eq!(complete["budget"]["spent_units"], 2);
        let next = enroll(&mut db, "remaining", 2, &ARMS[1]);
        let plan = &next["definition"]["execution_admission"]["component_plan"];
        let grant = allocated_grant(&next, plan).unwrap();
        let cpu = grant["cpu_us"].as_u64().unwrap();
        let wall = grant["wall_ns"].as_u64().unwrap();
        assert!((1..5_000_000).contains(&cpu));
        assert!((1..15_000_000_000_u64).contains(&wall));
        let partial = report(&db, "owner", "remaining.r2").unwrap();
        assert_eq!(partial["status"], "incomplete");
        assert_eq!(partial["arms"]["current"]["allocated_grant"], grant);
        assert!(partial["arms"]["baseline"]["allocated_grant"].is_null());

        // Pure projector boundary checks use a completed fixed receipt with the
        // later allocation. They create no signed evidence or persisted attempt.
        let mut projected = originals.pop().unwrap();
        projected["definition"] = next["definition"].clone();
        let worker = &mut projected["manifest"]["resource_usage"]["subprocesses"][0];
        worker["user_cpu_us"] = json!(cpu - 1);
        worker["system_cpu_us"] = json!(0);
        worker["wall_ns"] = json!(wall - 1);
        assert!(checked_result(&projected, &ARMS[1], plan).is_some());
        projected["manifest"]["resource_usage"]["subprocesses"][0]["user_cpu_us"] = json!(cpu);
        assert!(checked_result(&projected, &ARMS[1], plan).is_none());
        projected["error"] = json!("component_cpu_limit");
        projected["manifest"]["error"] = json!("component_cpu_limit");
        projected["manifest"]["status"] = json!("failed");
        assert_eq!(
            reason("failed", &projected, &ARMS[1], plan, Protocol::V2).unwrap(),
            "component_cpu_limit"
        );
        projected["manifest"]["resource_usage"]["subprocesses"][0]["user_cpu_us"] = json!(cpu - 1);
        assert!(reason("failed", &projected, &ARMS[1], plan, Protocol::V2).is_err());
        projected["manifest"]["resource_usage"]["subprocesses"][0]["wall_ns"] = json!(wall);
        projected["error"] = json!("component_wall_limit");
        projected["manifest"]["error"] = json!("component_wall_limit");
        assert_eq!(
            reason("failed", &projected, &ARMS[1], plan, Protocol::V2).unwrap(),
            "component_wall_limit"
        );
    }

    #[test]
    fn scope_hides_unrelated_keys_and_preserves_draft_missing_and_queued_arms() {
        let mut db = database();
        submit(&mut db, "owner", "occupied.ic_baseline", "pit_ic_v1");
        assert_eq!(
            report(&db, "owner", "occupied").unwrap_err().to_string(),
            "not_found"
        );
        let current = submit(&mut db, "owner", "pair.ic_current", "component_current_v1");
        assert_eq!(
            report(&db, "other", "pair").unwrap_err().to_string(),
            "not_found"
        );
        let draft = report(&db, "owner", "pair").unwrap();
        assert_eq!(draft["status"], "incomplete");
        assert_eq!(draft["arms"]["baseline"]["status"], "not_submitted");
        assert_eq!(draft["arms"]["current"]["status"], "awaiting_approval");
        assert!(draft["arms"]["current"]["attempt"].is_null());
        assert!(draft["periods"].is_null());

        let occupant = submit(&mut db, "owner", "pair.ic_baseline", "pit_ic_v1");
        approve(&mut db, &current);
        let queued = report(&db, "owner", "pair").unwrap();
        assert_eq!(queued["arms"]["baseline"]["reason"], "key_occupied");
        assert!(queued["arms"]["baseline"]["run_id"].is_null());
        assert!(!queued
            .to_string()
            .contains(occupant["run_id"].as_str().unwrap()));
        assert_eq!(queued["arms"]["current"]["status"], "queued");
        assert_eq!(queued["arms"]["current"]["attempt"], 1);
        assert!(queued["arms"]["current"]["manifest_sha256"].is_null());
        assert_eq!(
            queued["budget"],
            json!({"limit_units":2,"reserved_units":1,"spent_units":0,"retries":0})
        );
        assert!(queued["periods"].is_null());
        for input in [
            br#"{"study_key":"pair","owner":"other"}"#.as_slice(),
            br#"["pair"]"#,
            br#"{"study_key":"pair","study_key":"other"}"#,
        ] {
            assert!(read(&db, "owner", input)
                .unwrap_err()
                .to_string()
                .contains("invalid_input"));
        }
    }

    #[test]
    fn original_plan_inputs_attempts_and_real_coverage_bind_both_periods() {
        let mut db = database();
        let baseline = submit(
            &mut db,
            "owner",
            "fixed.ic_baseline",
            "component_baseline_v1",
        );
        let current = submit(&mut db, "owner", "fixed.ic_current", "component_current_v1");
        for run in [&baseline, &current] {
            approve(&mut db, run);
            assert!(research_runs::perform_next(&mut db).unwrap());
        }
        let document = report(&db, "owner", "fixed").unwrap();
        assert_eq!(document["status"], "matched", "{document:#}");
        assert_eq!(
            document["policy_version"],
            "fixed-ic-component-comparison-v2"
        );
        assert_eq!(
            document["worker_limits"],
            json!({"scope":"per_arm_numeric_worker",
            "cpu_seconds":5,"wall_seconds":15,"max_workers":1})
        );
        assert_eq!(document["input_sha256"], PANEL_SHA);
        assert_eq!(document["budget"]["spent_units"], 2);
        assert_eq!(document["periods"].as_array().unwrap().len(), 2);
        assert_eq!(document["periods"][1]["pearson_ic"]["current"], -1.0);
        assert_eq!(
            document["periods"][0]["pearson_ic"]["absolute_difference"],
            0.0
        );
        for (arm, original) in ARMS.iter().zip([&baseline, &current]) {
            let id = original["run_id"].as_str().unwrap();
            let run = research_runs::status(&db, "owner", id).unwrap();
            let admission = &run["definition"]["execution_admission"];
            assert_eq!(admission["component_plan_sha256"], document["plan_sha256"]);
            let row = &document["arms"][arm.role];
            assert_eq!(row["manifest_sha256"], run["manifest_sha256"]);
            assert_eq!(row["result_sha256"], run["manifest"]["result_sha256"]);
            assert_eq!(row["periods"], run["result"]["periods"]);
            assert_eq!(
                row["resource_usage"]["wall_ns"],
                run["manifest"]["resource_usage"]["wall_ns"]
            );
            let mut damaged = run.clone();
            damaged["result"]["periods"][1]["sample_size"] = json!(2);
            assert!(checked_result(&damaged, arm, &admission["component_plan"]).is_none());
            let mut damaged = run.clone();
            let plan = &admission["component_plan"];
            let worker = &mut damaged["manifest"]["resource_usage"]["subprocesses"][0];
            worker["user_cpu_us"] = json!(5_000_000);
            assert!(checked_result(&damaged, arm, plan).is_none());
            let mut damaged = run.clone();
            damaged["manifest"]["resource_usage"]["subprocesses"][0]["wall_ns"] =
                json!(15_000_000_000_u64);
            assert!(checked_result(&damaged, arm, plan).is_none());
            let mut damaged = run.clone();
            damaged["manifest"]
                .as_object_mut()
                .unwrap()
                .remove("resource_usage");
            assert!(checked_result(&damaged, arm, plan).is_none());
            damaged["definition"]["inputs"]["documents"][0]["content"] = json!("{}");
            assert!(checked_plan(
                &damaged,
                arm,
                document["study_instance_sha256"].as_str().unwrap()
            )
            .is_err());
        }
    }

    #[test]
    fn differences_expose_direction_without_changing_the_fixed_numeric_tolerance() {
        let values = |value| {
            vec![Period {
                decision_utc_s: 1,
                label_end_utc_s: 2,
                sample_size: 3,
                pearson_ic: value,
                rank_ic: 0.0,
            }]
        };
        let (near, matched) = difference(&values(-1e-13), &values(1e-13));
        assert!(matched);
        assert_eq!(near[0]["pearson_ic"]["direction_match"], false);
        let (far, matched) = difference(&values(0.1), &values(0.2));
        assert!(!matched);
        assert_eq!(far[0]["pearson_ic"]["direction_match"], true);
    }

    #[test]
    fn frozen_v1_plan_reads_an_older_executable_and_wrapper_identity() {
        let mut db = database();
        let mut run = submit(
            &mut db,
            "owner",
            "archived.ic_current",
            "component_current_v1",
        );
        let instance = research_runs::component_instance_digest("owner", "archived").unwrap();
        let definition = &mut run["definition"];
        let code = &mut definition["code"];
        let original_binary = "0".repeat(64);
        code["manifest"]["executable"]["sha256"] = json!(original_binary);
        for source in code["manifest"]["embedded_source_manifest"]
            .as_array_mut()
            .unwrap()
        {
            if source["path"] == "integrations/rdagent_baseline/compare.py" {
                source["sha256"] = json!("1".repeat(64));
            }
        }
        code["sha256"] = json!(policy::digest(&code["manifest"]));
        let admission = &mut definition["execution_admission"];
        let plan = &mut admission["component_plan"];
        let caps = plan
            .as_object_mut()
            .unwrap()
            .remove("worker_limits")
            .unwrap();
        plan["policy_version"] = json!("fixed-ic-component-v1");
        plan["executor"]["method"] = json!("fixed_python.run");
        plan["executor"]["binary_sha256"] = json!(original_binary);
        plan["arms"]["baseline"]["worker_sha256"] = json!("2".repeat(64));
        for source in plan["sources"].as_array_mut().unwrap() {
            if source["path"] == "integrations/rdagent_baseline/compare.py" {
                source["sha256"] = json!("1".repeat(64));
                source["bytes"] = json!(3072);
            }
        }
        admission["component_plan_sha256"] = json!(policy::digest(plan));
        let recipe = &mut definition["recipe"];
        recipe["manifest"]["transformation"]["component_plan_version"] =
            json!("fixed-ic-component-v1");
        recipe["sha256"] = json!(policy::digest(&recipe["manifest"]));
        assert!(matches!(
            checked_plan(&run, &ARMS[1], &instance),
            Ok((_, Protocol::V1))
        ));

        let admission = &mut run["definition"]["execution_admission"];
        admission["component_plan"]["worker_limits"] = caps;
        admission["component_plan_sha256"] = json!(policy::digest(&admission["component_plan"]));
        assert!(checked_plan(&run, &ARMS[1], &instance).is_err());
    }

    #[test]
    fn rehashed_worker_limits_do_not_override_the_fixed_v2_plan() {
        let mut db = database();
        let run = submit(&mut db, "owner", "caps.ic_current", "component_current_v1");
        let instance = research_runs::component_instance_digest("owner", "caps").unwrap();
        assert!(matches!(
            checked_plan(&run, &ARMS[1], &instance),
            Ok((_, Protocol::V2))
        ));
        for (field, value) in [
            ("cpu_seconds", json!(6)),
            ("wall_seconds", json!(14)),
            ("max_workers", json!(2)),
            ("scope", json!("attempt")),
        ] {
            let mut changed = run.clone();
            let admission = &mut changed["definition"]["execution_admission"];
            admission["component_plan"]["worker_limits"][field] = value;
            admission["component_plan_sha256"] =
                json!(policy::digest(&admission["component_plan"]));
            assert!(checked_plan(&changed, &ARMS[1], &instance).is_err());
        }
    }

    #[test]
    fn limit_cause_binds_the_sealed_error_to_its_worker_observation() {
        let plan = component::plan(&"a".repeat(64)).unwrap();
        for (cause, cpu_us, wall_ns) in [
            ("component_cpu_limit", 5_000_000, 6_000_000_000_u64),
            ("component_wall_limit", 1, 15_000_000_000),
        ] {
            let mut run = json!({"error":cause,"manifest":{"status":"failed","error":cause,
                "work_units":1,"started_at":1,"resource_usage":{"schema_version":1,
                "method":RESOURCE_METHOD,"wall_ns":wall_ns,"total_cpu_us":cpu_us,
                "subprocesses":[{"sequence":1,"worker_sha256":plan["arms"]["current"]["worker_sha256"],
                    "state":"exited","exit_code":0,"user_cpu_us":cpu_us,"system_cpu_us":0,"wall_ns":wall_ns}]}}});
            assert_eq!(
                reason("failed", &run, &ARMS[1], &plan, Protocol::V2).unwrap(),
                cause
            );
            assert!(reason("failed", &run, &ARMS[1], &plan, Protocol::V1).is_err());
            let worker = &mut run["manifest"]["resource_usage"]["subprocesses"][0];
            worker["user_cpu_us"] = json!(1);
            worker["wall_ns"] = json!(1);
            assert!(reason("failed", &run, &ARMS[1], &plan, Protocol::V2).is_err());
        }
    }
}
