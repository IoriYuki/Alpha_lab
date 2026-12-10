//! Read-only order projection from a specific immutable synthetic attempt.
//! Arithmetic and source cross-checks validate the archived evidence; no replay
//! worker runs and no unrecorded intent, rejection or prefix is reconstructed.
use crate::{
    asof, policy, research_audit_metrics, research_fixtures, research_runs, research_service,
    workspace,
};
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const EXACT: u64 = (1 << 53) - 1;
const MAX_TIME: u64 = 253_402_300_799;
const ENGINE: &str = "qlib.backtest.position.Position.update_order";
const COMMIT: &str = "8a165037314818e6d6b93dc165841e5582063a74";
// Identity of the previously archived v1 worker, not a current-executable check.
const WORKER: &str = "95b18a74b3537fed15dcd7c9f9ef994a640a3cfc1b692180d83603c9c35d8030";
const MISSING: &str = "archived_evidence_unavailable";
const BAD: &str = "integrity_failed";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    run_id: String,
    attempt: u64,
}
struct Originals {
    raw: BTreeMap<String, String>,
    query: Value,
    members: BTreeSet<String>,
}
fn number(value: &Value) -> Result<u64> {
    value.as_u64().filter(|n| *n <= EXACT).context(BAD)
}
fn array(value: &Value) -> Result<&Vec<Value>> {
    value.as_array().context(BAD)
}
fn exact_keys(value: &Value, keys: &[&str]) -> Result<()> {
    let object = value.as_object().context(BAD)?;
    ensure!(
        object.len() == keys.len() && keys.iter().all(|key| object.contains_key(*key)),
        "{BAD}"
    );
    Ok(())
}
fn required<'a>(value: &'a Value, key: &str) -> Result<&'a Value> {
    value.get(key).filter(|v| !v.is_null()).context(MISSING)
}
fn originals(definition: &Value) -> Result<Originals> {
    let docs = required(&definition["inputs"], "documents")?;
    let docs = array(docs)?;
    let slots = if definition["fixture"] == "portfolio_v1" {
        &["query", "roster1", "roster2", "roster3", "scores", "quotes"][..]
    } else {
        &[
            "query",
            "roster1",
            "roster2",
            "roster3",
            "scores",
            "quotes",
            "plan",
            "observations",
        ][..]
    };
    for slot in slots {
        let doc = docs
            .iter()
            .find(|doc| doc["slot"] == *slot)
            .context(MISSING)?;
        required(doc, "content")?;
    }
    let raw: BTreeMap<_, _> = research_audit_metrics::portfolio_archive_sources(definition)
        .map_err(|_| anyhow::anyhow!(BAD))?
        .into_iter()
        .collect();
    let query = serde_json::from_str(&raw["query"]).map_err(|_| anyhow::anyhow!(BAD))?;
    let mut members = BTreeSet::new();
    for slot in ["roster1", "roster2", "roster3"] {
        let roster: Value = serde_json::from_str(&raw[slot]).map_err(|_| anyhow::anyhow!(BAD))?;
        for member in array(&roster["members"])? {
            members.insert(member.as_str().context(BAD)?.to_owned());
        }
    }
    Ok(Originals {
        raw,
        query,
        members,
    })
}

fn targets(originals: &Originals, index: usize) -> Result<Vec<String>> {
    asof::portfolio::archived_targets(
        originals.raw["query"].as_bytes(),
        originals.raw[&format!("roster{}", index + 1)].as_bytes(),
        originals.raw["scores"].as_bytes(),
        index,
    )
    .map_err(|_| anyhow::anyhow!(BAD))
}

