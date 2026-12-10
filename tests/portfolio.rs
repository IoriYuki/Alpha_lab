//! Independent synthetic CLI accounting and fail-closed boundary checks.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const QUERY: &[u8] = include_bytes!("../examples/research/portfolio/query.synthetic.json");
const ROSTERS: [&[u8]; 3] = [
    include_bytes!("../examples/research/portfolio/roster1.synthetic.json"),
    include_bytes!("../examples/research/portfolio/roster2.synthetic.json"),
    include_bytes!("../examples/research/portfolio/roster3.synthetic.json"),
];
const SCORES: &[u8] = include_bytes!("../examples/research/portfolio/scores.synthetic.json");
const QUOTES: &[u8] = include_bytes!("../examples/research/portfolio/quotes.synthetic.json");
const SETTLEMENT: &[u8] =
    include_bytes!("../examples/research/portfolio/settlement.synthetic.json");
const A: &str = "SYNTHETIC_A";
const B: &str = "SYNTHETIC_B";
const C: &str = "SYNTHETIC_C";
fn bytes(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap()
}
fn hash(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}
#[derive(Clone)]
struct Input {
    query: Value,
    rosters: Vec<Value>,
    scores: Value,
    quotes: Value,
}
struct Raw {
    query: Vec<u8>,
    rosters: Vec<Vec<u8>>,
    scores: Vec<u8>,
    quotes: Vec<u8>,
}
impl Input {
    fn example() -> Self {
        Self {
            query: serde_json::from_slice(QUERY).unwrap(),
            rosters: ROSTERS
                .iter()
                .map(|raw| serde_json::from_slice(raw).unwrap())
                .collect(),
            scores: serde_json::from_slice(SCORES).unwrap(),
            quotes: serde_json::from_slice(QUOTES).unwrap(),
        }
    }
    fn raw(&self) -> Raw {
        let rosters: Vec<_> = self.rosters.iter().map(bytes).collect();
        let scores = bytes(&self.scores);
        let quotes = bytes(&self.quotes);
        let mut query = self.query.clone();
        query["score_snapshot_sha256"] = json!(hash(&scores));
        query["quote_snapshot_sha256"] = json!(hash(&quotes));
        for (i, roster) in rosters.iter().enumerate() {
            if let Some(period) = query["periods"].as_array_mut().and_then(|p| p.get_mut(i)) {
                period["roster_sha256"] = json!(hash(roster));
            }
        }
        Raw {
            query: bytes(&query),
            rosters,
            scores,
            quotes,
        }
    }
    fn quote(&mut self, instrument: &str, field: &str, time: u64) -> &mut Value {
        self.quotes["records"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|row| {
                row["key"]["instrument"] == instrument
                    && row["key"]["field"] == field
                    && row["key"]["period_end_utc_s"] == time
            })
            .unwrap()
    }
    fn score(&mut self, instrument: &str, time: u64) -> &mut Value {
        self.scores["records"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|row| {
                row["key"]["instrument"] == instrument && row["key"]["period_end_utc_s"] == time
            })
            .unwrap()
    }
}
fn invoke(raw: &Raw, without_python: bool) -> Output {
    invoke_with_settlement(raw, without_python, None)
}

