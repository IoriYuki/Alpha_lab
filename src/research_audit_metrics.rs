//! Bounded verification of archived synthetic receipts from their original input bytes.
//! PIT uses a separate small Rust oracle; portfolio is explicitly same-engine replay.
use crate::policy;
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, fs::File, io::Read, sync::OnceLock};

pub const VERIFIER_VERSION: &str = "research-audit-metrics-v1";
const QLIB: &str = "8a165037314818e6d6b93dc165841e5582063a74";
const TOLERANCE: f64 = 1e-12;
static EXECUTABLE_SHA: OnceLock<String> = OnceLock::new();

struct Source {
    slot: &'static str,
    path: &'static str,
    original: &'static str,
    pin: &'static str,
    content: String,
}
macro_rules! source {
    ($slot:literal, $path:literal, $pin:literal) => {{
        let original = include_str!(concat!("../", $path));
        Source {
            slot: $slot,
            path: $path,
            original,
            pin: $pin,
            content: original.to_owned(),
        }
    }};
}

fn sources(fixture: &str) -> Result<Vec<Source>> {
    let mut sources = match fixture {
        "pit_ic_v1" | "pit_ic_late_v1" => vec![
            source!(
                "query",
                "examples/research/pit-ic/query.synthetic.json",
                "308c2a1f4658aa4fad6a2926617a73fb26e38a2a20bd9879094ce10db030ec9b"
            ),
            source!(
                "roster",
                "examples/research/pit-ic/roster.synthetic.json",
                "647081e697bdc0ef072208a38feab83a9294dd4f96e27e8b237344474be4597b"
            ),
            source!(
                "scores",
                "examples/research/pit-ic/scores.synthetic.json",
                "1afb3fdf292245198c883b8ec0a4be16b3567771d4eb83b0afff47cb194449b2"
            ),
            source!(
                "prices",
                "examples/research/pit-ic/prices.synthetic.json",
                "b57df84927e72dc1a29ed3f958fd34b72b577e32012ac4af1b5fd98186ca2a6e"
            ),
        ],
        "portfolio_v1" => vec![
            source!(
                "query",
                "examples/research/portfolio/query.synthetic.json",
                "5b64d4846384d8f2129b13bc6460babe7e674edb4cf4ba92c3b110a486293389"
            ),
            source!(
                "roster1",
                "examples/research/portfolio/roster1.synthetic.json",
                "01b12534ad29107ef24d47105baf40ab9a1f4ce29f7d7e8ce36ec1e2fbd8c9a4"
            ),
            source!(
                "roster2",
                "examples/research/portfolio/roster2.synthetic.json",
                "690b0dbc3cb299365dd9f1a535fc676df3bc02c210086cf34aaac1cd5b0184de"
            ),
            source!(
                "roster3",
                "examples/research/portfolio/roster3.synthetic.json",
                "7cf1bf9ecb5aecb003e3ef0c7a9a74240f60b7096d4b429e8c1dc3f4c7b91cdf"
            ),
            source!(
                "scores",
                "examples/research/portfolio/scores.synthetic.json",
                "5e9a09bf863502b778b3ec35ba97fa8c2768baaca293f3c8ff80caa5ab009422"
            ),
            source!(
                "quotes",
                "examples/research/portfolio/quotes.synthetic.json",
                "f6836604d86d273df79d621a60bf99a73796170e531e9fd01c90382fd5c376f6"
            ),
        ],
        _ => anyhow::bail!("unsupported archived recipe"),
    };
    for source in &sources {
        ensure!(
            policy::hash(source.original.as_bytes()) == source.pin,
            "verifier embedded source pin changed"
        );
    }
    if fixture == "pit_ic_late_v1" {
        // This exact v1 negative fixture changes only the first score's receipt clock.
        sources[2].content = sources[2].original.replacen(
            "\"received_at_utc_s\": 210",
            "\"received_at_utc_s\": 301",
            1,
        );
        sources[0].content = sources[0]
            .original
            .replace(sources[2].pin, &policy::hash(sources[2].content.as_bytes()));
    }
    Ok(sources)
}