struct Accounting {
    cash: u64,
    holdings: BTreeMap<String, u64>,
    fees: u64,
    orders: Vec<Value>,
    fills: Vec<Value>,
}
impl Accounting {
    fn check_order(
        &mut self,
        originals: &Originals,
        result: &Value,
        instrument: &str,
        side: &str,
        period: Option<usize>,
        tick: u64,
    ) -> Result<()> {
        let index = self.orders.len();
        let execution = array(&result["executions"])?.get(index).context(BAD)?;
        let ledger = array(&result["ledger"])?.get(index).context(BAD)?;
        let (mut expected, worker_fill, cash_after) = asof::portfolio::archived_fill_expectation(
            originals.raw["query"].as_bytes(),
            originals.raw["quotes"].as_bytes(),
            instrument,
            side,
            tick,
            self.cash,
        )
        .map_err(|_| anyhow::anyhow!(BAD))?;
        expected["period"] = json!(period);
        let quantity = number(&expected["quantity"])?;
        let price = number(&expected["price_minor"])?;
        let fee = number(&expected["fee_minor"])?;
        if side == "buy" {
            ensure!(!self.holdings.contains_key(instrument), "{BAD}");
            self.holdings.insert(instrument.to_owned(), quantity);
        } else {
            ensure!(self.holdings.remove(instrument) == Some(quantity), "{BAD}");
        };
        self.cash = cash_after;
        self.fees = self
            .fees
            .checked_add(fee)
            .filter(|n| *n <= EXACT)
            .context(BAD)?;
        ensure!(*execution == expected, "{BAD}");
        exact_keys(ledger, &["cash", "positions"])?;
        let positions = ledger["positions"].as_object().context(BAD)?;
        ensure!(ledger["cash"].as_f64() == Some(self.cash as f64)
            && positions.len() == self.holdings.len()
            && self.holdings.iter().all(|(id, qty)| positions.get(id).and_then(Value::as_f64) == Some(*qty as f64)), "{BAD}");
        self.fills.push(worker_fill);
        self.orders.push(json!({"ordinal":index+1,"period":period,"tick_utc_s":tick,
            "instrument":instrument,"side":side,"quantity":quantity,"price_minor":price,
            "fee_minor":fee,"cash_after_minor":self.cash,"execution_sha256":policy::digest(execution)}));
        Ok(())
    }
}

fn computed(originals: &Originals, receipt: &Value) -> Result<(Vec<Value>, Value)> {
    let result = required(receipt, "result")?;
    for key in ["executions", "ledger", "worker_input", "periods"] {
        required(result, key)?;
    }
    let executions = array(&result["executions"])?;
    ensure!(
        (1..=64).contains(&executions.len())
            && array(&result["ledger"])?.len() == executions.len()
            && result["engine"] == ENGINE
            && result["engine_commit"] == COMMIT
            && result["worker_sha256"] == WORKER
            && result["ledger_verified"] == true,
        "{BAD}"
    );
    let query = &originals.query;
    let periods = array(&query["periods"])?;
    let archived_periods = array(&result["periods"])?;
    ensure!(periods.len() == archived_periods.len(), "{BAD}");
    let mut accounting = Accounting {
        cash: number(&query["initial_cash_minor"])?,
        holdings: BTreeMap::new(),
        fees: 0,
        orders: vec![],
        fills: vec![],
    };
    for (index, period) in periods.iter().enumerate() {
        let tick = number(&period["execution_utc_s"])?;
        let wanted = targets(originals, index)?;
        let set: BTreeSet<_> = wanted.iter().map(String::as_str).collect();
        let exits: Vec<_> = accounting
            .holdings
            .keys()
            .filter(|id| !set.contains(id.as_str()))
            .cloned()
            .collect();
        for id in exits {
            accounting.check_order(originals, result, &id, "sell", Some(index + 1), tick)?;
        }
        for id in set {
            if !accounting.holdings.contains_key(id) {
                accounting.check_order(originals, result, id, "buy", Some(index + 1), tick)?;
            }
        }
        let saved = &archived_periods[index];
        ensure!(
            saved["targets"] == json!(wanted)
                && saved["decision_utc_s"] == period["decision_utc_s"]
                && saved["execution_utc_s"] == period["execution_utc_s"]
                && saved["positions"] == json!(accounting.holdings)
                && saved["cash_minor"] == accounting.cash,
            "{BAD}"
        );
    }
    let liquidation = number(&query["liquidation_utc_s"])?;
    let held: Vec<_> = accounting.holdings.keys().cloned().collect();
    for id in held {
        accounting.check_order(originals, result, &id, "sell", None, liquidation)?;
    }
    ensure!(
        accounting.orders.len() == executions.len()
            && accounting.holdings.is_empty()
            && result["ending_cash_minor"] == accounting.cash
            && result["total_fees_minor"] == accounting.fees,
        "{BAD}"
    );
    let net = i128::from(accounting.cash) - i128::from(number(&query["initial_cash_minor"])?);
    ensure!(
        result["net_pnl_minor"].as_i64().map(i128::from) == Some(net)
            && result["gross_pnl_minor"].as_i64().map(i128::from)
                == Some(net + i128::from(accounting.fees)),
        "{BAD}"
    );
    let input = json!({"initial_cash":query["initial_cash_minor"],"fills":accounting.fills});
    ensure!(
        result["worker_input"] == input && result["input_sha256"] == policy::digest(&input),
        "{BAD}"
    );
    let ledger = json!({"engine":ENGINE,"engine_commit":COMMIT,"worker_sha256":WORKER,
        "input_sha256":result["input_sha256"],"fill_count":accounting.orders.len()});
    Ok((accounting.orders, ledger))
}