fn invoke_with_settlement(raw: &Raw, without_python: bool, settlement: Option<&Vec<u8>>) -> Output {
    let directory = tempfile::tempdir().unwrap();
    let mut files = Vec::new();
    for (i, data) in raw.rosters.iter().enumerate() {
        files.push((directory.path().join(format!("roster{i}.json")), data));
    }
    let scores = directory.path().join("scores.json");
    let quotes = directory.path().join("quotes.json");
    files.push((scores.clone(), &raw.scores));
    files.push((quotes.clone(), &raw.quotes));
    let settlement_path = directory.path().join("settlement.json");
    if let Some(document) = settlement {
        files.push((settlement_path.clone(), document));
    }
    for (path, data) in &files {
        fs::write(path, data).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let state = directory.path().join("state-must-not-open");
    fs::write(&state, b"SYNTHETIC PORTFOLIO state preservation sentinel").unwrap();
    let mut command = Command::new(BIN);
    command
        .current_dir(directory.path())
        .arg("--state")
        .arg(&state)
        .arg("research-portfolio-replay");
    for (path, _) in files.iter().take(raw.rosters.len()) {
        command.arg("--roster").arg(path);
    }
    if settlement.is_some() {
        command.arg("--settlement").arg(settlement_path);
    }
    command
        .arg("--scores")
        .arg(scores)
        .arg("--quotes")
        .arg(quotes)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if without_python {
        command.env(
            "PATH",
            directory.path().join("no-python-or-other-executable"),
        );
    }
    let mut child = command.spawn().unwrap();
    child.stdin.take().unwrap().write_all(&raw.query).unwrap();
    let output = child.wait_with_output().unwrap();
    for (path, data) in &files {
        assert_eq!(fs::read(path).unwrap(), **data, "input bytes changed");
    }
    assert_eq!(
        fs::read(state).unwrap(),
        b"SYNTHETIC PORTFOLIO state preservation sentinel"
    );
    assert_eq!(
        fs::read_dir(directory.path()).unwrap().count(),
        raw.rosters.len() + 3 + usize::from(settlement.is_some()),
        "CLI created state or altered file set"
    );
    output
}

fn settlement_fixture() -> Value {
    serde_json::from_slice(SETTLEMENT).unwrap()
}

fn settlement_raw(document: &[u8]) -> Raw {
    let mut input = Input::example();
    input.query["settlement_sha256"] = json!(hash(document));
    input.raw()
}

fn settlement_result(document: Value, without_python: bool) -> Value {
    let document = bytes(&document);
    let output =
        invoke_with_settlement(&settlement_raw(&document), without_python, Some(&document));
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
fn settlement_next_open_day_skips_closed_day_and_keeps_old_accounting() {
    let legacy = computed(&Input::example().raw());
    assert!(
        legacy.get("settlement").is_none() && legacy["bindings"].get("settlement_sha256").is_none()
    );
    assert_eq!(legacy["policy_version"], "synthetic-fixed-lots-top-k-v1");
    let result = settlement_result(settlement_fixture(), false);
    assert_eq!(result["status"], "computed");
    assert_eq!(
        result["policy_version"],
        "synthetic-fixed-lots-top-k-settlement-v1"
    );
    assert_eq!(
        result["settlement"]["sha256"],
        result["bindings"]["settlement_sha256"]
    );
    for field in [
        "ledger",
        "worker_input",
        "worker_sha256",
        "input_sha256",
        "net_pnl_minor",
        "ending_cash_minor",
    ] {
        assert_eq!(result["result"][field], legacy["result"][field], "{field}");
    }
    assert_eq!(result["result"]["net_pnl_minor"], 70);
    let fills = result["result"]["executions"].as_array().unwrap();
    assert_eq!(fills[0]["acquisition"]["first_sellable_at_utc_s"], 400);
    assert_eq!(
        fills.last().unwrap()["acquisition"]["first_sellable_at_utc_s"],
        600
    );
}

#[test]
fn settlement_t1_blocks_same_day_across_sessions_but_explicit_t0_computes() {
    let mut calendar = settlement_fixture();
    calendar["days"] = json!([
        {"from_utc_s":250,"until_utc_s":650,"sessions":[
            {"open_utc_s":300,"close_utc_s":320},{"open_utc_s":400,"close_utc_s":420},
            {"open_utc_s":500,"close_utc_s":520},{"open_utc_s":600,"close_utc_s":620}]},
        {"from_utc_s":650,"until_utc_s":700,"sessions":[{"open_utc_s":650,"close_utc_s":680}]}
    ]);
    let locked = settlement_result(calendar.clone(), true);
    assert_eq!(locked["status"], "blocked");
    assert!(locked["result"].is_null());
    assert_eq!(locked["block"]["stage"], "sell");
    assert_eq!(locked["block"]["instrument"], A);
    assert_eq!(locked["block"]["reason"], "insufficient_sellable_quantity");
    assert_eq!(locked["block"]["required_quantity"], 10);
    assert_eq!(locked["block"]["sellable_quantity"], 0);
    assert_eq!(
        locked["block"]["acquisition"]["first_sellable_at_utc_s"],
        650
    );
    calendar["rules"][0]["sell_lag_trading_days"] = json!(0);
    let available = settlement_result(calendar, false);
    assert_eq!(available["status"], "computed");
    assert_eq!(available["result"]["net_pnl_minor"], 70);
}

#[test]
fn settlement_new_rule_does_not_unlock_an_earlier_purchase_at_liquidation() {
    let mut calendar = settlement_fixture();
    let days = calendar["days"].as_array_mut().unwrap();
    days[3]["until_utc_s"] = json!(650);
    days[3]["sessions"]
        .as_array_mut()
        .unwrap()
        .push(json!({"open_utc_s":600,"close_utc_s":620}));
    days[4] = json!({"from_utc_s":650,"until_utc_s":700,"sessions":[{"open_utc_s":650,"close_utc_s":690}]});
    calendar["rules"] = json!([
        {"effective_from_utc_s":250,"effective_until_utc_s":550,"sell_lag_trading_days":1},
        {"effective_from_utc_s":550,"effective_until_utc_s":700,"sell_lag_trading_days":0}
    ]);
    let result = settlement_result(calendar.clone(), true);
    assert_eq!(result["block"]["stage"], "liquidation");
    assert_eq!(result["block"]["instrument"], C);
    assert_eq!(result["block"]["reason"], "insufficient_sellable_quantity");
    assert_eq!(result["block"]["acquisition"]["buy_rule_until_utc_s"], 550);
    assert_eq!(
        result["block"]["acquisition"]["first_sellable_at_utc_s"],
        650
    );
    assert!(result["result"].is_null());
    calendar["rules"][0]["sell_lag_trading_days"] = json!(0);
    calendar["rules"][1]["sell_lag_trading_days"] = json!(1);
    let tighter = settlement_result(calendar, true);
    assert_eq!(tighter["block"]["stage"], "liquidation");
    assert_eq!(tighter["block"]["instrument"], C);
    assert_eq!(tighter["block"]["reason"], "insufficient_sellable_quantity");
    assert_eq!(
        tighter["block"]["acquisition"]["first_sellable_at_utc_s"],
        510
    );
    assert_eq!(
        tighter["block"]["sellability"]["first_sellable_at_utc_s"],
        650
    );
    assert_eq!(tighter["block"]["sellability"]["sell_rule_from_utc_s"], 550);
    assert!(tighter["result"].is_null());
}

#[test]
fn settlement_missing_closed_and_expired_evidence_fail_before_worker() {
    let valid_document = bytes(&settlement_fixture());
    let missing = receipt(&settlement_raw(&valid_document), true);
    assert_eq!(missing["block"]["reason"], "settlement_document_missing");
    assert!(missing["result"].is_null());

    let mut calendar = settlement_fixture();
    calendar["days"][0]["sessions"][0]["close_utc_s"] = json!(310);
    let closed = settlement_result(calendar, true);
    assert_eq!(closed["block"]["reason"], "outside_trading_session");
    assert_eq!(closed["block"]["tick_utc_s"], 310);

    let mut calendar = settlement_fixture();
    calendar["days"].as_array_mut().unwrap().pop();
    let uncovered = settlement_result(calendar, true);
    assert_eq!(uncovered["block"]["reason"], "calendar_coverage_missing");
    assert_eq!(uncovered["block"]["tick_utc_s"], 600);

    let mut calendar = settlement_fixture();
    calendar["rules"][0]["effective_until_utc_s"] = json!(600);
    let expired = settlement_result(calendar, true);
    assert_eq!(expired["block"]["reason"], "settlement_rule_not_effective");
    assert_eq!(expired["block"]["tick_utc_s"], 600);
    for report in [closed, uncovered, expired] {
        assert_eq!(report["status"], "blocked");
        assert!(report["result"].is_null());
    }
}

#[test]
fn settlement_rejects_unbound_changed_or_structurally_missing_calendar() {
    let document = bytes(&settlement_fixture());
    let unbound = invoke_with_settlement(&Input::example().raw(), true, Some(&document));
    assert_eq!(unbound.status.code(), Some(2));
    let mut changed = document.clone();
    changed.push(b' ');
    let wrong_digest = invoke_with_settlement(&settlement_raw(&document), true, Some(&changed));
    assert_eq!(wrong_digest.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&wrong_digest.stderr).contains("SHA-256 mismatch"));

    let mut gap = settlement_fixture();
    gap["days"].as_array_mut().unwrap().remove(1);
    let gap = bytes(&gap);
    let absent_day = invoke_with_settlement(&settlement_raw(&gap), true, Some(&gap));
    assert_eq!(absent_day.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&absent_day.stderr).contains("contiguous"));
}
fn receipt(raw: &Raw, without_python: bool) -> Value {
    let output = invoke(raw, without_python);
    assert_eq!(
        output.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}
fn computed(raw: &Raw) -> Value {
    let receipt = receipt(raw, false);
    assert_eq!(receipt["status"], "computed");
    assert!(receipt.get("block").unwrap().is_null());
    assert!(receipt.get("result").unwrap().is_object());
    receipt
}
fn blocked(input: &Input, stage: &str, period: Option<u64>, reason: Option<&str>) -> Value {
    let receipt = receipt(&input.raw(), true);
    assert_eq!(receipt["status"], "blocked");
    assert!(receipt.get("result").unwrap().is_null());
    assert_eq!(receipt["block"]["stage"], stage);
    assert_eq!(receipt["block"].get("period").unwrap(), &json!(period));
    let actual = receipt["block"]["reason"].as_str().unwrap();
    assert!(!actual.is_empty());
    if let Some(expected) = reason {
        assert_eq!(actual, expected);
    }
    receipt
}
fn invalid(raw: &Raw) {
    let output = invoke(raw, true);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty(), "invalid input emitted a receipt");
}
fn positions(value: &Value, expected: &[(&str, u64)]) {
    let map = value.as_object().unwrap();
    assert_eq!(map.len(), expected.len());
    for (instrument, quantity) in expected {
        assert_eq!(map[*instrument].as_f64(), Some(*quantity as f64));
    }
}
fn close(value: &Value, expected: f64) {
    assert!((value.as_f64().unwrap() - expected).abs() < 1e-12);
}
fn assert_example(receipt: &Value) {
    let result = &receipt["result"];
    let periods = result["periods"].as_array().unwrap();
    assert_eq!(periods.len(), 3);
    for (period, (cash, nav, fee, targets)) in periods.iter().zip([
        (490, 1990, 10, vec![A, B]),
        (490, 1790, 0, vec![A, B]),
        (580, 1980, 10, vec![B, C]),
    ]) {
        assert_eq!(period["cash_minor"], cash);
        assert_eq!(period["nav_minor"], nav);
        assert_eq!(period["fee_minor"], fee);
        assert_eq!(period["targets"], json!(targets));
        positions(
            &period["positions"],
            &targets.iter().map(|id| (*id, 10)).collect::<Vec<_>>(),
        );
    }
    assert_eq!(result["ending_cash_minor"], 2070);
    assert_eq!(result["total_fees_minor"], 30);
    assert_eq!(result["gross_pnl_minor"], 100);
    assert_eq!(result["net_pnl_minor"], 70);
    close(&result["gross_return"], 0.05);
    close(&result["net_return"], 0.035);
    close(&result["max_drawdown"], 0.105);
    let executions = result["executions"].as_array().unwrap();
    let ledger = result["ledger"].as_array().unwrap();
    assert_eq!(executions.len(), 6);
    assert_eq!(ledger.len(), 6);
    let expected = [
        (Some(1), A, "buy", 310, 100, 995, vec![(A, 10)]),
        (Some(1), B, "buy", 310, 50, 490, vec![(A, 10), (B, 10)]),
        (Some(3), A, "sell", 510, 90, 1385, vec![(B, 10)]),
        (Some(3), C, "buy", 510, 80, 580, vec![(B, 10), (C, 10)]),
        (None, B, "sell", 600, 65, 1225, vec![(C, 10)]),
        (None, C, "sell", 600, 85, 2070, vec![]),
    ];
    for ((execution, ledger), (period, instrument, side, time, price, cash, held)) in
        executions.iter().zip(ledger).zip(expected)
    {
        assert_eq!(execution["period"], json!(period));
        assert_eq!(execution["instrument"], instrument);
        assert_eq!(execution["side"], side);
        assert_eq!(execution["execution_utc_s"], time);
        assert_eq!(execution["price_minor"], price);
        assert_eq!(execution["quantity"], 10);
        assert_eq!(execution["available_lots"], 1);
        assert_eq!(execution["filled_lots"], 1);
        assert_eq!(execution["notional_minor"], price * 10);
        assert_eq!(execution["fee_minor"], 5);
        assert_eq!(execution["cash_after_minor"], cash);
        assert_eq!(ledger["cash"].as_f64(), Some(cash as f64));
        positions(&ledger["positions"], &held);
    }
}

