//! Pure, synthetic research-contract preflight. Never scientific validation or approval.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};

pub const POLICY_VERSION: &str = "research-preflight-v1";
pub const ASSERTIONS: [&str; 15] = [
    "license",
    "pit",
    "delisted_coverage",
    "lineage",
    "lookahead",
    "cost_model",
    "liquidity",
    "capacity",
    "market_rules",
    "independent_recompute",
    "out_of_sample",
    "multiple_testing",
    "parameter_stability",
    "marginal_alpha",
    "failed_trials_retained",
];
const MAX_SAFE_NUMBER: f64 = 9_007_199_254_740_991.0;

fn fields(v: &Value, names: &[&str]) -> Result<()> {
    let obj = v.as_object().context("invalid_input")?;
    ensure!(
        obj.len() == names.len() && names.iter().all(|n| obj.contains_key(*n)),
        "invalid_input"
    );
    Ok(())
}
fn text(v: &Value, max: usize) -> Result<&str> {
    let s = v.as_str().context("invalid_input")?;
    ensure!(
        !s.trim().is_empty() && s.chars().count() <= max && !s.contains('\0'),
        "invalid_input"
    );
    Ok(s)
}
fn choice<'a>(v: &'a Value, choices: &[&str]) -> Result<&'a str> {
    let s = v.as_str().context("invalid_input")?;
    ensure!(choices.contains(&s), "invalid_input");
    Ok(s)
}
fn number(v: &Value) -> Result<f64> {
    let n = v.as_f64().context("invalid_input")?;
    // A JSON/JS interoperability bound, not an economic admission threshold.
    ensure!(
        n.is_finite() && (0.0..=MAX_SAFE_NUMBER).contains(&n),
        "invalid_input"
    );
    Ok(n)
}
fn integer(v: &Value, min: u64, max: u64) -> Result<u64> {
    let n = v.as_u64().context("invalid_input")?;
    ensure!((min..=max).contains(&n), "invalid_input");
    Ok(n)
}
fn gate(gates: &mut Vec<Value>, id: &str, status: &str, message: &str) {
    gates.push(json!({"id":id,"status":status,"message":message}));
}

/// Bounded JSON in, deterministic JSON out. No files, network, model, registry or database.
/// Assertions and hashes are user-supplied synthetic fixtures, not verified evidence.
pub fn evaluate(input: &Value) -> Result<Value> {
    ensure!(serde_json::to_vec(input)?.len() <= 65_536, "invalid_input");
    fields(
        input,
        &[
            "schema_version",
            "mode",
            "profile",
            "candidate",
            "planned",
            "bindings",
            "assertions",
            "f1_adv60",
        ],
    )?;
    ensure!(
        input["schema_version"] == 1 && input["mode"] == "synthetic_contract",
        "invalid_input"
    );
    let profile = &input["profile"];
    fields(
        profile,
        &[
            "market",
            "universe",
            "strategy",
            "capital",
            "currency",
            "long_only",
            "leverage",
            "budget",
        ],
    )?;
    choice(&profile["market"], &["CN_A", "US_EQUITY", "OTHER"])?;
    text(&profile["universe"], 200)?;
    choice(
        &profile["strategy"],
        &["factor_long_only", "portfolio_long_only"],
    )?;
    ensure!(number(&profile["capital"])? > 0.0, "invalid_input");
    choice(&profile["currency"], &["CNY", "USD"])?;
    let long_only = profile["long_only"].as_bool().context("invalid_input")?;
    let leverage = number(&profile["leverage"])?;
    let budget = &profile["budget"];
    fields(
        budget,
        &["max_experiments", "max_compute_seconds", "max_cost_units"],
    )?;
    let max_experiments = integer(&budget["max_experiments"], 1, 100_000)?;
    let max_seconds = integer(&budget["max_compute_seconds"], 1, 31_536_000)?;
    let max_cost = number(&budget["max_cost_units"])?;
    let candidate = &input["candidate"];
    fields(candidate, &["id", "hypothesis"])?;
    let candidate_id = text(&candidate["id"], 80)?;
    text(&candidate["hypothesis"], 2000)?;
    let planned = &input["planned"];
    fields(planned, &["experiments", "compute_seconds", "cost_units"])?;
    let experiments = integer(&planned["experiments"], 1, MAX_SAFE_NUMBER as u64)?;
    let seconds = integer(&planned["compute_seconds"], 0, MAX_SAFE_NUMBER as u64)?;
    let cost = number(&planned["cost_units"])?;
    let mut gates = Vec::new();
    gate(
        &mut gates,
        "retail_constraints",
        if long_only && leverage <= 1.0 {
            "pass"
        } else {
            "fail"
        },
        "Draft must be long-only with gross exposure/capital at most 1; no trades were simulated.",
    );
    for (id, ok) in [
        ("experiment_budget", experiments <= max_experiments),
        ("compute_budget", seconds <= max_seconds),
        ("cost_budget", cost <= max_cost),
    ] {
        gate(
            &mut gates,
            id,
            if ok { "pass" } else { "fail" },
            "Compares declared plan to declared budget only; this does not enforce runtime spend.",
        );
    }
    let bindings = &input["bindings"];
    let binding_names = ["code_sha256", "data_sha256", "protocol_sha256"];
    fields(bindings, &binding_names)?;
    for name in binding_names {
        let v = &bindings[name];
        if !v.is_null() {
            let s = v.as_str().context("invalid_input")?;
            ensure!(
                s.len() == 64
                    && s.bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
                "invalid_input"
            );
        }
        gate(&mut gates, name, if v.is_null() {"blocked"} else {"pass"},
            "Checks digest presence and format only; referenced bytes and lineage are not verified.");
    }
    fields(&input["assertions"], &ASSERTIONS)?;
    let mut passed = 0;
    for name in ASSERTIONS {
        let status = choice(&input["assertions"][name], &["pass", "fail", "unknown"])?;
        if status == "pass" {
            passed += 1;
        }
        gate(&mut gates, name, if status == "unknown" {"blocked"} else {status},
            "Unverified synthetic assertion; no primary evidence or independent calculation was checked.");
    }
    let f1 = adv60(&input["f1_adv60"])?;
    if f1["status"] != "not_supplied" {
        gate(&mut gates, "f1_adv60", f1["status"].as_str().unwrap(),
            "Fixed 60-slot synthetic arithmetic only. Missing or unproven zero stays unknown; zero denominator blocks. Calendar, source and historical clocks are unverified.");
    }
    let (contract_status, status) = if gates.iter().any(|g| g["status"] == "fail") {
        ("fail", "validation_failed")
    } else if gates.iter().any(|g| g["status"] == "blocked") {
        ("blocked", "data_blocked")
    } else {
        ("pass", "research_candidate")
    };
    Ok(json!({
        "schema_version":1, "provenance":crate::PROVENANCE,
        "scope":"synthetic_contract_check", "policy_version":POLICY_VERSION,
        "request_sha256":crate::policy::digest(input), "candidate_id":candidate_id,
        "contract_status":contract_status, "status":status,
        "validated":false, "deployment_permitted":false,
        "gates":gates,
        "metrics":{"net_return":null,"out_of_sample_return":null,"max_drawdown":null,
            "capacity":null,"factor_redundancy":null,"marginal_contribution":null},
        "evidence_completeness":{"passed":passed,"total":ASSERTIONS.len(),
            "ratio":passed as f64 / ASSERTIONS.len() as f64,"scope":"synthetic_assertions"},
        "f1_adv60":f1,
        "limitations":[
            "Synthetic contract preflight only. All assertions and hashes are unverified; pass is not scientific validation.",
            "No data access, backtest, model call, experiment registration, task execution, budget reservation or deployment approval occurred.",
            "Metrics remain unknown. Real admission requires licensed PIT evidence, calibrated market constraints and independent out-of-sample verification.",
            "F1 real activation remains blocked; F2 primary contract was not retrieved; F4 draft rules are not universal trading thresholds."
        ]
    }))
}