fn block(originals: &Originals, value: &Value) -> Result<Value> {
    ensure!(
        value.is_object() && policy::canonical(value).len() <= 16_384,
        "{BAD}"
    );
    let stage = value["stage"].as_str().context(BAD)?;
    let reason = value["reason"].as_str().context(BAD)?;
    let allowed: &[&str] = match stage {
        "settlement" => &[
            "settlement_document_missing",
            "calendar_coverage_missing",
            "outside_trading_session",
            "settlement_rule_not_effective",
        ],
        "rules" => &["outside_rule_window"],
        "roster" => &[
            "outside_effective_window",
            "not_yet_available",
            "unknown_clock",
        ],
        "score" => &[
            "incomplete_panel",
            "unrepresentable_score",
            "insufficient_members",
        ],
        "mark" => &["incomplete_panel", "invalid_mark", "nav_out_of_range"],
        "buy" | "sell" | "liquidation" => &[
            "insufficient_sellable_quantity",
            "incomplete_panel",
            "invalid_price",
            "invalid_capacity",
            "insufficient_liquidity",
            "notional_out_of_range",
            "insufficient_cash",
            "cash_out_of_range",
            "fees_out_of_range",
        ],
        "accounting" => &["gross_pnl_out_of_range"],
        "worker" => &["input_too_large"],
        _ => &[],
    };
    ensure!(allowed.contains(&reason), "{BAD}");
    let period = value["period"].as_u64();
    ensure!(
        value.get("period").is_some()
            && (value["period"].is_null() || period.is_some_and(|n| (1..=3).contains(&n))),
        "{BAD}"
    );
    let tick = number(&value["tick_utc_s"])?;
    ensure!(tick <= MAX_TIME, "{BAD}");
    let periods = array(&originals.query["periods"])?;
    let expected_tick = match (stage, period) {
        ("roster" | "score", Some(index)) => periods[index as usize - 1]["decision_utc_s"].clone(),
        ("buy" | "sell" | "mark", Some(index)) => {
            periods[index as usize - 1]["execution_utc_s"].clone()
        }
        ("liquidation" | "accounting" | "worker", None) => {
            originals.query["liquidation_utc_s"].clone()
        }
        ("rules", Some(1)) => periods[0]["decision_utc_s"].clone(),
        ("rules", None) => originals.query["liquidation_utc_s"].clone(),
        ("settlement", Some(1)) if reason == "settlement_document_missing" => {
            periods[0]["decision_utc_s"].clone()
        }
        ("settlement", Some(index)) if reason != "settlement_document_missing" => {
            periods[index as usize - 1]["execution_utc_s"].clone()
        }
        ("settlement", None) if reason != "settlement_document_missing" => {
            originals.query["liquidation_utc_s"].clone()
        }
        _ => anyhow::bail!(BAD),
    };
    ensure!(value["tick_utc_s"] == expected_tick, "{BAD}");
    let instrument = value
        .get("instrument")
        .filter(|v| !v.is_null())
        .map(|v| v.as_str().context(BAD))
        .transpose()?;
    ensure!(
        instrument.is_none_or(|id| originals.members.contains(id)),
        "{BAD}"
    );
    Ok(
        json!({"stage":stage,"reason":reason,"period":period,"tick_utc_s":tick,
        "instrument":instrument,"block_sha256":policy::digest(value)}),
    )
}