#[test]
fn raw_three_period_fixture_matches_independent_cash_positions_fees_and_drawdown() {
    let query: Value = serde_json::from_slice(QUERY).unwrap();
    for (i, roster) in ROSTERS.iter().enumerate() {
        assert_eq!(query["periods"][i]["roster_sha256"], hash(roster));
    }
    assert_eq!(query["score_snapshot_sha256"], hash(SCORES));
    assert_eq!(query["quote_snapshot_sha256"], hash(QUOTES));
    let result = computed(&Raw {
        query: QUERY.to_vec(),
        rosters: ROSTERS.iter().map(|r| r.to_vec()).collect(),
        scores: SCORES.to_vec(),
        quotes: QUOTES.to_vec(),
    });
    assert_example(&result);
}

#[test]
fn missing_python_is_a_real_negative_control_for_worker_free_blocked_paths() {
    let output = invoke(&Input::example().raw(), true);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr)
        .to_lowercase()
        .contains("python"));
}

#[test]
fn changed_rank_with_same_holdings_does_not_retrade_or_charge_fees() {
    let mut input = Input::example();
    input.score(A, 200)["value"] = json!(2);
    input.score(B, 200)["value"] = json!(3);
    let result = computed(&input.raw());
    let period = &result["result"]["periods"][1];
    assert_eq!(period["targets"], json!([B, A]));
    assert_eq!(period["fee_minor"], 0);
    assert_eq!(period["cash_minor"], 490);
    assert_eq!(period["nav_minor"], 1790);
    assert_eq!(result["result"]["executions"].as_array().unwrap().len(), 6);
    assert_eq!(result["result"]["total_fees_minor"], 30);
    assert_eq!(result["result"]["ending_cash_minor"], 2070);
}