fn sha(value: &Value) -> bool {
    value.as_str().is_some_and(|value| {
        value.len() == 64
            && value
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}
fn checked_manifest(value: &Value) -> Result<()> {
    ensure!(
        value.as_object().is_some_and(|v| v.len() == 2)
            && value["manifest"].is_object()
            && value["sha256"] == policy::digest(&value["manifest"]),
        "manifest digest mismatch"
    );
    Ok(())
}

fn frozen_sources(definition: &Value) -> Result<Vec<Source>> {
    ensure!(
        definition["schema_version"] == 1
            && definition["scope"] == "synthetic_research_recipe"
            && definition["synthetic_only"] == true
            && definition["research_validated"] == false
            && definition["deployment_permitted"] == false,
        "unsupported definition scope"
    );
    let fixture = definition["fixture"]
        .as_str()
        .context("missing fixed recipe")?;
    let sources = sources(fixture)?;
    let documents = definition["inputs"]["documents"]
        .as_array()
        .context("missing original documents")?;
    ensure!(
        documents.len() == sources.len(),
        "incomplete original document set"
    );
    for (document, source) in documents.iter().zip(&sources) {
        let expected = json!({"slot":source.slot,"source":source.path,"embedded_source_sha256":source.pin,
            "sha256":policy::hash(source.content.as_bytes()),"bytes":source.content.len(),
            "encoding":"utf-8","content":source.content});
        ensure!(
            *document == expected,
            "original document bytes or source pin not recognized"
        );
    }
    ensure!(
        definition["inputs"]["sha256"] == policy::digest(&definition["inputs"]["documents"]),
        "input manifest digest mismatch"
    );
    for name in ["recipe", "code", "policy"] {
        checked_manifest(&definition[name])?;
    }
    let manifest = &definition["recipe"]["manifest"];
    let transformation = if fixture == "pit_ic_late_v1" {
        json!({"version":1,"kind":"first_score_received_after_decision","base_fixture":"pit_ic_v1",
            "record_index":0,"received_at_utc_s":301,
            "serialization":"single_literal_replacement_preserving_other_source_bytes","query_digest_rebound":true})
    } else {
        Value::Null
    };
    ensure!(
        *manifest
            == json!({"id":fixture,"version":1,
        "calculator":if fixture=="portfolio_v1" {"asof::portfolio::evaluate"} else {"asof::pit_ic::evaluate"},
        "inputs_sha256":definition["inputs"]["sha256"],"transformation":transformation}),
        "unsupported recipe version or transformation"
    );
    let mut environment = definition["environment"].clone();
    let environment_hash = environment
        .as_object_mut()
        .context("missing environment binding")?
        .remove("sha256")
        .context("missing environment digest")?;
    ensure!(
        environment_hash == policy::digest(&environment) && environment["qlib_commit"] == QLIB,
        "environment binding mismatch"
    );
    let question = definition["question"]
        .as_str()
        .context("missing question binding")?;
    ensure!(
        !question.trim().is_empty()
            && question.len() <= 8000
            && question.chars().count() <= 2000
            && !question.contains('\0')
            && definition["budget_units"]
                .as_u64()
                .is_some_and(|n| (1..=10).contains(&n)),
        "invalid frozen question or budget"
    );
    let p = &definition["policy"]["manifest"];
    ensure!(
        p["version"] == "synthetic-research-recipes-v1"
            && p["preflight_version"] == "research-preflight-v1"
            && p["fixture"] == fixture
            && p["question_sha256"] == policy::hash(question.as_bytes())
            && p["budget_units"] == definition["budget_units"]
            && p["recipe_sha256"] == definition["recipe"]["sha256"]
            && p["code_sha256"] == definition["code"]["sha256"]
            && p["environment_sha256"] == environment_hash,
        "policy or version binding mismatch"
    );
    let code = &definition["code"]["manifest"];
    ensure!(
        code["package"] == "alpha-lab"
            && code["package_version"] == "0.1.0"
            && code["executable"]["kind"] == "running_linux_executable_bytes"
            && sha(&code["executable"]["sha256"])
            && code["executable"]["bytes"]
                .as_u64()
                .is_some_and(|n| n > 0 && n <= 512 * 1024 * 1024),
        "unsupported archived executable binding"
    );
    let request = &definition["preflight"]["request"];
    let preflight = &definition["preflight"]["receipt"];
    ensure!(
        request["bindings"]["code_sha256"] == definition["code"]["sha256"]
            && request["bindings"]["data_sha256"] == definition["inputs"]["sha256"]
            && request["bindings"]["protocol_sha256"] == definition["policy"]["sha256"]
            && preflight["request_sha256"] == policy::digest(request)
            && preflight["scope"] == "synthetic_contract_check"
            && preflight["policy_version"] == "research-preflight-v1"
            && preflight["contract_status"] == "blocked"
            && preflight["validated"] == false
            && preflight["deployment_permitted"] == false,
        "scientific preflight binding is missing or changed"
    );
    Ok(sources)
}

struct Audit {
    method: &'static str,
    checks: Vec<Value>,
    metrics: Vec<String>,
    blocked: bool,
    mismatch: bool,
}
impl Audit {
    fn new() -> Self {
        Self {
            method: "none",
            checks: vec![],
            metrics: vec![],
            blocked: false,
            mismatch: false,
        }
    }
    fn check(&mut self, id: &str, expected: Value, observed: Value, metric: bool, message: &str) {
        let matched = expected == observed;
        self.mismatch |= !matched;
        if matched && metric {
            self.metrics.push(id.to_owned());
        }
        self.checks.push(json!({"id":id,"status":if matched {"matched"} else {"mismatch"},"expected":expected,"observed":observed,"message":message}));
    }
    fn number(&mut self, id: &str, expected: f64, observed: &Value, message: &str) {
        let matched = observed.as_f64().is_some_and(|n| {
            n.is_finite() && (n - expected).abs() <= TOLERANCE + TOLERANCE * expected.abs()
        });
        self.mismatch |= !matched;
        if matched {
            self.metrics.push(id.to_owned());
        }
        self.checks.push(json!({"id":id,"status":if matched {"matched"} else {"mismatch"},"expected":expected,"observed":observed,"message":message}));
    }
    fn block(&mut self, id: &str, message: &str) {
        self.blocked = true;
        self.checks.push(
            json!({"id":id,"status":"blocked","expected":null,"observed":null,"message":message}),
        );
    }
    fn finish(self, definition: &Value, result: &Value) -> Value {
        json!({"schema_version":1,"scope":"synthetic_metric_audit","verifier_version":VERIFIER_VERSION,
            "method":self.method,"verdict":if self.mismatch {"mismatch"} else if self.blocked {"blocked"} else {"matched"},
            "checks":self.checks,"verified_metrics":self.metrics,
            "definition_sha256":policy::digest(definition),"result_sha256":policy::digest(result),
            "numeric_tolerance":{"absolute":TOLERANCE,"relative":TOLERANCE},
            "limitations":[
                "Only the exact pinned synthetic recipes and listed checks are covered. A match is not scientific validation or adoption.",
                "PIT coefficients are independently recomputed from original bytes using a separate bounded Rust oracle; author worker_input is only compared afterward.",
                "Portfolio checks are controlled recomputation with the same Rust/Qlib engine, not an independent implementation; only the identical running executable is accepted.",
                "PIT archived code identity is checked as a digest-bound declaration, not re-attested from an archived executable.",
                "There is no independent out-of-sample, statistical significance, capacity, data-license, full trading-rule or real-market evaluation.",
                "Drawdown is limited to the original recipe's recorded valuation times, not continuous or intraday maximum drawdown.",
                "Declared dependency versions are not dependency-binary attestations; the existing portfolio worker reports no actual runtime versions."
            ],"synthetic_only":true,"research_validated":false,"deployment_permitted":false})
    }
}

fn u64_field(value: &Value, key: &str) -> Result<u64> {
    value[key].as_u64().context("missing fixed integer input")
}
fn rows(value: &Value) -> Result<&Vec<Value>> {
    value["records"].as_array().context("missing raw records")
}

/// This selector is deliberately separate from asof::Snapshot/select_panel.
/// Recognized sources have exactly one revision for each key; broader revision policies block.
fn observation(
    snapshot: &Value,
    instrument: &str,
    field: &str,
    period: u64,
    cutoff: u64,
) -> Result<Option<(f64, u64)>> {
    let selected = rows(snapshot)?
        .iter()
        .filter(|r| {
            r["key"]["instrument"] == instrument
                && r["key"]["field"] == field
                && r["key"]["period_end_utc_s"] == period
        })
        .collect::<Vec<_>>();
    ensure!(
        selected.len() == 1,
        "independent oracle requires exactly one record per pinned key"
    );
    let row = selected[0];
    ensure!(
        row["revision"] == 1 && row["state"] == "value",
        "unsupported source revision or state"
    );
    let published = u64_field(row, "published_at_utc_s")?;
    let received = u64_field(row, "received_at_utc_s")?;
    ensure!(published <= received, "invalid two-clock source ordering");
    if published > cutoff || received > cutoff {
        return Ok(None);
    }
    let value = row["value"]
        .as_f64()
        .filter(|x| x.is_finite())
        .context("missing finite original observation")?;
    Ok(Some((value, published.max(received))))
}

fn correlation(xs: &[f64], ys: &[f64]) -> Result<f64> {
    ensure!(
        xs.len() == ys.len() && (2..=16).contains(&xs.len()),
        "oracle coefficient size unsupported"
    );
    let mx = xs.iter().sum::<f64>() / xs.len() as f64;
    let my = ys.iter().sum::<f64>() / ys.len() as f64;
    let (mut xx, mut yy, mut xy) = (0.0, 0.0, 0.0);
    for (x, y) in xs.iter().zip(ys) {
        let x = x - mx;
        let y = y - my;
        xx += x * x;
        yy += y * y;
        xy += x * y;
    }
    ensure!(
        xx.is_finite() && yy.is_finite() && xy.is_finite() && xx.is_normal() && yy.is_normal(),
        "oracle coefficient undefined or numerical range unsupported"
    );
    let value = (xy / xx.sqrt()) / yy.sqrt();
    ensure!(
        value.is_finite() && value.abs() <= 1.0 + TOLERANCE,
        "oracle coefficient outside range"
    );
    Ok(value.clamp(-1.0, 1.0))
}
fn ranks(values: &[f64]) -> Vec<f64> {
    values
        .iter()
        .map(|v| {
            let below = values.iter().filter(|x| *x < v).count();
            let equal = values.iter().filter(|x| *x == v).count();
            below as f64 + (equal as f64 + 1.0) / 2.0
        })
        .collect()
}

fn verify_pit(sources: &[Source], result: &Value, audit: &mut Audit) -> Result<()> {
    audit.method = "independent_pit_oracle";
    let values = sources
        .iter()
        .map(|s| serde_json::from_str::<Value>(&s.content))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let (query, roster, scores, prices) = (&values[0], &values[1], &values[2], &values[3]);
    ensure!(
        query["mode"] == "synthetic_pit_ic"
            && query["schema_version"] == 1
            && query["roster_sha256"] == policy::hash(sources[1].content.as_bytes())
            && query["score_snapshot_sha256"] == policy::hash(sources[2].content.as_bytes())
            && query["price_snapshot_sha256"] == policy::hash(sources[3].content.as_bytes())
            && roster["source_id"] == query["roster_source_id"]
            && roster["universe_id"] == query["universe_id"]
            && scores["source_id"] == query["score_source_id"]
            && prices["source_id"] == query["price_source_id"],
        "raw query pins or namespaces mismatch"
    );
    let decision = u64_field(query, "decision_utc_s")?;
    let score_period = u64_field(query, "score_period_end_utc_s")?;
    let label = u64_field(query, "label_end_utc_s")?;
    let evaluation = u64_field(query, "evaluation_utc_s")?;
    ensure!(
        score_period <= decision
            && decision < label
            && label <= evaluation
            && u64_field(roster, "published_at_utc_s")? <= decision
            && u64_field(roster, "received_at_utc_s")? <= decision
            && u64_field(roster, "effective_from_utc_s")? <= decision
            && decision < u64_field(roster, "effective_until_utc_s")?,
        "roster or decision clocks not admitted"
    );
    let members = roster["members"].as_array().context("missing raw roster")?;
    let members = members
        .iter()
        .map(|m| m.as_str().context("invalid raw member"))
        .collect::<Result<Vec<_>>>()?;
    let sorted: BTreeSet<_> = members.iter().copied().collect();
    ensure!(
        members.len() == sorted.len() && members.len() == 3,
        "fixed roster is incomplete or duplicated"
    );
    audit.check("raw_input_bindings_and_roster",json!(true),json!(true),false,"Original raw digests, source namespaces, complete historical membership and two-clock roster availability checked.");
    audit.check(
        "receipt_scope",
        json!("synthetic_pit_ic"),
        result["scope"].clone(),
        false,
        "Receipt must retain the pinned calculator scope.",
    );
    audit.check(
        "calculator_policy",
        json!("pit-ic-total-return-index-v1"),
        result["policy_version"].clone(),
        false,
        "Only the recognized v1 return policy is covered.",
    );
    audit.check(
        "query_sha256",
        json!(policy::hash(sources[0].content.as_bytes())),
        result["query_sha256"].clone(),
        false,
        "Query binding comes from original query bytes.",
    );
    audit.check(
        "query_bindings",
        query.clone(),
        result["bindings"].clone(),
        false,
        "Reported bindings must equal the complete original query.",
    );
    let mut observations = Vec::new();
    let mut xs = Vec::new();
    let mut ys = Vec::new();
    let mut late = Vec::new();
    let score_field = query["score_field"]
        .as_str()
        .context("missing score field")?;
    for member in sorted {
        let score = observation(scores, member, score_field, score_period, decision)?;
        let entry = observation(prices, member, "total_return_index", decision, decision)?;
        let exit = observation(prices, member, "total_return_index", label, evaluation)?;
        let Some((score, available)) = score else {
            late.push(member);
            continue;
        };
        let (Some((entry, _)), Some((exit, _))) = (entry, exit) else {
            anyhow::bail!("original return observations not available")
        };
        ensure!(entry > 0.0 && exit >= 0.0, "invalid original index level");
        let forward = (exit - entry) / entry;
        ensure!(
            forward.is_finite() && forward >= -1.0,
            "invalid original forward return"
        );
        xs.push(score);
        ys.push(forward);
        observations.push(
            json!({"instrument":member,"decision_utc_s":decision,"score":score,
            "score_available_utc_s":available,"label_end_utc_s":label,"forward_return":forward}),
        );
    }
    if !late.is_empty() {
        audit.check(
            "late_evidence_status",
            json!("blocked"),
            result["status"].clone(),
            false,
            "Late original score cannot produce a computed result.",
        );
        audit.check(
            "late_evidence_stage",
            json!("score"),
            result["block"]["stage"].clone(),
            false,
            "The blocked stage must identify the unavailable score panel.",
        );
        audit.check(
            "late_evidence_reason",
            json!("incomplete_panel"),
            result["block"]["reason"].clone(),
            false,
            "All roster members are required.",
        );
        audit.check(
            "late_evidence_no_calculation",
            Value::Null,
            result["calculation"].clone(),
            false,
            "No coefficient may be reported for the incomplete panel.",
        );
        audit.check(
            "late_evidence_no_worker_input",
            Value::Null,
            result["worker_input"].clone(),
            false,
            "The worker must not receive a shortened panel.",
        );
        audit.block("late_score_clock","At least one original score was received after the decision. Correctly blocked evidence remains blocked, not matched scientific evidence.");
        return Ok(());
    }
    let pearson = correlation(&xs, &ys)?;
    let spearman = correlation(&ranks(&xs), &ranks(&ys))?;
    let input = json!({"schema_version":1,"mode":"synthetic_qlib_ic","observations":observations});
    audit.check(
        "calculation_status",
        json!("computed"),
        result["status"].clone(),
        false,
        "A complete recognized panel has a defined synthetic coefficient.",
    );
    audit.check(
        "no_block",
        Value::Null,
        result["block"].clone(),
        false,
        "A computed receipt must not contain a block reason.",
    );
    audit.check(
        "independent_observation_panel",
        input.clone(),
        result["worker_input"].clone(),
        false,
        "Reconstructed independently from raw data, never taken from author output.",
    );
    audit.check(
        "worker_input_sha256",
        json!(policy::digest(&input)),
        result["calculation"]["input_sha256"].clone(),
        false,
        "Worker input digest must match the independently reconstructed panel.",
    );
    for (field, expected) in [
        ("schema_version", json!(1)),
        ("engine", json!("qlib.calc_ic")),
        ("engine_commit", json!(QLIB)),
        ("synthetic_only", json!(true)),
        ("research_validated", json!(false)),
        ("deployment_permitted", json!(false)),
    ] {
        audit.check(
            &format!("calculation_{field}"),
            expected,
            result["calculation"][field].clone(),
            false,
            "The metric receipt must preserve its recognized source version and synthetic scope.",
        );
    }
    audit.check(
        "member_count",
        json!(members.len()),
        result["member_count"].clone(),
        true,
        "Complete historical roster size.",
    );
    audit.check(
        "observation_count",
        json!(members.len()),
        result["calculation"]["observation_count"].clone(),
        true,
        "No member may disappear from the IC sample.",
    );
    let periods = result["calculation"]["periods"].as_array();
    audit.check(
        "period_count",
        json!(1),
        periods.map(|p| json!(p.len())).unwrap_or(Value::Null),
        false,
        "Only one exact decision/label pair is supported.",
    );
    let period = periods.and_then(|p| p.first()).unwrap_or(&Value::Null);
    audit.check(
        "decision_utc_s",
        json!(decision),
        period["decision_utc_s"].clone(),
        false,
        "Decision clock from original query.",
    );
    audit.check(
        "label_end_utc_s",
        json!(label),
        period["label_end_utc_s"].clone(),
        false,
        "Return horizon from original query.",
    );
    audit.check(
        "sample_size",
        json!(members.len()),
        period["sample_size"].clone(),
        true,
        "Full cross-section count.",
    );
    audit.number("pearson_ic",pearson,&period["pearson_ic"],"Centered covariance divided by the two centered Euclidean norms; independent Rust arithmetic.");
    audit.number(
        "rank_ic",
        spearman,
        &period["rank_ic"],
        "Pearson correlation of independently calculated average ranks.",
    );
    audit.check(
        "pearson_reason",
        Value::Null,
        period["pearson_reason"].clone(),
        false,
        "The recognized panel has no undefined-coefficient reason.",
    );
    audit.check(
        "rank_reason",
        Value::Null,
        period["rank_reason"].clone(),
        false,
        "The recognized rank panel is nonconstant.",
    );
    Ok(())
}

fn executable_sha() -> Result<String> {
    if let Some(sha) = EXECUTABLE_SHA.get() {
        return Ok(sha.clone());
    }
    let mut file = File::open("/proc/self/exe")?;
    let size = file.metadata()?.len();
    ensure!(
        size > 0 && size <= 512 * 1024 * 1024,
        "executable size unsupported"
    );
    let mut digest = Sha256::new();
    let mut total = 0;
    let mut buffer = [0u8; 65536];
    loop {
        let n = file.read(&mut buffer)?;
        if n == 0 {
            break;
        }
        total += n as u64;
        ensure!(total <= size, "executable read changed");
        digest.update(&buffer[..n]);
    }
    ensure!(total == size, "incomplete executable read");
    let _ = EXECUTABLE_SHA.set(format!("{:x}", digest.finalize()));
    Ok(EXECUTABLE_SHA
        .get()
        .context("executable identity unavailable")?
        .clone())
}

fn verify_portfolio(
    definition: &Value,
    sources: &[Source],
    result: &Value,
    audit: &mut Audit,
) -> Result<()> {
    audit.method = "controlled_recomputation_same_engine";
    if definition["code"]["manifest"]["executable"]["sha256"] != executable_sha()? {
        audit.block("same_engine_identity","The archived executable differs from this verifier process. Same-implementation replay cannot be established; the archived run remains readable.");
        return Ok(());
    }
    let rosters = sources[1..4]
        .iter()
        .map(|s| s.content.as_bytes().to_vec())
        .collect::<Vec<_>>();
    // Every argument originates from the digest-checked archived documents. None is
    // taken from result.result.worker_input, executions, targets or reported metrics.
    let expected = crate::asof::portfolio::evaluate(
        sources[0].content.as_bytes(),
        &rosters,
        sources[4].content.as_bytes(),
        sources[5].content.as_bytes(),
    )?;
    ensure!(
        expected["status"] == "computed",
        "controlled replay did not produce a complete result"
    );
    audit.check("same_engine_identity",json!(true),json!(true),false,"Current executable bytes equal the frozen executable identity; this is controlled reuse, not methodological independence.");
    for field in [
        "scope",
        "policy_version",
        "query_sha256",
        "bindings",
        "status",
        "block",
    ] {
        audit.check(
            field,
            expected[field].clone(),
            result[field].clone(),
            false,
            "Compared with the controlled replay of original frozen input bytes.",
        );
    }
    for field in [
        "ending_cash_minor",
        "total_fees_minor",
        "gross_pnl_minor",
        "net_pnl_minor",
        "gross_return",
        "net_return",
        "max_drawdown",
        "ledger",
        "periods",
        "executions",
    ] {
        audit.check(field,expected["result"][field].clone(),result["result"][field].clone(),true,
            "Exact same-engine replay comparison, including the original integer fees/cash ledger and specified valuation times. Not an independent implementation.");
    }
    audit.check(
        "ledger_verified",
        json!(true),
        result["result"]["ledger_verified"].clone(),
        false,
        "The original fixed Qlib/Rust ledger reconciliation must remain successful.",
    );
    Ok(())
}

/// Pure bounded inspection except the explicitly labelled portfolio controlled replay.
/// Missing/unknown original evidence blocks; no path can issue scientific validation.
pub fn verify(definition: &Value, result: &Value) -> Result<Value> {
    let mut audit = Audit::new();
    if serde_json::to_vec(definition)?.len() > 256 * 1024
        || serde_json::to_vec(result)?.len() > 512 * 1024
    {
        audit.block(
            "size_limit",
            "Frozen definition or receipt exceeds this verifier's bounded scope.",
        );
        return Ok(audit.finish(definition, result));
    }
    if !result.is_object() || !matches!(result["status"].as_str(), Some("computed" | "blocked")) {
        audit.block("no_completed_calculation","There is no completed calculator receipt to verify; failed/interrupted/missing output is not a metric match.");
        return Ok(audit.finish(definition, result));
    }
    let sources = match frozen_sources(definition) {
        Ok(v) => v,
        Err(_) => {
            audit.block("frozen_input_contract","Original bytes, recipe version, digest binding or preserved scientific preflight are missing, changed or unsupported.");
            return Ok(audit.finish(definition, result));
        }
    };
    audit.check("frozen_input_contract",json!(true),json!(true),false,"Exact recognized embedded sources and the archived manifest, question, budget and policy cross-bindings checked.");
    audit.check(
        "receipt_schema_version",
        json!(1),
        result["schema_version"].clone(),
        false,
        "Only the version 1 calculator receipt contract is supported.",
    );
    for field in [
        "synthetic_only",
        "research_validated",
        "deployment_permitted",
    ] {
        audit.check(field,json!(field=="synthetic_only"),result[field].clone(),false,"The calculator cannot promote synthetic results to research validation or deployment rights.");
    }
    let outcome = if definition["fixture"] == "portfolio_v1" {
        verify_portfolio(definition, &sources, result, &mut audit)
    } else {
        verify_pit(&sources, result, &mut audit)
    };
    if outcome.is_err() {
        audit.block("verification_unavailable","The supported verifier could not complete its raw-input or controlled-recomputation checks. No metric match is inferred from an exception.");
    }
    Ok(audit.finish(definition, result))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn example(fixture: &str) -> (Value, Value) {
        let definition =
            crate::research_fixtures::definition("Independent audit test", fixture, 2).unwrap();
        let result = crate::research_fixtures::execute(&definition).unwrap();
        (definition, result)
    }
    #[test]
    fn independent_pit_matches_real_receipt_and_rejects_forged_coefficient() {
        let (definition, mut result) = example("pit_ic_v1");
        let audit = verify(&definition, &result).unwrap();
        assert_eq!(audit["verdict"], "matched");
        assert_eq!(audit["method"], "independent_pit_oracle");
        assert!(audit["verified_metrics"]
            .as_array()
            .unwrap()
            .contains(&json!("pearson_ic")));
        result["calculation"]["periods"][0]["pearson_ic"] = json!(0.2);
        result["worker_input"]["observations"][0]["forward_return"] = json!(99);
        assert_eq!(verify(&definition, &result).unwrap()["verdict"], "mismatch");
    }
    #[test]
    fn late_original_evidence_stays_blocked_and_forged_computed_is_mismatch() {
        let (definition, mut result) = example("pit_ic_late_v1");
        assert_eq!(verify(&definition, &result).unwrap()["verdict"], "blocked");
        result["status"] = json!("computed");
        assert_eq!(verify(&definition, &result).unwrap()["verdict"], "mismatch");
    }
    #[test]
    fn missing_changed_or_unknown_originals_never_match() {
        let (definition, result) = example("pit_ic_v1");
        for pointer in [
            "/inputs/documents/0/content",
            "/inputs/documents/2/sha256",
            "/recipe/manifest/version",
            "/policy/sha256",
            "/preflight/receipt/contract_status",
        ] {
            let mut changed = definition.clone();
            *changed.pointer_mut(pointer).unwrap() = json!("changed");
            assert_eq!(
                verify(&changed, &result).unwrap()["verdict"],
                "blocked",
                "{pointer}"
            );
        }
        assert_eq!(
            verify(&definition, &Value::Null).unwrap()["verdict"],
            "blocked"
        );
    }
    #[test]
    fn portfolio_replay_is_explicitly_same_engine_and_detects_false_cash() {
        let (definition, mut result) = example("portfolio_v1");
        let audit = verify(&definition, &result).unwrap();
        assert_eq!(audit["method"], "controlled_recomputation_same_engine");
        assert_eq!(audit["verdict"], "matched");
        assert_eq!(audit["research_validated"], false);
        assert_eq!(audit["deployment_permitted"], false);
        result["result"]["ending_cash_minor"] = json!(999999);
        assert_eq!(verify(&definition, &result).unwrap()["verdict"], "mismatch");
    }
    #[test]
    fn separate_average_rank_oracle_handles_ties_and_constant_vectors() {
        assert_eq!(ranks(&[3., 1., 1., 2.]), vec![4., 1.5, 1.5, 3.]);
        assert!(
            (correlation(&[1., 2., 3.], &[0., 0.01, 0.04]).unwrap() - 0.9607689228305228).abs()
                < 1e-12
        );
        assert!(correlation(&[1., 1.], &[2., 3.]).is_err());
    }

    #[test]
    fn validly_rebound_archived_portfolio_binary_stays_blocked() {
        let (mut definition, result) = example("portfolio_v1");
        definition["code"]["manifest"]["executable"]["sha256"] = json!("0".repeat(64));
        definition["code"]["sha256"] = json!(policy::digest(&definition["code"]["manifest"]));
        definition["policy"]["manifest"]["code_sha256"] = definition["code"]["sha256"].clone();
        definition["policy"]["sha256"] = json!(policy::digest(&definition["policy"]["manifest"]));
        definition["preflight"]["request"]["bindings"]["code_sha256"] =
            definition["code"]["sha256"].clone();
        definition["preflight"]["request"]["bindings"]["protocol_sha256"] =
            definition["policy"]["sha256"].clone();
        definition["preflight"]["receipt"]["request_sha256"] =
            json!(policy::digest(&definition["preflight"]["request"]));
        let audit = verify(&definition, &result).unwrap();
        assert_eq!(audit["verdict"], "blocked");
        assert!(audit["checks"]
            .as_array()
            .unwrap()
            .iter()
            .any(|check| check["id"] == "same_engine_identity" && check["status"] == "blocked"));
        assert!(audit["verified_metrics"].as_array().unwrap().is_empty());
    }
}