fn project(run: &Value, selected: &Value) -> Result<Value> {
    let definition = &run["definition"];
    let fixture = definition["fixture"].as_str().context(BAD)?;
    ensure!(
        research_fixtures::is_portfolio(fixture),
        "unsupported_recipe"
    );
    let originals = originals(definition)?;
    let status = selected["status"].as_str().context(BAD)?;
    let result = &selected["result"];
    let mut report = json!({"schema_version":1,"scope":"synthetic_archived_portfolio_orders",
        "run_id":run["run_id"],"attempt":selected["attempt"],"fixture":fixture,"attempt_status":status,
        "definition_sha256":run["definition_sha256"],"approval_sha256":selected["manifest"]["approval_sha256"],
        "manifest_sha256":selected["manifest_sha256"],"result_sha256":selected["manifest"]["result_sha256"],
        "inputs_sha256":definition["inputs"]["sha256"],"query_sha256":policy::hash(originals.raw["query"].as_bytes()),
        "coverage":"no_archived_result","orders":[],"ledger":null,"block":null,"error":null,
        "archived_fill_count":null,"predeclared_intent_count":null,"unreached_count":null,"fully_known_fill_rate":null,
        "recomputed":false,"synthetic_only":true,"research_validated":false,"deployment_permitted":false});
    if matches!(status, "succeeded" | "blocked") {
        ensure!(!result.is_null(), "{MISSING}");
        ensure!(
            selected["manifest"]["error"].is_null()
                && result["schema_version"] == 1
                && result["scope"] == "synthetic_portfolio_replay"
                && result["policy_version"] == "synthetic-fixed-lots-top-k-v1"
                && result["bindings"] == originals.query
                && result["query_sha256"] == report["query_sha256"]
                && result["synthetic_only"] == true
                && result["research_validated"] == false
                && result["deployment_permitted"] == false,
            "{BAD}"
        );
        if status == "succeeded" {
            ensure!(
                result["status"] == "computed" && result["block"].is_null(),
                "{BAD}"
            );
            let (orders, ledger) = computed(&originals, result)?;
            report["coverage"] = json!("archived_fills");
            report["archived_fill_count"] = json!(orders.len());
            report["orders"] = json!(orders);
            report["ledger"] = ledger;
        } else {
            ensure!(
                result["status"] == "blocked" && result["result"].is_null(),
                "{BAD}"
            );
            report["coverage"] = json!("archived_block");
            report["block"] = block(&originals, required(result, "block")?)?;
        }
    } else {
        ensure!(
            matches!(status, "failed" | "interrupted" | "cancelled") && result.is_null(),
            "{BAD}"
        );
        let error = selected["manifest"]["error"].as_str().context(BAD)?;
        let allowed = match status {
            "failed" => [
                "worker_failed",
                "approval_expired",
                "lease_expired",
                "worker_build_mismatch",
            ]
            .contains(&error),
            "interrupted" => error == "service_restarted",
            "cancelled" => error == "owner_cancelled",
            _ => false,
        };
        ensure!(allowed, "{BAD}");
        report["error"] = json!(error);
    }
    Ok(report)
}