#[test]
fn equal_scores_use_ascii_tie_breaks_independent_of_input_order() {
    let mut input = Input::example();
    for id in [A, B, C] {
        input.score(id, 100)["value"] = json!(3);
    }
    input.scores["records"].as_array_mut().unwrap().reverse();
    input.rosters[0]["members"]
        .as_array_mut()
        .unwrap()
        .reverse();
    assert_example(&computed(&input.raw()));
}

#[test]
fn exited_member_and_final_liquidation_need_sell_quotes_even_outside_current_roster() {
    for (instrument, time, stage, period) in
        [(A, 510, "sell", Some(3)), (B, 600, "liquidation", None)]
    {
        for field in ["bid_minor", "bid_lots"] {
            let mut input = Input::example();
            input.quotes["records"]
                .as_array_mut()
                .unwrap()
                .retain(|row| {
                    !(row["key"]["instrument"] == instrument
                        && row["key"]["field"] == field
                        && row["key"]["period_end_utc_s"] == time)
                });
            blocked(&input, stage, period, Some("incomplete_panel"));
        }
    }
}

#[test]
fn missing_late_unknown_or_nonpositive_marks_block_complete_portfolio_valuation() {
    for mutation in ["missing", "wrong_time", "late", "unknown", "zero"] {
        let mut input = Input::example();
        match mutation {
            "missing" => input.quotes["records"]
                .as_array_mut()
                .unwrap()
                .retain(|row| {
                    !(row["key"]["instrument"] == A
                        && row["key"]["field"] == "mark_minor"
                        && row["key"]["period_end_utc_s"] == 410)
                }),
            "wrong_time" => {
                input.quote(A, "mark_minor", 410)["key"]["period_end_utc_s"] = json!(409)
            }
            "late" => input.quote(A, "mark_minor", 410)["received_at_utc_s"] = json!(411),
            "unknown" => input.quote(A, "mark_minor", 410)["published_at_utc_s"] = Value::Null,
            _ => input.quote(A, "mark_minor", 410)["value"] = json!(0),
        }
        blocked(&input, "mark", Some(2), None);
    }
}

