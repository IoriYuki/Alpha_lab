//! An owner approves the researcher, chooses directions, then approves each
//! numerical attempt separately. Text output never supplies executable inputs.
use super::{request_object, ResearchService};
use crate::{
    policy, research_planning, research_runs,
    workspace::{valid_id, Workspace},
};
use anyhow::{ensure, Context, Result};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, value::RawValue, Value};
use std::collections::BTreeSet;

pub(crate) const ENDPOINT: &str = "/v1/workspace/research/directions";
const TITLE: &str = "合成研究方向筛选";
const INSTRUCTIONS: &str = "依据关注点和合成目录，按相关性提出可检验的方向。尊重历史记录、证据缺口和预算。仅从 action 为 propose_submission 的项目中挑选。output 为纯 JSON 数组，每项仅含 candidate_id、reason、mechanism、falsifying_observation 四个字符串。分别给出目录编号、推荐原因、待检验机制与可证伪的观察，后三项各限 100 字单行中文。无合适项目返回 []。不编造行情、结果或投资建议。";

#[derive(Clone, Copy, Default, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Topic {
    #[default]
    General,
    OrderConstraints,
    PortfolioOptimization,
}

fn topic(context: &Value) -> Result<Topic> {
    // Earlier v1 snapshots only offered the general catalog.
    Ok(context
        .get("topic")
        .map(|value| serde_json::from_value(value.clone()))
        .transpose()
        .context("integrity_failed")?
        .unwrap_or_default())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    idempotency_key: String,
    focus: String,
    budget_units: u64,
    #[serde(default)]
    topic: Topic,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    candidate_id: String,
    reason: String,
    mechanism: String,
    falsifying_observation: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    artifact_sha256: String,
    candidate_ids: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Analysis {
    run_id: String,
    manifest_sha256: String,
}

fn line(text: &str, max: usize) -> bool {
    !text.trim().is_empty() && text.chars().count() <= max && !text.chars().any(char::is_control)
}

// Each option maps to one independently runnable recipe. The planner supplies
// history, availability and the frozen input/code identities.
fn catalog(db: &Connection, owner: &str, budget: u64, topic: Topic) -> Result<Value> {
    let candidates = match topic {
        Topic::PortfolioOptimization => json!([
            {"candidate_id":"minimum-variance","fixture":"optimizer_gmv_v1",
             "mechanism":"用合成协方差求最小方差权重，检查整手调仓后的持仓与现金",
             "falsifying_observation":"扣费后出现负现金、超限持仓或账本不一致"},
            {"candidate_id":"mean-variance","fixture":"optimizer_mvo_v1",
             "mechanism":"把决策时可见的合成评分加入均值方差目标，检查取整后是否需要交易",
             "falsifying_observation":"目标手数未变却产生新成交或费用"},
            {"candidate_id":"turnover-stress","fixture":"optimizer_tight_turnover_v1",
             "mechanism":"将换手上限固定为百分之七十五，比较连续权重变化和整手成交总额",
             "falsifying_observation":"整数成交金额超限时仍给出可用组合"}
        ]),
        Topic::OrderConstraints => json!([
            {"candidate_id":"order-reference","fixture":"order_reference_v1",
             "mechanism":"原始报价下逐笔核对六项订单意向和结算约束",
             "falsifying_observation":"任一订单未成交，或账本无法核对"},
            {"candidate_id":"zero-capacity","fixture":"order_zero_capacity_v1",
             "mechanism":"将第四笔买单的可成交手数置零，检查流动性约束与后续订单状态",
             "falsifying_observation":"第四笔仍成交，或被阻断后仍有新成交"},
            {"candidate_id":"missing-ask","fixture":"order_missing_ask_v1",
             "mechanism":"删除第四笔买单的卖一价，检查能否区分证据不足与明确拒单",
             "falsifying_observation":"缺报价的订单被标记为已成交或明确拒单"}
        ]),
        Topic::General => json!([
        {"candidate_id":"rank-signal","fixture":"pit_ic_v1",
         "mechanism":"比较决策时已可见的截面评分与随后收益排序",
         "falsifying_observation":"合成截面的秩 IC 不为正"},
        {"candidate_id":"fixed-lot","fixture":"portfolio_v1",
         "mechanism":"跟踪固定手数组合调仓、清仓及费用对净收益的影响",
         "falsifying_observation":"账本无法核对或费用后组合未获正收益"},
        {"candidate_id":"weighted-difference","fixture":"weighted_difference_v1",
         "mechanism":"按固定权重计算 raw_a 减 raw_b 并比较评分与随后收益",
         "falsifying_observation":"复算评分不匹配或截面相关系数不为正"}
        ]),
    };
    let request =
        json!({"budget_units":budget,"include_source_clocks":true,"candidates":candidates});
    let plan = research_planning::plan(db, owner, &serde_json::to_vec(&request)?)?;
    let detail = &plan["detail"];
    if plan["action"] == "history_scan_limit" {
        return Ok(json!({"history_complete":false,"catalog":[],"budget":null}));
    }
    ensure!(detail["history_complete"] == true, "integrity_failed");
    let mut items = Vec::new();
    for row in detail["candidates"]
        .as_array()
        .context("integrity_failed")?
    {
        let mut item = row["candidate"].clone();
        item["action"] = row["action"].clone();
        item["identity"] = row["fixed_recipe_identity"].clone();
        item["known_block"] = row["known_block"].clone();
        if topic == Topic::PortfolioOptimization {
            item["details"] = crate::asof::portfolio::optimizer::choice(
                item["fixture"].as_str().context("integrity_failed")?,
            )?;
        }
        item["prior_run_count"] = json!(row["existing_runs"]
            .as_array()
            .context("integrity_failed")?
            .len());
        items.push(item);
    }
    Ok(
        json!({"history_complete":true,"catalog":items,"budget":detail["budget"],
            "history_run_count":detail["history_run_count"]}),
    )
}

fn create(workspace: &Workspace, history: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    let request: Request = request_object(body)?;
    ensure!(
        line(&request.focus, 240)
            && line(&request.idempotency_key, 120)
            && (1..=3).contains(&request.budget_units),
        "invalid_input"
    );
    let key = format!(
        "directions.v1.{}",
        policy::hash(request.idempotency_key.as_bytes())
    );
    // A retry must recover the originally approved snapshot even after a run changes history.
    if let Some(task) = workspace.task_by_key(owner, &key)? {
        let frozen = context(&task)?;
        ensure!(
            frozen["focus"] == request.focus
                && frozen["budget_units"] == request.budget_units
                && topic(&frozen)? == request.topic,
            "idempotency_conflict"
        );
        return Ok(task);
    }
    let snapshot = catalog(history, owner, request.budget_units, request.topic)?;
    ensure!(snapshot["history_complete"] == true, "history_scan_limit");
    let context = json!({"scope":"synthetic_directions_v1","focus":request.focus,"topic":request.topic,
        "budget_units":request.budget_units,"snapshot":snapshot,
        "research_validated":false,"deployment_permitted":false});
    workspace.create_direction_task(
        owner,
        &json!({"role":"researcher","title":TITLE,"instructions":INSTRUCTIONS,
        "context":policy::canonical(&context),"idempotency_key":key}),
    )
}

fn context(task: &Value) -> Result<Value> {
    ensure!(
        task["workflow"] == "synthetic_directions_v1"
            && task["role"] == "researcher"
            && task["title"] == TITLE
            && task["instructions"] == INSTRUCTIONS,
        "not_found"
    );
    let context: Value = serde_json::from_str(task["context"].as_str().context("not_found")?)
        .map_err(|_| anyhow::anyhow!("not_found"))?;
    ensure!(
        context["scope"] == "synthetic_directions_v1"
            && matches!(context["budget_units"].as_u64(), Some(1..=3)),
        "not_found"
    );
    Ok(context)
}

fn option<'a>(snapshot: &'a Value, id: &str) -> Option<&'a Value> {
    snapshot["catalog"]
        .as_array()?
        .iter()
        .find(|item| item["candidate_id"] == id)
}