fn adv60(value: &Value) -> Result<Value> {
    if value.is_null() {
        return Ok(json!({"status":"not_supplied","mean":null}));
    }
    fields(value, &["amounts", "proven_zero"])?;
    let amounts = value["amounts"].as_array().context("invalid_input")?;
    let zero = value["proven_zero"].as_array().context("invalid_input")?;
    ensure!(amounts.len() == 60 && zero.len() == 60, "invalid_input");
    let mut unknown = false;
    let mut mean = 0.0;
    for (index, (amount, proof)) in amounts.iter().zip(zero).enumerate() {
        let proof = proof.as_bool().context("invalid_input")?;
        if amount.is_null() {
            unknown = true;
            continue;
        }
        let n = number(amount)?;
        if n == 0.0 && !proof {
            unknown = true;
        }
        ensure!(!proof || n == 0.0, "invalid_input");
        // Online mean keeps a constant window inside its numeric range and avoids
        // underflow from dividing each tiny positive amount by 60 before summing.
        // A missing slot still makes the final result null, never a shorter average.
        mean += (n - mean) / (index + 1) as f64;
    }
    Ok(if unknown {
        json!({"status":"blocked","mean":null})
    } else if mean == 0.0 {
        json!({"status":"blocked","mean":0.0})
    } else {
        json!({"status":"pass","mean":mean})
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    pub fn fixture() -> Value {
        serde_json::from_str(include_str!("../examples/research/draft.synthetic.json")).unwrap()
    }
    fn complete() -> Value {
        let mut v = fixture();
        for name in ASSERTIONS {
            v["assertions"][name] = json!("pass");
        }
        for name in ["code_sha256", "data_sha256", "protocol_sha256"] {
            v["bindings"][name] = json!("a".repeat(64));
        }
        v
    }
    #[test]
    fn unknown_evidence_stays_blocked_and_metrics_unknown() {
        let r = evaluate(&fixture()).unwrap();
        assert_eq!(r["status"], "data_blocked");
        assert_eq!(r["evidence_completeness"]["passed"], 0);
        assert!(r["metrics"]
            .as_object()
            .unwrap()
            .values()
            .all(Value::is_null));
    }
    #[test]
    fn all_pass_cannot_mint_scientific_validation_or_permission() {
        let v = complete();
        let r = evaluate(&v).unwrap();
        assert_eq!(r["contract_status"], "pass");
        assert_eq!(r["status"], "research_candidate");
        assert_eq!(r["validated"], false);
        assert_eq!(r["deployment_permitted"], false);
        assert_eq!(r["request_sha256"], crate::policy::digest(&v));
        assert_eq!(r, evaluate(&v).unwrap());
    }
    #[test]
    fn forged_scopes_statuses_metrics_and_unknown_fields_are_rejected() {
        for (key, value) in [
            ("validated", json!(true)),
            ("status", json!("validated")),
            ("metrics", json!({"net_return":1})),
            ("upstream", json!("http://localhost")),
        ] {
            let mut v = complete();
            v[key] = value;
            assert!(evaluate(&v).is_err(), "{key}");
        }
        let mut v = complete();
        v["mode"] = json!("real");
        assert!(evaluate(&v).is_err());
        let mut v = complete();
        v["profile"]["path"] = json!("/tmp/data");
        assert!(evaluate(&v).is_err());
    }
    #[test]
    fn failed_assertion_dominates_unknowns_without_granting_authority() {
        let mut v = fixture();
        v["assertions"]["pit"] = json!("fail");
        let r = evaluate(&v).unwrap();
        assert_eq!(r["status"], "validation_failed");
        assert_eq!(r["deployment_permitted"], false);
    }
    #[test]
    fn shorting_leverage_and_each_budget_overrun_fail() {
        for path in ["long_only", "leverage"] {
            let mut v = complete();
            v["profile"][path] = if path == "long_only" {
                json!(false)
            } else {
                json!(1.01)
            };
            assert_eq!(evaluate(&v).unwrap()["contract_status"], "fail");
        }
        for (plan, limit) in [
            ("experiments", "max_experiments"),
            ("compute_seconds", "max_compute_seconds"),
            ("cost_units", "max_cost_units"),
        ] {
            let mut v = complete();
            v["planned"][plan] = json!(v["profile"]["budget"][limit].as_u64().unwrap() + 1);
            assert_eq!(evaluate(&v).unwrap()["contract_status"], "fail");
        }
    }
    #[test]
    fn malformed_types_hashes_and_numeric_extremes_are_rejected() {
        for value in [json!(-1), json!(0), json!("100"), json!(true), json!(1e100)] {
            let mut v = fixture();
            v["profile"]["capital"] = value;
            assert!(evaluate(&v).is_err());
        }
        let mut v = fixture();
        v["planned"]["experiments"] = json!(1.5);
        assert!(evaluate(&v).is_err());
        let mut v = fixture();
        v["bindings"]["code_sha256"] = json!("A".repeat(64));
        assert!(evaluate(&v).is_err());
        let mut v = fixture();
        v["assertions"].as_object_mut().unwrap().remove("license");
        assert!(evaluate(&v).is_err());
        let mut v = fixture();
        v["assertions"]["license"] = json!(true);
        assert!(evaluate(&v).is_err());
    }
    #[test]
    fn f1_fixed_sixty_distinguishes_missing_from_proven_zero() {
        let mut v = complete();
        v["f1_adv60"] = json!({"amounts":vec![json!(60);60],"proven_zero":vec![false;60]});
        v["f1_adv60"]["amounts"][59] = Value::Null;
        assert_eq!(
            evaluate(&v).unwrap()["f1_adv60"],
            json!({"status":"blocked","mean":null})
        );
        v["f1_adv60"]["amounts"][59] = json!(0);
        assert_eq!(evaluate(&v).unwrap()["f1_adv60"]["mean"], Value::Null);
        v["f1_adv60"]["proven_zero"][59] = json!(true);
        assert_eq!(
            evaluate(&v).unwrap()["f1_adv60"],
            json!({"status":"pass","mean":59.0})
        );
        v["f1_adv60"]["amounts"].as_array_mut().unwrap().pop();
        assert!(evaluate(&v).is_err());
    }
    #[test]
    fn f1_constant_windows_preserve_numeric_extremes() {
        for amount in [MAX_SAFE_NUMBER, f64::from_bits(1)] {
            let mut v = complete();
            v["f1_adv60"] = json!({"amounts":vec![amount;60],"proven_zero":vec![false;60]});
            let r = evaluate(&v).unwrap();
            assert_eq!(r["f1_adv60"]["status"], "pass");
            assert_eq!(r["f1_adv60"]["mean"], json!(amount));
        }
    }
    #[test]
    fn f1_all_zero_denominator_blocks_and_conflicting_proof_is_rejected() {
        let mut v = complete();
        v["f1_adv60"] = json!({"amounts":vec![0;60],"proven_zero":vec![true;60]});
        let r = evaluate(&v).unwrap();
        assert_eq!(r["f1_adv60"], json!({"status":"blocked","mean":0.0}));
        assert_eq!(r["status"], "data_blocked");
        v["f1_adv60"]["amounts"][0] = json!(1);
        assert!(evaluate(&v).is_err());
    }
}