#[test]
fn every_period_requires_all_roster_scores_including_unselected_members() {
    let mut input = Input::example();
    input.scores["records"]
        .as_array_mut()
        .unwrap()
        .retain(|row| !(row["key"]["instrument"] == C && row["key"]["period_end_utc_s"] == 200));
    blocked(&input, "score", Some(2), Some("incomplete_panel"));
    for clock in ["published_at_utc_s", "received_at_utc_s"] {
        let mut input = Input::example();
        input.score(B, 300)[clock] = json!(501);
        blocked(&input, "score", Some(3), Some("incomplete_panel"));
    }
}

#[test]
fn known_future_revisions_preserve_old_scores_marks_and_execution_values() {
    let mut input = Input::example();
    let mut row = input.score(A, 100).clone();
    row["revision"] = json!(2);
    row["value"] = json!(-100);
    row["received_at_utc_s"] = json!(301);
    input.scores["records"].as_array_mut().unwrap().push(row);
    for (field, time) in [("mark_minor", 410), ("bid_minor", 510)] {
        let mut row = input.quote(A, field, time).clone();
        row["revision"] = json!(2);
        row["value"] = json!(1);
        row["received_at_utc_s"] = json!(time + 1);
        input.quotes["records"].as_array_mut().unwrap().push(row);
    }
    assert_example(&computed(&input.raw()));
}