fn proposals(task: &Value, frozen: &Value) -> Result<Vec<Proposal>> {
    ensure!(task["status"] == "succeeded", "state_conflict");
    ensure!(
        task["result"]["role"] == "researcher",
        "invalid_agent_output"
    );
    let raw: Vec<Box<RawValue>> = serde_json::from_str(
        task["result"]["output"]
            .as_str()
            .context("invalid_agent_output")?,
    )
    .map_err(|_| anyhow::anyhow!("invalid_agent_output"))?;
    ensure!(raw.len() <= 3, "invalid_agent_output");
    let mut ids = BTreeSet::new();
    let mut result = Vec::new();
    for row in raw {
        let pick: Proposal = request_object(row.get().as_bytes())
            .map_err(|_| anyhow::anyhow!("invalid_agent_output"))?;
        ensure!(
            ids.insert(pick.candidate_id.clone())
                && option(&frozen["snapshot"], &pick.candidate_id)
                    .is_some_and(|item| item["action"] == "propose_submission")
                && line(&pick.reason, 100)
                && line(&pick.mechanism, 100)
                && line(&pick.falsifying_observation, 100),
            "invalid_agent_output"
        );
        result.push(pick);
    }
    Ok(result)
}

fn submission(task: &Value, pick: &Proposal, fixture: &str) -> Result<Value> {
    let id = task["id"].as_str().context("integrity_failed")?;
    let question = format!(
        "研究方向 {}。机制 {}。证伪观察 {}。来源 {} 定义 {} 产物 {}",
        pick.candidate_id,
        pick.mechanism,
        pick.falsifying_observation,
        id,
        task["definition_sha256"]
            .as_str()
            .context("integrity_failed")?,
        task["artifact_sha256"]
            .as_str()
            .context("integrity_failed")?
    );
    Ok(
        json!({"idempotency_key":format!("direction/{id}.{}",pick.candidate_id),
        "question":question,"fixture":fixture,"budget_units":1}),
    )
}

