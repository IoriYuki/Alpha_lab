//! Fixed, independently metered numerical arms for the preregistered controls.
//! The input does not select code, files, dependencies or a rejection category.
use crate::{fixed_python, policy, qlib_ic, research_component};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{collections::BTreeSet, sync::OnceLock};

const COMPARISON: &str = include_str!("../integrations/rdagent_baseline/compare.py");
const COMPARISON_SHA: &str = "e328b8d221fc0e98a22dd14acdae4e3facd3354ddeca728aa71fd44d8ed3d663";
const ADAPTER_SHA: &str = "05d6dbaf3c6cf984b3c098c347c6ebd7dbac01388bad8532431d4bfaca53f177";
const SCOPE: &str = "synthetic_signal_control_arm";
const COVERAGE: &str = "rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator";
const SOURCES: [(&str, &str); 6] = [
    (
        "third_party/rdagent/qlib.Dockerfile",
        include_str!("../third_party/rdagent/qlib.Dockerfile"),
    ),
    (
        "third_party/rdagent/eva_utils.py",
        include_str!("../third_party/rdagent/eva_utils.py"),
    ),
    (
        "third_party/qlib/qlib/contrib/eva/alpha.py",
        include_str!("../third_party/qlib/qlib/contrib/eva/alpha.py"),
    ),
    (
        "third_party/qlib/LICENSE",
        include_str!("../third_party/qlib/LICENSE"),
    ),
    (
        "workers/qlib_ic/calc_ic.py",
        include_str!("../workers/qlib_ic/calc_ic.py"),
    ),
    (
        "workers/qlib_ic/adapter.py",
        include_str!("../workers/qlib_ic/adapter.py"),
    ),
];
static WORKERS: [OnceLock<String>; 2] = [OnceLock::new(), OnceLock::new()];

// Definitions are executed only from compiled literals, under non-main names.
// Baseline's wrapper preserves the original AdapterError as __context__ even
// though it suppresses its display with `raise ... from None`.
const HARNESS: &str = r#"
import hashlib, json, sys, types
module = types.ModuleType('alphalab_signal_comparison')
module.__file__ = '/embedded/alphalab/integrations/rdagent_baseline/compare.py'
sys.modules[module.__name__] = module
exec(compile(COMPARISON_SOURCE, '<compiled-comparison>', 'exec'), module.__dict__)
sources = {path: source.encode('utf-8') for path, source in json.loads(SOURCES_JSON).items()}
source = module.verify_source(embedded=sources)
current_source = CURRENT_SOURCE.encode('utf-8')
if module.digest(current_source) != source.current_worker_sha256:
    raise module.ComparisonError('current_worker_source_mismatch')
raw = sys.stdin.buffer.read(module.MAX_INPUT + 1)

def asof_namespace(error, expected_name):
    if error is None or error.args != ('invalid_asof_order',):
        return None
    trace = error.__traceback__
    if trace is None:
        return None
    while trace.tb_next is not None:
        trace = trace.tb_next
    namespace = trace.tb_frame.f_globals
    parser = namespace.get('parse_request')
    if (namespace.get('__name__') != expected_name
            or type(error) is not namespace.get('AdapterError')
            or parser is None or trace.tb_frame.f_code is not parser.__code__):
        return None
    return namespace

def runtime(namespace):
    actual = {'python': sys.version.split()[0], 'numpy': namespace['np'].__version__,
              'pandas': namespace['pd'].__version__, 'scipy': namespace['scipy'].__version__}
    module.check_runtime(actual)
    return actual

rejected_namespace = None
if ARM == 'baseline':
    try:
        calculated = module.fixed_worker(raw, embedded=sources)
    except module.ComparisonError as error:
        if type(error) is not module.ComparisonError or error.args != ('invalid_panel: invalid_asof_order',):
            raise
        rejected_namespace = asof_namespace(error.__context__, 'rdagent_pinned_qlib_ic')
        if rejected_namespace is None:
            raise
else:
    namespace = {'__name__': 'alphalab_signal_current'}
    exec(compile(current_source, '<compiled-current-worker>', 'exec'), namespace)
    runtime(namespace)
    try:
        calculated = namespace['evaluate'](raw)
    except namespace['AdapterError'] as error:
        rejected_namespace = asof_namespace(error, 'alphalab_signal_current')
        if rejected_namespace is None:
            raise