#[test]
fn insufficient_trade_capacity_or_cash_never_returns_partial_results() {
    for (instrument, field, time, stage, period) in [
        (A, "ask_lots", 310, "buy", Some(1)),
        (A, "bid_lots", 510, "sell", Some(3)),
        (B, "bid_lots", 600, "liquidation", None),
    ] {
        let mut input = Input::example();
        input.quote(instrument, field, time)["value"] = json!(0);
        blocked(&input, stage, period, Some("insufficient_liquidity"));
    }
    for cash in [1004, 1005] {
        let mut input = Input::example();
        input.query["initial_cash_minor"] = json!(cash);
        blocked(&input, "buy", Some(1), Some("insufficient_cash"));
    }
}

#[test]
fn top_k_is_not_silently_reduced_when_the_full_roster_has_fewer_members() {
    let mut input = Input::example();
    input.query["top_k"] = json!(4);
    blocked(&input, "score", Some(1), Some("insufficient_members"));
}

#[test]
fn drawdown_uses_running_peak_and_includes_the_final_liquidation_point() {
    let mut input = Input::example();
    input.quote(A, "mark_minor", 310)["value"] = json!(120);
    input.quote(B, "mark_minor", 310)["value"] = json!(80);
    let result = computed(&input.raw());
    assert_eq!(result["result"]["periods"][0]["nav_minor"], 2490);
    close(&result["result"]["max_drawdown"], 700.0 / 2490.0);
    assert_eq!(result["result"]["ending_cash_minor"], 2070);
    let mut input = Input::example();
    input.quote(B, "bid_minor", 600)["value"] = json!(1);
    input.quote(C, "bid_minor", 600)["value"] = json!(1);
    let result = computed(&input.raw());
    assert_eq!(result["result"]["ending_cash_minor"], 590);
    assert_eq!(result["result"]["gross_pnl_minor"], -1380);
    assert_eq!(result["result"]["net_pnl_minor"], -1410);
    close(&result["result"]["max_drawdown"], 0.705);
    close(&result["result"]["net_return"], -0.705);
}