pub(crate) fn read(db: &Connection, owner: &str, body: &[u8]) -> Result<Value> {
    ensure!(
        body.len() <= 2048 && workspace::owner_valid(owner),
        "invalid_input"
    );
    let request: Request = research_service::request_object(body)?;
    ensure!(
        workspace::valid_id(&request.run_id) && (1..=30).contains(&request.attempt),
        "invalid_input"
    );
    let tx = db.unchecked_transaction()?;
    let run = research_runs::read_receipt(&tx, owner, &request.run_id)?;
    ensure!(
        run["definition"]["fixture"]
            .as_str()
            .is_some_and(research_fixtures::is_portfolio),
        "unsupported_recipe"
    );
    let selected = array(&run["attempts"])?
        .iter()
        .find(|a| a["attempt"] == request.attempt)
        .context("not_found")?;
    let report = project(&run, selected)?;
    tx.commit()?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::attempt_usage;

    fn archived() -> (Value, Value) {
        let definition =
            research_fixtures::definition("Read preserved orders", "portfolio_v1", 1).unwrap();
        let evidence: Value = serde_json::from_str(include_str!(
            "../docs/evidence/portfolio-replay.synthetic.json"
        ))
        .unwrap();
        let result = evidence["release_validation"]["example"].clone();
        let run = json!({"run_id":"a".repeat(32),"definition_sha256":policy::digest(&definition),"definition":definition});
        let mut selected = json!({"attempt":1,"status":"succeeded","result":result,
            "manifest":{"approval_sha256":"b".repeat(64),"error":null,"result_sha256":null}});
        rehash(&mut selected);
        (run, selected)
    }
    fn rehash(selected: &mut Value) {
        selected["manifest"]["result_sha256"] = if selected["result"].is_null() {
            Value::Null
        } else {
            json!(policy::digest(&selected["result"]))
        };
        selected["manifest_sha256"] = json!(policy::digest(&selected["manifest"]));
    }
    fn request(id: &str, attempt: u64) -> Vec<u8> {
        serde_json::to_vec(&json!({"run_id":id,"attempt":attempt})).unwrap()
    }

    #[test]
    fn historical_orders_use_no_worker_and_keep_unrecorded_denominators_unknown() {
        let (mut run, selected) = archived();
        // A validly rebound old executable remains readable. This read path
        // does not replace its identity with the current verifier executable.
        let def = &mut run["definition"];
        def["code"]["manifest"]["executable"]["sha256"] = json!("0".repeat(64));
        def["code"]["sha256"] = json!(policy::digest(&def["code"]["manifest"]));
        def["policy"]["manifest"]["code_sha256"] = def["code"]["sha256"].clone();
        def["policy"]["sha256"] = json!(policy::digest(&def["policy"]["manifest"]));
        def["preflight"]["request"]["bindings"]["code_sha256"] = def["code"]["sha256"].clone();
        def["preflight"]["request"]["bindings"]["protocol_sha256"] =
            def["policy"]["sha256"].clone();
        def["preflight"]["receipt"]["request_sha256"] =
            json!(policy::digest(&def["preflight"]["request"]));
        run["definition_sha256"] = json!(policy::digest(def));
        let (report, usage) = attempt_usage::measure(|| project(&run, &selected));
        let report = report.unwrap();
        assert_eq!(report["coverage"], "archived_fills");
        assert_eq!(report["archived_fill_count"], 6);
        assert_eq!(
            report["ledger"]["input_sha256"],
            selected["result"]["result"]["input_sha256"]
        );
        assert!(usage["subprocesses"].as_array().unwrap().is_empty());
        for key in [
            "predeclared_intent_count",
            "unreached_count",
            "fully_known_fill_rate",
        ] {
            assert!(report[key].is_null());
        }
        for key in ["recomputed", "research_validated", "deployment_permitted"] {
            assert_eq!(report[key], false);
        }
        for (order, original) in array(&report["orders"])
            .unwrap()
            .iter()
            .zip(array(&selected["result"]["result"]["executions"]).unwrap())
        {
            assert_eq!(order["execution_sha256"], policy::digest(original));
        }
    }

    #[test]
    fn self_rehashed_money_rows_worker_identity_and_ledger_changes_are_rejected() {
        let (run, original) = archived();
        for (path, replacement) in [
            ("/result/result/executions/0/price_minor", json!(101)),
            ("/result/result/executions/0/fee_minor", json!(0)),
            ("/result/result/executions/0/quantity", json!(20)),
            ("/result/result/ledger/0/positions/SYNTHETIC_A", json!(20)),
            ("/result/result/worker_sha256", json!("1".repeat(64))),
            (
                "/result/result/periods/0/targets",
                json!(["SYNTHETIC_C", "SYNTHETIC_B"]),
            ),
        ] {
            let mut changed = original.clone();
            *changed.pointer_mut(path).unwrap() = replacement;
            rehash(&mut changed);
            assert_eq!(
                project(&run, &changed).unwrap_err().to_string(),
                BAD,
                "{path}"
            );
        }
        let mut dropped = original.clone();
        for path in [
            "/result/result/executions",
            "/result/result/ledger",
            "/result/result/worker_input/fills",
        ] {
            dropped
                .pointer_mut(path)
                .unwrap()
                .as_array_mut()
                .unwrap()
                .remove(0);
        }
        dropped["result"]["result"]["input_sha256"] =
            json!(policy::digest(&dropped["result"]["result"]["worker_input"]));
        rehash(&mut dropped);
        assert_eq!(project(&run, &dropped).unwrap_err().to_string(), BAD);
    }

    #[test]
    fn missing_archive_components_differ_from_present_corruption() {
        let (run, selected) = archived();
        for key in ["executions", "ledger", "worker_input"] {
            let mut missing = selected.clone();
            missing["result"]["result"]
                .as_object_mut()
                .unwrap()
                .remove(key);
            rehash(&mut missing);
            assert_eq!(project(&run, &missing).unwrap_err().to_string(), MISSING);
            let mut invalid = selected.clone();
            invalid["result"]["result"][key] = json!("invalid");
            rehash(&mut invalid);
            assert_eq!(project(&run, &invalid).unwrap_err().to_string(), BAD);
        }
        let mut missing = run.clone();
        missing["definition"]["inputs"]["documents"]
            .as_array_mut()
            .unwrap()
            .pop();
        assert_eq!(
            project(&missing, &selected).unwrap_err().to_string(),
            MISSING
        );
        let mut changed = run.clone();
        changed["definition"]["inputs"]["documents"][5]["content"] = json!("{}");
        changed["definition"]["inputs"]["documents"][5]["sha256"] = json!(policy::hash(b"{}"));
        changed["definition"]["inputs"]["documents"][5]["bytes"] = json!(2);
        changed["definition"]["inputs"]["sha256"] = json!(policy::digest(
            &changed["definition"]["inputs"]["documents"]
        ));
        assert_eq!(project(&changed, &selected).unwrap_err().to_string(), BAD);
    }

    #[test]
    fn blocked_projection_keeps_no_prefix_or_rate_and_rejects_unknown_codes() {
        let (run, mut selected) = archived();
        selected["status"] = json!("blocked");
        selected["result"]["status"] = json!("blocked");
        selected["result"]["result"] = Value::Null;
        selected["result"]["block"] = json!({"stage":"buy","reason":"insufficient_liquidity", "period":2,
            "tick_utc_s":410,"instrument":"SYNTHETIC_C","selection_sha256":"c".repeat(64)});
        rehash(&mut selected);
        let report = project(&run, &selected).unwrap();
        assert_eq!(report["coverage"], "archived_block");
        assert!(report["archived_fill_count"].is_null());
        assert_eq!(report["orders"], json!([]));
        assert!(report["ledger"].is_null());
        assert_eq!(
            report["block"]["block_sha256"],
            policy::digest(&selected["result"]["block"])
        );
        assert!(report["block"].get("selection_sha256").is_none());
        for (key, bad) in [
            ("reason", json!("secret_string")),
            ("tick_utc_s", json!(999)),
            ("instrument", json!("OTHER")),
        ] {
            let mut changed = selected.clone();
            changed["result"]["block"][key] = bad;
            rehash(&mut changed);
            assert_eq!(project(&run, &changed).unwrap_err().to_string(), BAD);
        }
    }

    #[test]
    fn strict_request_owner_terminal_selection_and_read_only_database() {
        let mut db = Connection::open_in_memory().unwrap();
        db.execute_batch(research_runs::SCHEMA).unwrap();
        let body = json!({"idempotency_key":"archive","question":"Read an interrupted attempt","fixture":"portfolio_v1","budget_units":1});
        let run = research_runs::submit(&mut db, "owner", &body).unwrap();
        let id = run["run_id"].as_str().unwrap();
        assert_eq!(
            read(&db, "owner", &request(id, 1)).unwrap_err().to_string(),
            "not_found"
        );
        research_runs::approve(
            &mut db,
            "owner",
            id,
            run["definition_sha256"].as_str().unwrap(),
        )
        .unwrap();
        let now = policy::now() as u64;
        db.execute("UPDATE runs SET status='running',lease='synthetic-test',started=?,deadline=? WHERE id=?", rusqlite::params![now,now+60,id]).unwrap();
        research_runs::recover(&mut db).unwrap();
        let before = db.total_changes();
        db.execute_batch("PRAGMA query_only=ON").unwrap();
        let (report, usage) = attempt_usage::measure(|| read(&db, "owner", &request(id, 1)));
        let report = report.unwrap();
        assert_eq!(report["coverage"], "no_archived_result");
        assert_eq!(report["attempt_status"], "interrupted");
        assert_eq!(report["error"], "service_restarted");
        assert!(usage["subprocesses"].as_array().unwrap().is_empty());
        assert_eq!(db.total_changes(), before);
        assert_eq!(
            read(&db, "other", &request(id, 1)).unwrap_err().to_string(),
            "not_found"
        );
        assert_eq!(
            read(&db, "owner", &request(id, 2)).unwrap_err().to_string(),
            "not_found"
        );
        for bad in [
            format!("{{\"run_id\":\"{id}\",\"attempt\":1,\"attempt\":2}}"),
            format!("[\"{id}\",1]"),
            format!("{{\"run_id\":\"{id}\",\"attempt\":1.0}}"),
            format!("{{\"run_id\":\"{id}\",\"attempt\":0}}"),
            format!("{{\"run_id\":\"{id}\",\"attempt\":31}}"),
            format!("{{\"run_id\":\"{id}\",\"attempt\":1,\"other\":true}}"),
        ] {
            assert_eq!(
                read(&db, "owner", bad.as_bytes()).unwrap_err().to_string(),
                "invalid_input"
            );
        }
    }
}