receipt = {
    'schema_version': 1, 'scope': 'synthetic_signal_control_arm', 'arm': ARM,
    'input_sha256': module.digest(raw), 'engine': module.ENGINE,
    'engine_commit': module.BASELINE_QLIB_COMMIT if ARM == 'baseline' else module.CURRENT_QLIB_COMMIT,
    'adapter_sha256': module.digest(source.adapter),
    'current_worker_sha256': source.current_worker_sha256,
    'synthetic_only': True, 'research_validated': False, 'deployment_permitted': False,
    'full_rdagent_workflow_executed': False,
}
if rejected_namespace is not None:
    receipt.update(status='rejected', reason='invalid_asof_order', periods=[], coverage=None,
                   runtime=runtime(rejected_namespace), calculator_invoked=False,
                   rejection={'stage': 'shared_parse_request', 'exception': 'AdapterError',
                              'reason': 'invalid_asof_order', 'adapter_sha256': module.digest(source.adapter)})
else:
    if calculated.get('engine') != receipt['engine'] or calculated.get('engine_commit') != receipt['engine_commit']:
        raise module.ComparisonError('calculation_engine_mismatch')
    module.check_runtime(calculated['runtime'])
    if ARM == 'baseline':
        if calculated.get('input_sha256') != receipt['input_sha256']:
            raise module.ComparisonError('calculation_input_mismatch')
    elif (calculated.get('observation_count') != 6 or calculated.get('synthetic_only') is not True
          or calculated.get('research_validated') is not False or calculated.get('deployment_permitted') is not False):
        raise module.ComparisonError('current_receipt_scope_mismatch')
    receipt.update(status='computed', reason=None, periods=calculated['periods'],
                   coverage=calculated.get('coverage'), runtime=calculated['runtime'],
                   calculator_invoked=True, rejection=None)
print(json.dumps(receipt, allow_nan=False))
"#;

fn arm_index(arm: &str) -> Result<usize> {
    match arm {
        "baseline" => Ok(0),
        "current" => Ok(1),
        _ => anyhow::bail!("unknown signal-control arm"),
    }
}

fn worker(arm: &str) -> Result<&'static str> {
    let index = arm_index(arm)?;
    ensure!(
        policy::hash(COMPARISON.as_bytes()) == COMPARISON_SHA,
        "frozen comparison source drift"
    );
    Ok(WORKERS[index].get_or_init(|| {
        let sources: serde_json::Map<String, Value> = SOURCES
            .into_iter()
            .map(|(path, source)| (path.into(), json!(source)))
            .collect();
        let quoted = |text: &str| serde_json::to_string(text).expect("compiled literal JSON");
        let bundle = policy::canonical(&Value::Object(sources));
        format!(
            "ARM = {}\nCOMPARISON_SOURCE = {}\nSOURCES_JSON = {}\nCURRENT_SOURCE = {}\n{}",
            quoted(arm),
            quoted(COMPARISON),
            quoted(&bundle),
            quoted(qlib_ic::WORKER),
            HARNESS
        )
    }))
}

/// Actual executed wrapper identity, available without starting Python.
pub(crate) fn worker_sha256(arm: &str) -> Result<String> {
    Ok(policy::hash(worker(arm)?.as_bytes()))
}

fn fields(value: &Value, names: &[&str]) -> bool {
    value.as_object().is_some_and(|object| {
        object.len() == names.len() && names.iter().all(|name| object.contains_key(*name))
    })
}

/// Only the protocol's fixed geometry is supported, including for rejection
/// receipts. This independent check does not transform or re-encode the input.
fn check_panel_geometry(panel: &[u8]) -> Result<()> {
    let value: Value = serde_json::from_slice(panel)?;
    ensure!(
        fields(&value, &["schema_version", "mode", "observations"])
            && value["schema_version"] == 1
            && value["mode"] == "synthetic_qlib_ic",
        "unexpected control panel"
    );
    let rows = value["observations"]
        .as_array()
        .context("missing control observations")?;
    ensure!(rows.len() == 6, "unexpected control geometry");
    let mut keys = BTreeSet::new();
    for row in rows {
        ensure!(
            fields(
                row,
                &[
                    "decision_utc_s",
                    "instrument",
                    "score",
                    "score_available_utc_s",
                    "forward_return",
                    "label_end_utc_s"
                ]
            ),
            "unexpected control row"
        );
        let decision = row["decision_utc_s"]
            .as_u64()
            .context("invalid control clock")?;
        let end = row["label_end_utc_s"]
            .as_u64()
            .context("invalid control clock")?;
        row["score_available_utc_s"]
            .as_u64()
            .context("invalid control clock")?;
        let member = row["instrument"]
            .as_str()
            .context("invalid control member")?;
        ensure!(
            matches!(
                (decision, end),
                (1704153600, 1704157200) | (1704240000, 1704243600)
            ) && matches!(member, "SYN_A" | "SYN_B" | "SYN_C")
                && keys.insert((decision, member)),
            "unexpected control geometry"
        );
        for field in ["score", "forward_return"] {
            ensure!(
                row[field].as_f64().is_some_and(f64::is_finite),
                "invalid control value"
            );
        }
    }
    Ok(())
}