#[test]
fn each_roster_raw_hash_and_all_source_namespaces_are_required() {
    for field in [
        "universe_id",
        "roster_source_id",
        "score_source_id",
        "quote_source_id",
    ] {
        let mut input = Input::example();
        input.query[field] = json!("OTHER_NAMESPACE");
        invalid(&input.raw());
    }
    for i in 0..3 {
        let mut raw = Input::example().raw();
        raw.rosters[i].push(b'\n');
        invalid(&raw);
    }
    let mut raw = Input::example().raw();
    raw.rosters.swap(0, 1);
    invalid(&raw);
    let mut raw = Input::example().raw();
    raw.scores.push(b'\n');
    invalid(&raw);
    let mut raw = Input::example().raw();
    raw.quotes.push(b'\n');
    invalid(&raw);
    let mut raw = Input::example().raw();
    raw.rosters.pop();
    invalid(&raw);
}

#[test]
fn future_roster_or_unknown_roster_clock_cannot_replace_historical_members() {
    let mut input = Input::example();
    input.rosters[1]["effective_from_utc_s"] = json!(401);
    blocked(&input, "roster", Some(2), Some("outside_effective_window"));
    let mut input = Input::example();
    input.rosters[2]["received_at_utc_s"] = Value::Null;
    blocked(&input, "roster", Some(3), Some("unknown_clock"));
}

#[test]
fn query_rejects_injected_targets_positions_metrics_and_unnamed_periods() {
    for (field, value) in [
        ("targets", json!([A])),
        ("positions", json!({A:10})),
        ("executions", json!([])),
        ("net_return", json!(1)),
        ("validated", json!(true)),
    ] {
        let mut input = Input::example();
        input.query[field] = value;
        invalid(&input.raw());
    }
    let mut input = Input::example();
    input.query["periods"][0]["targets"] = json!([A, B]);
    invalid(&input.raw());
    let mut raw = Input::example().raw();
    let mut query: Value = serde_json::from_slice(&raw.query).unwrap();
    query["periods"][0] = json!(["unused", 100, 300, 310]);
    raw.query = bytes(&query);
    invalid(&raw);
    let mut raw = Input::example().raw();
    raw.query = String::from_utf8(raw.query)
        .unwrap()
        .replacen(
            "\"schema_version\":1",
            "\"schema_version\":1,\"schema_version\":1",
            1,
        )
        .into_bytes();
    invalid(&raw);
}

#[test]
fn period_count_top_k_and_timestamp_order_are_strict_contract_bounds() {
    for top_k in [json!(0), json!(5), json!(1.5)] {
        let mut input = Input::example();
        input.query["top_k"] = top_k;
        invalid(&input.raw());
    }
    let mut input = Input::example();
    input.query["periods"] = json!([]);
    invalid(&input.raw());
    let mut input = Input::example();
    let period = input.query["periods"][0].clone();
    input.query["periods"] = json!(vec![period; 9]);
    invalid(&input.raw());
    for (index, field, value) in [
        (0, "score_period_end_utc_s", 301),
        (0, "execution_utc_s", 299),
        (1, "decision_utc_s", 309),
        (2, "execution_utc_s", 400),
    ] {
        let mut input = Input::example();
        input.query["periods"][index][field] = json!(value);
        invalid(&input.raw());
    }
    let mut input = Input::example();
    input.query["liquidation_utc_s"] = json!(510);
    invalid(&input.raw());
}