fn linked_run(db: &Connection, owner: &str, body: &Value) -> Result<Option<String>> {
    let row: Option<(String, String)> = db
        .query_row(
            "SELECT id,request_sha256 FROM runs WHERE owner=? AND idem=?",
            (
                owner,
                body["idempotency_key"].as_str().context("invalid_input")?,
            ),
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    if let Some((id, sha)) = row {
        ensure!(sha == policy::digest(body), "idempotency_conflict");
        return Ok(Some(id));
    }
    Ok(None)
}

fn analyze(
    workspace: &Workspace,
    owner: &str,
    task: &Value,
    pick: &Proposal,
    run: &Value,
    input: &Analysis,
) -> Result<Value> {
    ensure!(
        run["status"] == "succeeded" || run["status"] == "blocked",
        "state_conflict"
    );
    ensure!(
        run["manifest_sha256"] == input.manifest_sha256,
        "manifest_conflict"
    );
    let result = &run["result"];
    let mut context = json!({"scope":"synthetic_direction_evidence_v1",
        "researcher_task_id":task["id"],"researcher_artifact_sha256":task["artifact_sha256"],
        "proposal":pick,"run_id":run["run_id"],"attempt":run["attempt_number"],
        "fixture":run["definition"]["fixture"],"definition_sha256":run["definition_sha256"],
        "manifest_sha256":run["manifest_sha256"],"result_sha256":run["manifest"]["result_sha256"],
        "status":run["status"],"block":result["block"],"calculation":result["calculation"],
        "portfolio":result["result"],"research_validated":false,"deployment_permitted":false});
    if result["scope"] == "synthetic_preregistered_order_case" {
        context["order_evidence"] = result.clone();
    } else if result["scope"] == "synthetic_portfolio_optimization" {
        context["optimizer_evidence"] = result.clone();
        context["order_submission_permitted"] = json!(false);
        if run["status"] == "blocked" {
            context["block"] = json!({"reason":result["reason"], "failure":result["failure"]});
        }
    }
    workspace.create_direction_task(owner,&json!({"role":"quant","title":"解读已归档的合成研究结果",
        "instructions":"根据合成回执解读机制与证伪条件，引用运行 ID 和 manifest 摘要，区分实测、未知和阻断。不得补造缺失指标、声称独立复核或给出交易建议。",
        "context":policy::canonical(&context),
        "idempotency_key":format!("direction.analysis.{}.{}",input.run_id,input.manifest_sha256)}))
}

impl ResearchService {
    pub(crate) fn directions(
        &mut self,
        workspace: &Workspace,
        owner: &str,
        method: &str,
        tail: &str,
        body: &[u8],
    ) -> Result<Value> {
        if tail == "/portfolio-optimization" {
            ensure!(method == "GET", "method_not_allowed");
            ensure!(body.is_empty(), "invalid_input");
            let snapshot = catalog(&self.history, owner, 3, Topic::PortfolioOptimization)?;
            return Ok(json!({"scope":"synthetic_optimization_choices",
                "topic":"portfolio_optimization", "snapshot":snapshot,
                "synthetic_only":true, "research_validated":false,
                "deployment_permitted":false, "order_submission_permitted":false}));
        }
        if tail.is_empty() {
            ensure!(method == "POST", "method_not_allowed");
            return Ok(json!({"task":create(workspace,&self.history,owner,body)?}));
        }
        let path = tail.strip_prefix('/').context("not_found")?;
        let (id, action) = path.split_once('/').unwrap_or((path, ""));
        ensure!(valid_id(id), "not_found");
        let task = workspace.task(owner, id)?;
        let frozen = context(&task)?;
        if method == "GET" && action.is_empty() && body.is_empty() && task["status"] != "succeeded"
        {
            return Ok(json!({"task":task,"directions":null}));
        }
        let picks = proposals(&task, &frozen)?;
        let budget = frozen["budget_units"]
            .as_u64()
            .context("integrity_failed")?;
        if method == "POST" && action == "analysis" {
            let input: Analysis = request_object(body)?;
            ensure!(valid_id(&input.run_id), "invalid_input");
            for pick in &picks {
                let item =
                    option(&frozen["snapshot"], &pick.candidate_id).context("integrity_failed")?;
                let request = submission(
                    &task,
                    pick,
                    item["fixture"].as_str().context("integrity_failed")?,
                )?;
                if linked_run(&self.history, owner, &request)?.as_ref() == Some(&input.run_id) {
                    let run = research_runs::status(&self.history, owner, &input.run_id)?;
                    return Ok(json!({"task":analyze(workspace,owner,&task,pick,&run,&input)?}));
                }
            }
            anyhow::bail!("not_found");
        }
        let selected = match (method, action) {
            ("GET", "") if body.is_empty() => BTreeSet::new(),
            ("POST", "select") => {
                let input: Selection = request_object(body)?;
                ensure!(
                    task["artifact_sha256"] == input.artifact_sha256,
                    "definition_conflict"
                );
                let ids: BTreeSet<_> = input.candidate_ids.iter().cloned().collect();
                ensure!(
                    !ids.is_empty()
                        && ids.len() == input.candidate_ids.len()
                        && ids
                            .iter()
                            .all(|id| picks.iter().any(|p| p.candidate_id == *id)),
                    "invalid_input"
                );
                ids
            }
            _ => anyhow::bail!("not_found"),
        };
        // Lock the writer before refreshing the query-only planner snapshot.
        // No other scheduler can change reservations between this check and the insertions.
        let tx = if selected.is_empty() {
            None
        } else {
            Some(
                self.db
                    .transaction_with_behavior(TransactionBehavior::Immediate)?,
            )
        };
        let current = catalog(&self.history, owner, budget, topic(&frozen)?)?;
        let complete = current["history_complete"] == true;
        let mut remaining = if complete {
            current["budget"]["available_units"]
                .as_u64()
                .context("integrity_failed")?
        } else {
            0
        };
        let mut used = 0;
        let mut rows = Vec::new();
        for pick in picks {
            let id = &pick.candidate_id;
            let previous = option(&frozen["snapshot"], id).context("integrity_failed")?;
            let fixture = previous["fixture"].as_str().context("integrity_failed")?;
            let request = submission(&task, &pick, fixture)?;
            let mut run_id = linked_run(&self.history, owner, &request)?;
            let mut status = if !complete {
                // Full scans stop at the planner limit. Existing links still need
                // an integrity check before they can be returned on a retry.
                if let Some(existing) = &run_id {
                    research_runs::status(&self.history, owner, existing)?;
                }
                json!("history_scan_limit")
            } else {
                let now = option(&current, id).context("direction_unavailable")?;
                if now["identity"] != previous["identity"] || now["fixture"] != fixture {
                    json!("review_recipe_version_change")
                } else {
                    now["action"].clone()
                }
            };
            if selected.contains(id) && run_id.is_none() {
                ensure!(complete, "history_scan_limit");
                ensure!(status == "propose_submission", "direction_unavailable");
                remaining = remaining.checked_sub(1).context("owner_budget_exhausted")?;
                let run = research_runs::submit_in_transaction(
                    tx.as_ref().context("integrity_failed")?,
                    owner,
                    &request,
                )?;
                run_id = Some(
                    run["run_id"]
                        .as_str()
                        .context("integrity_failed")?
                        .to_owned(),
                );
                status = json!("review_existing_submission");
            }
            if run_id.is_some() {
                used += 1;
            }
            let mut row =
                json!({"proposal":pick,"fixture":fixture,"action":status,"run_id":run_id});
            if topic(&frozen)? == Topic::PortfolioOptimization {
                row["details"] = previous["details"].clone();
                row["execution"] = if let Some(run_id) = &run_id {
                    let db = tx.as_deref().unwrap_or(&self.history);
                    let run = research_runs::read_receipt(db, owner, run_id)?;
                    ensure!(run["definition"]["fixture"] == fixture, "integrity_failed");
                    crate::research_compare::optimizer::summary(&run)?
                } else {
                    Value::Null
                };
            }
            rows.push(row);
        }
        ensure!(used <= budget, "run_budget_exhausted");
        let available = (budget - used).min(remaining);
        if available == 0 {
            for row in &mut rows {
                if row["action"] == "propose_submission" {
                    row["action"] = json!("insufficient_budget");
                }
            }
        }
        if let Some(tx) = tx {
            tx.commit()?;
        }
        Ok(
            json!({"task":task,"directions":rows,"remaining_selection_units":available,
            "history_complete":complete,"owner_budget_snapshot":current["budget"],"synthetic_only":true,
            "research_validated":false,"deployment_permitted":false}),
        )
    }
}
