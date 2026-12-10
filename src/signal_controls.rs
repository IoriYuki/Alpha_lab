//! A fixed, offline two-component calibration with truth labels withheld from workers.
use crate::{
    attempt_usage, fixed_python, policy, research_component, research_fixtures,
    signal_control_worker,
};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};

const PROTOCOL: &[u8] = include_bytes!("../examples/research/signal-controls/protocol.json");
const PROTOCOL_SHA: &str = "7df0292211136b6968336546f0c2a38a055279bb504b2fa942d7e93fd7c08f03";
const PANELS: [&[u8]; 3] = [
    include_bytes!("../examples/research/signal-controls/panel-1.synthetic.json"),
    include_bytes!("../examples/research/signal-controls/panel-2.synthetic.json"),
    include_bytes!("../examples/research/signal-controls/panel-3.synthetic.json"),
];
const ARMS: [&str; 2] = ["baseline", "current"];

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Truth {
    TimelyPositive,
    TimelyNull,
    LatePositivePattern,
}
#[derive(Deserialize)]
struct Case {
    id: String,
    truth: Truth,
    input_sha256: String,
}

fn plan() -> Result<Value> {
    ensure!(
        policy::hash(PROTOCOL) == PROTOCOL_SHA,
        "frozen signal protocol changed"
    );
    let protocol: Value = serde_json::from_slice(PROTOCOL)?;
    let cases = protocol["cases"]
        .as_array()
        .context("missing frozen panels")?;
    ensure!(
        cases.len() == PANELS.len() && protocol["arms"] == json!(ARMS),
        "invalid controls"
    );
    for (case, panel) in cases.iter().zip(PANELS) {
        ensure!(
            case["input_sha256"] == policy::hash(panel),
            "frozen panel changed"
        );
    }
    let limits = &protocol["budget"];
    ensure!(
        limits["cpu_seconds_per_worker"] == fixed_python::COMPONENT_CPU_SECONDS
            && limits["wall_seconds_per_worker"] == fixed_python::COMPONENT_WALL_SECONDS,
        "worker limits changed"
    );
    let upstream = &protocol["upstream"];
    ensure!(
        upstream["rdagent_commit"] == research_component::RDAGENT_COMMIT
            && upstream["baseline_qlib_commit"] == research_component::BASELINE_COMMIT
            && upstream["current_qlib_commit"] == research_component::CURRENT_COMMIT,
        "upstream commits changed"
    );
    let pins = research_component::source_pins();
    for (path, hash) in upstream["source_sha256"]
        .as_object()
        .context("missing source pins")?
    {
        ensure!(
            pins.as_array()
                .context("missing component pins")?
                .iter()
                .any(|pin| pin["path"] == path.as_str() && pin["sha256"] == *hash),
            "upstream source changed"
        );
    }
    let workers = json!({"baseline":signal_control_worker::worker_sha256("baseline")?,
        "current":signal_control_worker::worker_sha256("current")?});
    Ok(
        json!({"schema_version":1,"scope":"synthetic_signal_control_plan","protocol":protocol,
        "protocol_sha256":PROTOCOL_SHA,"worker_sha256":workers,"runtime":research_component::runtime(),
        "executable_sha256":research_fixtures::executable_identity()?["sha256"],
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false}),
    )
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Outcome {
    Signal,
    NoSignal,
    Rejected,
    Unknown,
}
impl Outcome {
    fn name(self) -> &'static str {
        match self {
            Self::Signal => "signal",
            Self::NoSignal => "no_signal",
            Self::Rejected => "rejected",
            Self::Unknown => "unknown",
        }
    }
}