fn finish(arm: &str, panel: &[u8], mut receipt: Value) -> Result<Value> {
    let index = arm_index(arm)?;
    ensure!(
        fields(
            &receipt,
            &[
                "schema_version",
                "scope",
                "arm",
                "status",
                "reason",
                "input_sha256",
                "engine",
                "engine_commit",
                "adapter_sha256",
                "current_worker_sha256",
                "runtime",
                "periods",
                "coverage",
                "rejection",
                "calculator_invoked",
                "synthetic_only",
                "research_validated",
                "deployment_permitted",
                "full_rdagent_workflow_executed"
            ]
        ),
        "unexpected control receipt fields"
    );
    let expected_commit = [
        research_component::BASELINE_COMMIT,
        research_component::CURRENT_COMMIT,
    ][index];
    ensure!(
        receipt["schema_version"] == 1
            && receipt["scope"] == SCOPE
            && receipt["arm"] == arm
            && receipt["input_sha256"] == policy::hash(panel)
            && receipt["engine"] == research_component::ENGINE
            && receipt["engine_commit"] == expected_commit
            && receipt["runtime"] == research_component::runtime()
            && receipt["adapter_sha256"] == ADAPTER_SHA
            && receipt["current_worker_sha256"] == policy::hash(qlib_ic::WORKER.as_bytes())
            && receipt["synthetic_only"] == true
            && receipt["research_validated"] == false
            && receipt["deployment_permitted"] == false
            && receipt["full_rdagent_workflow_executed"] == false,
        "control receipt provenance mismatch"
    );
    // Geometry is shared protocol context. Do not use the input's as-of truth
    // to censor a genuine parser or numerical outcome before independent scoring.
    check_panel_geometry(panel)?;
    if receipt["status"] == "rejected" {
        ensure!(
            receipt["reason"] == "invalid_asof_order"
                && receipt["periods"] == json!([])
                && receipt["coverage"].is_null()
                && receipt["calculator_invoked"] == false
                && receipt["rejection"]
                    == json!({"stage":"shared_parse_request","exception":"AdapterError",
                "reason":"invalid_asof_order","adapter_sha256":ADAPTER_SHA}),
            "invalid control rejection evidence"
        );
    } else {
        ensure!(
            receipt["status"] == "computed"
                && receipt["reason"].is_null()
                && receipt["rejection"].is_null()
                && receipt["calculator_invoked"] == true,
            "invalid control computation status"
        );
        let periods = receipt["periods"]
            .as_array()
            .context("missing control periods")?;
        ensure!(periods.len() == 2, "unexpected control period count");
        let mut projected = Vec::with_capacity(2);
        let expected = research_component::periods();
        for (index, period) in periods.iter().enumerate() {
            let mut names = vec![
                "decision_utc_s",
                "label_end_utc_s",
                "sample_size",
                "pearson_ic",
                "rank_ic",
            ];
            if arm == "current" {
                names.extend(["pearson_reason", "rank_reason"]);
                ensure!(
                    period["pearson_reason"].is_null() && period["rank_reason"].is_null(),
                    "undefined control metric"
                );
            }
            ensure!(fields(period, &names), "unexpected control metric fields");
            let mut row = expected[index].clone();
            for key in ["decision_utc_s", "label_end_utc_s", "sample_size"] {
                ensure!(
                    period[key] == row[key],
                    "unexpected control period geometry"
                );
            }
            for key in ["pearson_ic", "rank_ic"] {
                let number = period[key].as_f64().context("missing control metric")?;
                ensure!(
                    number.is_finite() && (-1.0..=1.0).contains(&number),
                    "invalid control metric"
                );
                row[key] = period[key].clone();
            }
            projected.push(row);
        }
        receipt["periods"] = json!(projected);
        let coverage = if arm == "baseline" {
            json!({"component":COVERAGE,"rdagent_index_jaccard":1.0,"expected_rows":6,"candidate_rows":6,
                "expected_duplicate_rows":0,"candidate_duplicate_rows":0,"missing_keys":0,"extra_keys":0,"exact_unique_roster_match":true})
        } else {
            Value::Null
        };
        ensure!(receipt["coverage"] == coverage, "control coverage mismatch");
    }
    receipt["worker_sha256"] = json!(worker_sha256(arm)?);
    Ok(receipt)
}

