//! CLI-only synthetic tests: complete PIT scores, fixed lots and integer cash.
//! Blocked paths run without python3 on PATH; all calls preserve input/state files.
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    process::{Command, Output, Stdio},
};

const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");
const QUERY: &[u8] = include_bytes!("../examples/research/cost-replay/query.synthetic.json");
const QUOTES: &[u8] = include_bytes!("../examples/research/cost-replay/quotes.synthetic.json");
const ROSTER: &[u8] = include_bytes!("../examples/research/pit-ic/roster.synthetic.json");
const SCORES: &[u8] = include_bytes!("../examples/research/pit-ic/scores.synthetic.json");
const FIRST: &str = "SYNTHETIC_A";
const WINNER: &str = "SYNTHETIC_C_DELISTED_AFTER_300";

fn bytes(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).unwrap()
}
fn hash(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}
#[derive(Clone)]
struct Input {
    query: Value,
    roster: Value,
    scores: Value,
    quotes: Value,
}
struct Raw {
    query: Vec<u8>,
    roster: Vec<u8>,
    scores: Vec<u8>,
    quotes: Vec<u8>,
}
impl Input {
    fn example() -> Self {
        Self {
            query: serde_json::from_slice(QUERY).unwrap(),
            roster: serde_json::from_slice(ROSTER).unwrap(),
            scores: serde_json::from_slice(SCORES).unwrap(),
            quotes: serde_json::from_slice(QUOTES).unwrap(),
        }
    }
    fn raw(&self) -> Raw {
        let roster = bytes(&self.roster);
        let scores = bytes(&self.scores);
        let quotes = bytes(&self.quotes);
        let mut query = self.query.clone();
        query["roster_sha256"] = json!(hash(&roster));
        query["score_snapshot_sha256"] = json!(hash(&scores));
        query["quote_snapshot_sha256"] = json!(hash(&quotes));
        Raw {
            query: bytes(&query),
            roster,
            scores,
            quotes,
        }
    }
    fn quote(&mut self, instrument: &str, field: &str) -> &mut Value {
        self.quotes["records"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|row| row["key"]["instrument"] == instrument && row["key"]["field"] == field)
            .unwrap()
    }
    fn score(&mut self, instrument: &str) -> &mut Value {
        self.scores["records"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|row| row["key"]["instrument"] == instrument)
            .unwrap()
    }
}
fn invoke(input: &Raw, without_python: bool) -> Output {
    let directory = tempfile::tempdir().unwrap();
    let roster = directory.path().join("roster.json");
    let scores = directory.path().join("scores.json");
    let quotes = directory.path().join("quotes.json");
    for (path, content) in [
        (&roster, &input.roster),
        (&scores, &input.scores),
        (&quotes, &input.quotes),
    ] {
        fs::write(path, content).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let state = directory.path().join("state-must-not-open");
    fs::write(&state, b"SYNTHETIC COST REPLAY preservation sentinel").unwrap();
    let mut command = Command::new(BIN);
    command
        .current_dir(directory.path())
        .arg("--state")
        .arg(&state)
        .arg("research-cost-replay")
        .arg("--roster")
        .arg(&roster)
        .arg("--scores")
        .arg(&scores)
        .arg("--quotes")
        .arg(&quotes)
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
    child.stdin.take().unwrap().write_all(&input.query).unwrap();
    let output = child.wait_with_output().unwrap();
    for (path, content) in [
        (&roster, &input.roster),
        (&scores, &input.scores),
        (&quotes, &input.quotes),
    ] {
        assert_eq!(fs::read(path).unwrap(), *content, "input bytes changed");
    }
    assert_eq!(
        fs::read(state).unwrap(),
        b"SYNTHETIC COST REPLAY preservation sentinel"
    );
    assert_eq!(
        fs::read_dir(directory.path()).unwrap().count(),
        4,
        "CLI created state or changed files"
    );
    output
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
fn invalid(raw: &Raw) {
    let output = invoke(raw, true);
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty(), "invalid input emitted a receipt");
}
fn computed(raw: &Raw) -> Value {
    let receipt = receipt(raw, false);
    assert_eq!(receipt["status"], "computed");
    assert!(receipt.get("block").unwrap().is_null());
    assert!(receipt.get("result").unwrap().is_object());
    receipt
}
fn blocked(input: &Input, stage: &str, reason: Option<&str>) -> Value {
    let receipt = receipt(&input.raw(), true);
    assert_eq!(receipt["status"], "blocked");
    assert!(receipt.get("result").unwrap().is_null());
    assert_eq!(receipt["block"]["stage"], stage);
    let actual = receipt["block"]["reason"].as_str().unwrap();
    assert!(!actual.is_empty());
    if let Some(expected) = reason {
        assert_eq!(actual, expected);
    }
    receipt
}
#[allow(clippy::too_many_arguments)]
fn assert_money(
    receipt: &Value,
    instrument: &str,
    quantity: u64,
    initial: u64,
    buy_gross: u64,
    sell_gross: u64,
    buy_fee: u64,
    sell_fee: u64,
) {
    let result = &receipt["result"];
    let after_buy = initial - buy_gross - buy_fee;
    let ending = after_buy + sell_gross - sell_fee;
    assert_eq!(result["instrument"], instrument);
    assert_eq!(result["quantity"], quantity);
    assert_eq!(result["buy_fee_minor"], buy_fee);
    assert_eq!(result["sell_fee_minor"], sell_fee);
    assert_eq!(result["ending_cash_minor"], ending);
    let gross_return = (sell_gross as f64 - buy_gross as f64) / initial as f64;
    let net_return = (ending as f64 - initial as f64) / initial as f64;
    assert!((result["gross_return"].as_f64().unwrap() - gross_return).abs() < 1e-12);
    assert!((result["net_return"].as_f64().unwrap() - net_return).abs() < 1e-12);
    let ledger = result["ledger"].as_array().unwrap();
    assert_eq!(ledger.len(), 2);
    assert_eq!(ledger[0]["cash"], after_buy);
    let positions = ledger[0]["positions"].as_object().unwrap();
    assert_eq!(positions.len(), 1);
    assert_eq!(positions[instrument].as_f64(), Some(quantity as f64));
    assert_eq!(ledger[1]["cash"], ending);
    assert_eq!(ledger[1]["positions"], json!({}));
}

#[test]
fn bundled_raw_fixture_computes_integer_fees_cash_and_account_returns() {
    let q: Value = serde_json::from_slice(QUERY).unwrap();
    assert_eq!(q["roster_sha256"], hash(ROSTER));
    assert_eq!(q["score_snapshot_sha256"], hash(SCORES));
    assert_eq!(q["quote_snapshot_sha256"], hash(QUOTES));
    assert_ne!(q["score_source_id"], q["quote_source_id"]);
    let result = computed(&Raw {
        query: QUERY.to_vec(),
        roster: ROSTER.to_vec(),
        scores: SCORES.to_vec(),
        quotes: QUOTES.to_vec(),
    });
    assert_money(&result, WINNER, 100, 1_000_000, 100_000, 110_000, 150, 220);
    assert_eq!(result["result"]["ending_cash_minor"], 1_009_630);
    assert!((result["result"]["net_return"].as_f64().unwrap() - 0.00963).abs() < 1e-12);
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
fn highest_score_is_chosen_once_and_equal_scores_use_ascii_smallest_member() {
    let mut input = Input::example();
    for row in input.scores["records"].as_array_mut().unwrap() {
        row["value"] = json!(3);
    }
    input.scores["records"].as_array_mut().unwrap().reverse();
    input.roster["members"].as_array_mut().unwrap().reverse();
    assert_money(
        &computed(&input.raw()),
        FIRST,
        100,
        1_000_000,
        100_000,
        110_000,
        150,
        220,
    );
}

#[test]
fn missing_any_member_score_blocks_instead_of_shrinking_or_substituting() {
    for missing in [FIRST, WINNER] {
        let mut input = Input::example();
        input.scores["records"]
            .as_array_mut()
            .unwrap()
            .retain(|row| row["key"]["instrument"] != missing);
        blocked(&input, "score", Some("incomplete_panel"));
    }
    let mut input = Input::example();
    input.score(WINNER)["key"]["field"] = json!("other_score");
    blocked(&input, "score", Some("incomplete_panel"));
}

#[test]
fn late_and_unknown_scores_are_not_replaced_with_future_information() {
    for clock in ["published_at_utc_s", "received_at_utc_s"] {
        let mut input = Input::example();
        input.score(WINNER)[clock] = json!(301);
        blocked(&input, "score", Some("incomplete_panel"));
    }
    let mut input = Input::example();
    let mut unknown = input.score(WINNER).clone();
    unknown["revision"] = json!(2);
    unknown["received_at_utc_s"] = Value::Null;
    input.scores["records"]
        .as_array_mut()
        .unwrap()
        .push(unknown);
    blocked(&input, "score", Some("incomplete_panel"));
}

#[test]
fn known_future_revisions_do_not_change_historical_ranking_or_execution_quotes() {
    let mut input = Input::example();
    let mut score = input.score(FIRST).clone();
    score["revision"] = json!(2);
    score["value"] = json!(9999);
    score["received_at_utc_s"] = json!(301);
    input.scores["records"].as_array_mut().unwrap().push(score);
    for (field, late) in [
        ("ask_minor", 311),
        ("bid_minor", 401),
        ("ask_lots", 311),
        ("bid_lots", 401),
    ] {
        let mut row = input.quote(WINNER, field).clone();
        row["revision"] = json!(2);
        row["value"] = json!(0);
        row["received_at_utc_s"] = json!(late);
        input.quotes["records"].as_array_mut().unwrap().push(row);
    }
    assert_money(
        &computed(&input.raw()),
        WINNER,
        100,
        1_000_000,
        100_000,
        110_000,
        150,
        220,
    );
}

#[test]
fn missing_selected_quote_or_capacity_never_uses_another_security() {
    for (field, stage) in [
        ("ask_minor", "buy"),
        ("bid_minor", "sell"),
        ("ask_lots", "buy"),
        ("bid_lots", "sell"),
    ] {
        let mut input = Input::example();
        input.quotes["records"]
            .as_array_mut()
            .unwrap()
            .retain(|row| row["key"]["instrument"] != WINNER || row["key"]["field"] != field);
        blocked(&input, stage, Some("incomplete_panel"));
    }
}

#[test]
fn quotes_require_exact_execution_time_and_both_clocks_at_that_time() {
    for (field, stage, time) in [
        ("ask_minor", "buy", 310),
        ("bid_minor", "sell", 400),
        ("ask_lots", "buy", 310),
        ("bid_lots", "sell", 400),
    ] {
        let mut input = Input::example();
        input.quote(WINNER, field)["key"]["period_end_utc_s"] = json!(time - 1);
        blocked(&input, stage, Some("incomplete_panel"));
        for clock in ["published_at_utc_s", "received_at_utc_s"] {
            let mut input = Input::example();
            input.quote(WINNER, field)[clock] = json!(time + 1);
            blocked(&input, stage, Some("incomplete_panel"));
        }
        let mut input = Input::example();
        input.quote(WINNER, field)["received_at_utc_s"] = Value::Null;
        blocked(&input, stage, Some("incomplete_panel"));
    }
}

#[test]
fn zero_or_insufficient_lot_capacity_blocks_without_partial_fill() {
    for (field, stage) in [("ask_lots", "buy"), ("bid_lots", "sell")] {
        let mut input = Input::example();
        input.quote(WINNER, field)["value"] = json!(0);
        blocked(&input, stage, Some("insufficient_liquidity"));
        let mut input = Input::example();
        input.query["lots"] = json!(2);
        input.quote(WINNER, "ask_lots")["value"] = json!(2);
        input.quote(WINNER, "bid_lots")["value"] = json!(2);
        input.quote(WINNER, field)["value"] = json!(1);
        blocked(&input, stage, Some("insufficient_liquidity"));
    }
}

#[test]
fn affordability_includes_the_buy_fee_and_exactly_funded_purchase_succeeds() {
    let mut input = Input::example();
    input.query["initial_cash_minor"] = json!(100_149);
    blocked(&input, "buy", Some("insufficient_cash"));
    input.query["initial_cash_minor"] = json!(100_150);
    assert_money(
        &computed(&input.raw()),
        WINNER,
        100,
        100_150,
        100_000,
        110_000,
        150,
        220,
    );
}

#[test]
fn fixed_quantity_multiplies_lot_size_and_lots_without_using_all_available_cash() {
    let mut input = Input::example();
    input.query["lots"] = json!(3);
    input.quote(WINNER, "ask_lots")["value"] = json!(3);
    input.quote(WINNER, "bid_lots")["value"] = json!(3);
    assert_money(
        &computed(&input.raw()),
        WINNER,
        300,
        1_000_000,
        300_000,
        330_000,
        300,
        660,
    );
}

#[test]
fn fees_round_positive_halves_up_then_apply_the_minimum_independently() {
    for (buy, sell, minimum, buy_fee, sell_fee) in
        [(4, 14, 0, 0, 1), (5, 15, 0, 1, 2), (5, 15, 3, 3, 3)]
    {
        let mut input = Input::example();
        input.query["lot_size"] = json!(1);
        input.query["initial_cash_minor"] = json!(1000);
        input.query["buy_fee_bps"] = json!(1000);
        input.query["sell_fee_bps"] = json!(1000);
        input.query["minimum_fee_minor"] = json!(minimum);
        input.quote(WINNER, "ask_minor")["value"] = json!(buy);
        input.quote(WINNER, "bid_minor")["value"] = json!(sell);
        assert_money(
            &computed(&input.raw()),
            WINNER,
            1,
            1000,
            buy,
            sell,
            buy_fee,
            sell_fee,
        );
    }
}

#[test]
fn half_open_rule_window_must_cover_decision_and_both_executions() {
    let mut input = Input::example();
    input.query["rule_from_utc_s"] = json!(301);
    blocked(&input, "rules", None);
    let mut input = Input::example();
    input.query["rule_until_utc_s"] = json!(400);
    blocked(&input, "rules", None);
    input.query["rule_from_utc_s"] = json!(300);
    input.query["rule_until_utc_s"] = json!(401);
    assert_money(
        &computed(&input.raw()),
        WINNER,
        100,
        1_000_000,
        100_000,
        110_000,
        150,
        220,
    );
}

#[test]
fn unavailable_roster_cannot_be_repaired_with_current_scores() {
    let mut input = Input::example();
    input.roster["effective_from_utc_s"] = json!(301);
    blocked(&input, "roster", None);
    let mut input = Input::example();
    input.roster["received_at_utc_s"] = Value::Null;
    blocked(&input, "roster", Some("unknown_clock"));
}

#[test]
fn source_namespaces_and_all_raw_byte_hashes_are_bound() {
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
    for field in [
        "roster_sha256",
        "score_snapshot_sha256",
        "quote_snapshot_sha256",
    ] {
        let mut raw = Input::example().raw();
        let mut query: Value = serde_json::from_slice(&raw.query).unwrap();
        query[field] = json!("0".repeat(64));
        raw.query = bytes(&query);
        invalid(&raw);
    }
    for which in ["roster", "scores", "quotes"] {
        let mut raw = Input::example().raw();
        match which {
            "roster" => raw.roster.push(b'\n'),
            "scores" => raw.scores.push(b'\n'),
            _ => raw.quotes.push(b'\n'),
        }
        invalid(&raw);
    }
}

#[test]
fn strict_query_rejects_injected_members_prices_returns_and_fractional_parameters() {
    for (field, value) in [
        ("members", json!([FIRST])),
        ("instrument", json!(FIRST)),
        ("price", json!(1)),
        ("net_return", json!(9)),
        ("validated", json!(true)),
        ("command", json!("never executed")),
    ] {
        let mut input = Input::example();
        input.query[field] = value;
        invalid(&input.raw());
    }
    for (field, value) in [
        ("score_period_end_utc_s", json!(301)),
        ("buy_utc_s", json!(299)),
        ("sell_utc_s", json!(310)),
        ("lot_size", json!(0)),
        ("lots", json!(0)),
        ("lots", json!(1.5)),
        ("buy_fee_bps", json!(10.5)),
        ("initial_cash_minor", json!(-1)),
        ("decision_utc_s", json!(300.0)),
        ("mode", json!("real")),
    ] {
        let mut input = Input::example();
        input.query[field] = value;
        invalid(&input.raw());
    }
    let mut raw = Input::example().raw();
    raw.query = b"[]".to_vec();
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