fn classify(receipt: &Value, cutoff: f64) -> Result<Outcome> {
    if receipt["status"] == "rejected" && receipt["reason"] == "invalid_asof_order" {
        return Ok(Outcome::Rejected);
    }
    ensure!(receipt["status"] == "computed", "invalid component outcome");
    let periods = receipt["periods"].as_array().context("missing periods")?;
    let schedule = research_component::periods();
    let expected = schedule.as_array().context("missing scheduled periods")?;
    ensure!(
        periods.len() == expected.len(),
        "incomplete scheduled periods"
    );
    let mut detected = true;
    for (period, expected) in periods.iter().zip(expected) {
        for field in ["decision_utc_s", "label_end_utc_s", "sample_size"] {
            ensure!(
                period[field] == expected[field],
                "mismatched component period"
            );
        }
        let rank = period["rank_ic"].as_f64().context("missing rank IC")?;
        ensure!((-1.0..=1.0).contains(&rank), "invalid rank IC");
        detected &= rank >= cutoff;
    }
    Ok(if detected {
        Outcome::Signal
    } else {
        Outcome::NoSignal
    })
}

#[derive(Default)]
struct Confusion {
    tp: u32,
    tn: u32,
    fp: u32,
    fn_: u32,
    unknown_positive: u32,
    unknown_negative: u32,
}
impl Confusion {
    fn observe(&mut self, positive: bool, prediction: Option<bool>) {
        match (positive, prediction) {
            (true, Some(true)) => self.tp += 1,
            (true, Some(false)) => self.fn_ += 1,
            (false, Some(true)) => self.fp += 1,
            (false, Some(false)) => self.tn += 1,
            (true, None) => self.unknown_positive += 1,
            (false, None) => self.unknown_negative += 1,
        }
    }
    fn report(&self) -> Value {
        fn rate(numerator: u32, correct: u32, unknown: u32) -> Value {
            let denominator = numerator + correct + unknown;
            let value = (unknown == 0 && denominator > 0)
                .then(|| f64::from(numerator) / f64::from(denominator));
            json!({"numerator":numerator,"denominator":denominator,"unknown":unknown,"value":value})
        }
        json!({"true_positive":self.tp,"true_negative":self.tn,"false_positive":self.fp,
            "false_negative":self.fn_,"unknown":self.unknown_positive+self.unknown_negative,
            "false_positive_rate":rate(self.fp,self.tn,self.unknown_negative),
            "false_negative_rate":rate(self.fn_,self.tp,self.unknown_positive)})
    }
}

fn score_case(truth: Truth, outcome: Outcome, signal: &mut Confusion, leakage: &mut Confusion) {
    let late = matches!(truth, Truth::LatePositivePattern);
    if !late {
        let prediction = match outcome {
            Outcome::Signal => Some(true),
            Outcome::NoSignal => Some(false),
            _ => None,
        };
        signal.observe(matches!(truth, Truth::TimelyPositive), prediction);
    }
    leakage.observe(
        late,
        (outcome != Outcome::Unknown).then_some(outcome == Outcome::Rejected),
    );
}

fn trial(
    arm: &str,
    case: &Case,
    panel: &[u8],
    cutoff: f64,
    worker_sha: &Value,
) -> (Outcome, Value) {
    let (executed, usage) = attempt_usage::measure(|| signal_control_worker::evaluate(arm, panel));
    let classified = executed.and_then(|receipt| {
        ensure!(
            receipt["input_sha256"] == case.input_sha256,
            "worker input mismatch"
        );
        let outcome = classify(&receipt, cutoff)?;
        Ok((outcome, receipt))
    });
    let (outcome, reason, receipt) = match classified {
        Ok((outcome, receipt)) => {
            let reason = if outcome == Outcome::Rejected {
                Some("invalid_asof_order")
            } else {
                None
            };
            (outcome, reason, receipt)
        }
        Err(error) => {
            let reason = error
                .downcast_ref::<fixed_python::ComponentLimit>()
                .map_or("execution_or_receipt_unavailable", |limit| {
                    limit.error_code()
                });
            (Outcome::Unknown, Some(reason), Value::Null)
        }
    };
    (
        outcome,
        json!({"case_id":case.id,"input_sha256":case.input_sha256,"worker_sha256":worker_sha,
        "outcome":outcome.name(),"reason":reason,"receipt":receipt,"usage":usage}),
    )
}