/// The parent wraps this call in attempt_usage::measure. Rejections and errors
/// therefore retain the same real one-process accounting as computations.
pub(crate) fn evaluate(arm: &str, panel: &[u8]) -> Result<Value> {
    let receipt = fixed_python::run_component(worker(arm)?, panel)?;
    finish(arm, panel, receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Deliberate wrong outcomes at the boundary, not executions of the frozen
    // experiment. The scorer must be allowed to count false positives/negatives.
    fn raw_outcome(panel: &[u8], rejected: bool) -> Value {
        let mut periods = research_component::periods();
        for row in periods.as_array_mut().unwrap() {
            row["pearson_ic"] = json!(1.0);
            row["rank_ic"] = json!(1.0);
            row["pearson_reason"] = Value::Null;
            row["rank_reason"] = Value::Null;
        }
        json!({"schema_version":1,"scope":SCOPE,"arm":"current",
            "status":if rejected {"rejected"} else {"computed"},
            "reason":if rejected {json!("invalid_asof_order")} else {Value::Null},
            "input_sha256":policy::hash(panel),"engine":research_component::ENGINE,
            "engine_commit":research_component::CURRENT_COMMIT,"runtime":research_component::runtime(),
            "adapter_sha256":ADAPTER_SHA,"current_worker_sha256":policy::hash(qlib_ic::WORKER.as_bytes()),
            "periods":if rejected {json!([])} else {periods},"coverage":null,
            "rejection":if rejected {json!({"stage":"shared_parse_request","exception":"AdapterError",
                "reason":"invalid_asof_order","adapter_sha256":ADAPTER_SHA})} else {Value::Null},
            "calculator_invoked":!rejected,"synthetic_only":true,"research_validated":false,
            "deployment_permitted":false,"full_rdagent_workflow_executed":false})
    }

    #[test]
    fn a_bound_false_rejection_remains_available_to_independent_scoring() {
        let panel = include_bytes!("../examples/research/signal-controls/panel-1.synthetic.json");
        let result = finish("current", panel, raw_outcome(panel, true)).unwrap();
        assert_eq!(result["status"], "rejected");
        assert_eq!(result["input_sha256"], policy::hash(panel));
    }

    #[test]
    fn a_bound_missed_clock_violation_remains_available_to_independent_scoring() {
        let panel = include_bytes!("../examples/research/signal-controls/panel-3.synthetic.json");
        let result = finish("current", panel, raw_outcome(panel, false)).unwrap();
        assert_eq!(result["status"], "computed");
        assert_eq!(result["periods"].as_array().unwrap().len(), 2);
        assert_eq!(result["input_sha256"], policy::hash(panel));
    }

    #[test]
    fn fixed_wrappers_are_distinct_bounded_and_do_not_load_checkout_sources() {
        let baseline = worker("baseline").unwrap();
        let current = worker("current").unwrap();
        assert!(baseline.len() < 128 * 1024 && current.len() < 128 * 1024);
        assert_ne!(
            worker_sha256("baseline").unwrap(),
            worker_sha256("current").unwrap()
        );
        assert_ne!(
            worker_sha256("current").unwrap(),
            policy::hash(qlib_ic::WORKER.as_bytes())
        );
        assert!(baseline.contains("module.fixed_worker(raw, embedded=sources)"));
        assert!(current.contains("namespace['evaluate'](raw)"));
        assert!(current.contains("trace.tb_frame.f_code is not parser.__code__"));
        assert!(worker_sha256("other").is_err());
    }

    #[test]
    fn malformed_json_is_an_execution_error_with_real_usage_not_a_rejection() {
        for arm in ["baseline", "current"] {
            let (result, usage) = crate::attempt_usage::measure(|| evaluate(arm, b"not JSON"));
            assert!(result.is_err());
            let processes = usage["subprocesses"].as_array().unwrap();
            assert_eq!(processes.len(), 1);
            assert_eq!(processes[0]["worker_sha256"], worker_sha256(arm).unwrap());
            assert_eq!(processes[0]["state"], "exited");
            assert_ne!(processes[0]["exit_code"], 0);
            assert!(usage["total_cpu_us"].as_u64().is_some());
        }
    }
}