#[test]
fn half_open_rule_window_covers_every_period_and_final_liquidation() {
    let mut input = Input::example();
    input.query["rule_until_utc_s"] = json!(600);
    blocked(&input, "rules", None, None);
    let mut input = Input::example();
    input.query["rule_from_utc_s"] = json!(301);
    blocked(&input, "rules", Some(1), None);
    let mut input = Input::example();
    input.query["rule_from_utc_s"] = json!(300);
    input.query["rule_until_utc_s"] = json!(601);
    assert_example(&computed(&input.raw()));
}

fn record(instrument: &str, field: &str, time: u64, value: u64, available: u64) -> Value {
    json!({"key":{"instrument":instrument,"field":field,"period_end_utc_s":time},"revision":1,"published_at_utc_s":available,"received_at_utc_s":available,"state":"value","value":value})
}
#[test]
fn eight_period_boundary_retains_holdings_without_repeated_transaction_costs() {
    let mut input = Input::example();
    input.rosters.clear();
    input.scores["records"] = json!([]);
    input.quotes["records"] = json!([]);
    input.query["periods"] = json!([]);
    for i in 0..8_u64 {
        let decision = 300 + i * 100;
        let execution = decision + 10;
        let mut roster: Value = serde_json::from_slice(ROSTERS[0]).unwrap();
        roster["members"] = json!([B, A]);
        roster["effective_from_utc_s"] = json!(decision - 50);
        roster["effective_until_utc_s"] = json!(decision + 50);
        roster["published_at_utc_s"] = json!(decision - 50);
        roster["received_at_utc_s"] = json!(decision - 40);
        input.rosters.push(roster);
        input.query["periods"].as_array_mut().unwrap().push(json!({"roster_sha256":"bound_by_fixture","score_period_end_utc_s":100+i*100,"decision_utc_s":decision,"execution_utc_s":execution}));
        for (instrument, score, price) in [(A, 3, 100), (B, 2, 50)] {
            input.scores["records"].as_array_mut().unwrap().push(record(
                instrument,
                "synthetic_score",
                100 + i * 100,
                score,
                decision - 40,
            ));
            input.quotes["records"].as_array_mut().unwrap().push(record(
                instrument,
                "mark_minor",
                execution,
                price,
                execution,
            ));
            if i == 0 {
                for (field, value) in [("ask_minor", price), ("ask_lots", 1)] {
                    input.quotes["records"]
                        .as_array_mut()
                        .unwrap()
                        .push(record(instrument, field, execution, value, execution));
                }
            }
        }
    }
    for (instrument, price) in [(A, 100), (B, 50)] {
        for (field, value) in [("bid_minor", price), ("bid_lots", 1)] {
            input.quotes["records"]
                .as_array_mut()
                .unwrap()
                .push(record(instrument, field, 1100, value, 1100));
        }
    }
    input.query["liquidation_utc_s"] = json!(1100);
    input.query["rule_until_utc_s"] = json!(1200);
    let receipt = computed(&input.raw());
    let result = &receipt["result"];
    assert_eq!(result["periods"].as_array().unwrap().len(), 8);
    assert_eq!(result["executions"].as_array().unwrap().len(), 4);
    for period in result["periods"].as_array().unwrap().iter().skip(1) {
        assert_eq!(period["fee_minor"], 0);
        assert_eq!(period["nav_minor"], 1990);
    }
    assert_eq!(result["ending_cash_minor"], 1980);
    assert_eq!(result["total_fees_minor"], 20);
    assert_eq!(result["gross_pnl_minor"], 0);
    assert_eq!(result["net_pnl_minor"], -20);
    close(&result["max_drawdown"], 0.01);
}