pub fn evaluate(plan_only: bool) -> Result<Value> {
    let plan = plan()?;
    if plan_only {
        return Ok(plan);
    }
    let cases: Vec<Case> = serde_json::from_value(plan["protocol"]["cases"].clone())?;
    let cutoff = plan["protocol"]["signal_rule"]["min_each_period"]
        .as_f64()
        .context("missing cutoff")?;
    let mut arms = serde_json::Map::new();
    let mut complete = true;
    let mut wrong = false;
    for arm in ARMS {
        let mut signal = Confusion::default();
        let mut leakage = Confusion::default();
        let mut attempts = Vec::with_capacity(cases.len());
        for (case, panel) in cases.iter().zip(PANELS) {
            let (outcome, row) = trial(arm, case, panel, cutoff, &plan["worker_sha256"][arm]);
            attempts.push(row);
            score_case(case.truth, outcome, &mut signal, &mut leakage);
        }
        for scored in [&signal, &leakage] {
            complete &= scored.unknown_positive + scored.unknown_negative == 0;
            wrong |= scored.fp + scored.fn_ > 0;
        }
        arms.insert(
            arm.to_owned(),
            json!({"attempts":attempts,"signal":signal.report(),"leakage":leakage.report()}),
        );
    }
    Ok(
        json!({"schema_version":1,"scope":"synthetic_signal_control_comparison","plan":plan,"arms":arms,
        "status":if complete {"complete"} else {"incomplete"},
        "expectations_met":if wrong {Some(false)} else {complete.then_some(true)},
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,
        "full_rdagent_workflow_executed":false,"market_out_of_sample":null}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn thresholds_require_both_scheduled_signed_ranks() {
        let computed = |a, b| {
            let mut periods = research_component::periods();
            periods[0]["rank_ic"] = json!(a);
            periods[1]["rank_ic"] = json!(b);
            json!({"status":"computed","periods":periods})
        };
        assert!(classify(&computed(0.9, 1.0), 0.9).unwrap() == Outcome::Signal);
        for (a, b) in [(1.0, 0.89), (-1.0, -1.0)] {
            assert!(classify(&computed(a, b), 0.9).unwrap() == Outcome::NoSignal);
        }
        let mut bad = computed(1.0, 1.0);
        bad["periods"][1]["sample_size"] = json!(1);
        assert!(classify(&bad, 0.9).is_err());
        assert!(classify(
            &json!({"status":"rejected","reason":"calculation_failed"}),
            0.9
        )
        .is_err());
    }

    #[test]
    fn a_wrong_timing_verdict_counts_even_when_signal_is_unscored() {
        let mut signal = Confusion::default();
        let mut leakage = Confusion::default();
        score_case(
            Truth::TimelyPositive,
            Outcome::Rejected,
            &mut signal,
            &mut leakage,
        );
        score_case(
            Truth::TimelyNull,
            Outcome::Signal,
            &mut signal,
            &mut leakage,
        );
        score_case(
            Truth::LatePositivePattern,
            Outcome::Signal,
            &mut signal,
            &mut leakage,
        );
        assert_eq!(leakage.report()["false_positive_rate"]["value"], 0.5);
        assert_eq!(leakage.report()["false_negative_rate"]["value"], 1.0);
        assert_eq!(signal.report()["false_positive_rate"]["value"], 1.0);
        assert_eq!(signal.report()["false_negative_rate"]["unknown"], 1);
        assert!(signal.report()["false_negative_rate"]["value"].is_null());
    }

    #[test]
    fn unobserved_cases_keep_their_original_denominators() {
        let mut m = Confusion::default();
        m.observe(true, Some(false));
        m.observe(false, Some(true));
        m.observe(false, None);
        assert_eq!(
            m.report()["false_negative_rate"],
            json!({"value":1.0,"numerator":1,"denominator":1,"unknown":0})
        );
        assert_eq!(
            m.report()["false_positive_rate"],
            json!({"value":null,"numerator":1,"denominator":2,"unknown":1})
        );
        assert!(Confusion::default().report()["false_negative_rate"]["value"].is_null());
    }
}
