//! Two separately approved, fixed IC component arms. No full discovery workflow.
use crate::{fixed_python, policy, qlib_ic};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::sync::OnceLock;

pub(crate) const PANEL: &str = include_str!("../examples/research/qlib/ic.synthetic.json");
const COMPARISON: &str = include_str!("../integrations/rdagent_baseline/compare.py");
pub(crate) const BASELINE_COMMIT: &str = "2fb9380b342556ddb50a4b24e4fe8655d548b2b8";
pub(crate) const CURRENT_COMMIT: &str = "8a165037314818e6d6b93dc165841e5582063a74";
pub(crate) const RDAGENT_COMMIT: &str = "484776c211e4fbbeef03e0ec00d6bbee7362a4f4";
const COVERAGE: &str = "rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator";
pub(crate) const PLAN_VERSION: &str = "fixed-ic-component-v2";
pub(crate) const SCOPE: &str = "synthetic_ic_component_arm";
pub(crate) const PLAN_SCOPE: &str = "synthetic_ic_component_plan";
pub(crate) const ENGINE: &str = "qlib.calc_ic";
pub(crate) const TOLERANCE: f64 = 1e-12;
pub(crate) const PANEL_SOURCE: &str = "examples/research/qlib/ic.synthetic.json";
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
static BASELINE_WORKER: OnceLock<String> = OnceLock::new();

pub(crate) fn arm(fixture: &str) -> Option<&'static str> {
    match fixture {
        "component_baseline_v1" => Some("baseline"),
        "component_current_v1" => Some("current"),
        _ => None,
    }
}
fn baseline_worker() -> &'static str {
    BASELINE_WORKER.get_or_init(|| {
        let sources: serde_json::Map<String, Value> = SOURCES
            .into_iter()
            .map(|(path, source)| (path.into(), json!(source)))
            .collect();
        let source_literal = serde_json::to_string(COMPARISON).expect("literal source JSON");
        let bundle_literal = serde_json::to_string(&policy::canonical(&Value::Object(sources)))
            .expect("literal bundle JSON");
        format!(
            r#"import json, sys, types
module = types.ModuleType('alphalab_fixed_ic_component')
module.__file__ = '/embedded/alphalab/integrations/rdagent_baseline/compare.py'
sys.modules[module.__name__] = module
exec(compile({source_literal}, '<compiled-component-adapter>', 'exec'), module.__dict__)
sources = {{path: source.encode('utf-8') for path, source in json.loads({bundle_literal}).items()}}
raw = sys.stdin.buffer.read(65537)
if len(raw) > 65536:
    raise module.ComparisonError('invalid_panel_size')
print(json.dumps(module.fixed_worker(raw, embedded=sources), allow_nan=False))
"#
        )
    })
}
fn identity(which: &str) -> Result<(&'static str, String)> {
    match which {
        "baseline" => Ok((BASELINE_COMMIT, policy::hash(baseline_worker().as_bytes()))),
        "current" => Ok((CURRENT_COMMIT, policy::hash(qlib_ic::WORKER.as_bytes()))),
        _ => anyhow::bail!("unsupported component arm"),
    }
}
pub(crate) fn runtime() -> Value {
    json!({"python":"3.12.14","numpy":"2.3.5","pandas":"2.2.3","scipy":"1.17.0"})
}
pub(crate) fn periods() -> Value {
    json!([{"decision_utc_s":1704153600_u64,"label_end_utc_s":1704157200_u64,"sample_size":3},
        {"decision_utc_s":1704240000_u64,"label_end_utc_s":1704243600_u64,"sample_size":3}])
}
pub(crate) fn source_pins() -> Value {
    let mut sources=SOURCES.into_iter().map(|(path,source)|json!({"path":path,"sha256":policy::hash(source.as_bytes()),"bytes":source.len()})).collect::<Vec<_>>();
    sources.push(json!({"path":"integrations/rdagent_baseline/compare.py","sha256":policy::hash(COMPARISON.as_bytes()),"bytes":COMPARISON.len()}));
    let core = include_bytes!("research_component.rs");
    sources.push(
        json!({"path":"src/research_component.rs","sha256":policy::hash(core),"bytes":core.len()}),
    );
    json!(sources)
}

pub(crate) fn plan(binary_sha256: &str) -> Result<Value> {
    ensure!(
        binary_sha256.len() == 64
            && binary_sha256
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid executable identity"
    );
    let (baseline_commit, baseline_worker) = identity("baseline")?;
    let (current_commit, current_worker) = identity("current")?;
    Ok(
        json!({"schema_version":1,"scope":PLAN_SCOPE,"policy_version":PLAN_VERSION,
        "input":{"slot":"panel","source":PANEL_SOURCE,"sha256":policy::hash(PANEL.as_bytes()),"bytes":PANEL.len()},
        "engine":ENGINE,"runtime":runtime(),"absolute_tolerance":TOLERANCE,
        "comparison_fields":["pearson_ic","rank_ic"],"periods":periods(),
        "arms":{"baseline":{"fixture":"component_baseline_v1","engine_commit":baseline_commit,"worker_sha256":baseline_worker,"coverage_component":COVERAGE},
            "current":{"fixture":"component_current_v1","engine_commit":current_commit,"worker_sha256":current_worker,"coverage_component":null}},
        "rdagent_commit":RDAGENT_COMMIT,"executor":{"binary_sha256":binary_sha256,"method":"fixed_python.run_component"},
        "worker_limits":{"scope":"per_arm_numeric_worker","cpu_seconds":fixed_python::COMPONENT_CPU_SECONDS,
            "wall_seconds":fixed_python::COMPONENT_WALL_SECONDS,"max_workers":1},
        "sources":source_pins(),"max_recipe_attempts":2,"max_retries":0,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,"full_rdagent_workflow_executed":false}),
    )
}
pub(crate) fn transformation(which: &str) -> Result<Value> {
    let (commit, worker) = identity(which)?;
    Ok(
        json!({"version":1,"kind":"pinned_ic_component","arm":which,"input_slot":"panel",
        "component_plan_version":PLAN_VERSION,"engine":ENGINE,"engine_commit":commit,
        "worker_sha256":worker,"absolute_tolerance":TOLERANCE,"full_rdagent_workflow_executed":false}),
    )
}

pub(crate) fn evaluate(which: &str) -> Result<Value> {
    evaluate_with_grant(which, None)
}

pub(crate) fn evaluate_campaign(which: &str, cpu_us: u64, wall_ns: u64) -> Result<Value> {
    evaluate_with_grant(which, Some((cpu_us, wall_ns)))
}

fn evaluate_with_grant(which: &str, grant: Option<(u64, u64)>) -> Result<Value> {
    let (commit, worker) = identity(which)?;
    let raw = match (which, grant) {
        ("baseline", Some((cpu, wall))) => {
            fixed_python::run_component_with_grant(baseline_worker(), PANEL.as_bytes(), cpu, wall)?
        }
        (_, Some((cpu, wall))) => {
            qlib_ic::evaluate_component_with_grant(PANEL.as_bytes(), cpu, wall)?
        }
        ("baseline", None) => fixed_python::run_component(baseline_worker(), PANEL.as_bytes())?,
        (_, None) => qlib_ic::evaluate_component(PANEL.as_bytes())?,
    };
    ensure!(
        raw["input_sha256"] == policy::hash(PANEL.as_bytes())
            && raw["engine"] == ENGINE
            && raw["engine_commit"] == commit
            && raw["runtime"] == runtime(),
        "component worker provenance mismatch"
    );
    let coverage = if which == "baseline" {
        let expected = json!({"component":COVERAGE,"rdagent_index_jaccard":1.0,"expected_rows":6,"candidate_rows":6,
            "expected_duplicate_rows":0,"candidate_duplicate_rows":0,"missing_keys":0,"extra_keys":0,"exact_unique_roster_match":true});
        ensure!(raw["coverage"] == expected, "component roster mismatch");
        raw["coverage"].clone()
    } else {
        ensure!(
            raw["worker_sha256"] == worker && raw["observation_count"] == 6,
            "current worker identity mismatch"
        );
        Value::Null
    };
    let actual = raw["periods"]
        .as_array()
        .context("missing component periods")?;
    ensure!(actual.len() == 2, "component period count mismatch");
    let expected = periods();
    let mut projected = Vec::new();
    for (index, period) in actual.iter().enumerate() {
        let mut row = expected[index].clone();
        for key in ["decision_utc_s", "label_end_utc_s", "sample_size"] {
            ensure!(period[key] == row[key], "component period binding mismatch");
        }
        for key in ["pearson_ic", "rank_ic"] {
            let value = period[key].as_f64().context("undefined component metric")?;
            ensure!(
                value.is_finite() && (-1.0..=1.0).contains(&value),
                "invalid component metric"
            );
            row[key] = period[key].clone();
        }
        if which == "current" {
            ensure!(
                period["pearson_reason"].is_null() && period["rank_reason"].is_null(),
                "undefined current metric"
            );
        }
        projected.push(row);
    }
    Ok(
        json!({"schema_version":1,"scope":SCOPE,"status":"computed","arm":which,
        "input_sha256":policy::hash(PANEL.as_bytes()),"engine":ENGINE,"engine_commit":commit,
        "worker_sha256":worker,"runtime":raw["runtime"],"periods":projected,"coverage":coverage,
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false,"full_rdagent_workflow_executed":false}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn campaign_definition_revalidates_real_slot_bindings_before_execution() {
        let mut db = rusqlite::Connection::open_in_memory().unwrap();
        db.execute_batch(crate::research_runs::SCHEMA).unwrap();
        for which in ["baseline", "current"] {
            let fixture = format!("component_{which}_v1");
            let body = json!({
                "idempotency_key":format!("component-core.r1.ic_{which}"),
                "question":"Check one frozen campaign slot",
                "fixture":fixture,"budget_units":1,"component_campaign":"component-core",
            });
            let draft =
                crate::research_runs::submit(&mut db, "component-core-owner", &body).unwrap();
            let mut definition = draft["definition"].clone();
            let original = definition.clone();
            let binding = definition["execution_admission"]["component_campaign"].clone();
            assert_eq!(binding["allocated_cpu_us"], 5_000_000);
            assert_eq!(binding["allocated_wall_ns"], 15_000_000_000_u64);
            crate::research_fixtures::bind_component_campaign(&mut definition, &binding).unwrap();
            assert_eq!(definition, original);

            for field in ["allocated_cpu_us", "study_instance_sha256", "unexpected"] {
                let mut changed = definition.clone();
                changed["execution_admission"]["component_campaign"][field] = json!(0);
                let (result, usage) =
                    crate::attempt_usage::measure(|| crate::research_fixtures::execute(&changed));
                assert!(result.is_err());
                assert!(usage["subprocesses"].as_array().unwrap().is_empty());
            }
            let mut replaced = binding.clone();
            replaced["campaign_sha256"] = json!("e".repeat(64));
            assert!(
                crate::research_fixtures::bind_component_campaign(&mut definition, &replaced)
                    .is_err()
            );
            let mut other =
                crate::research_fixtures::definition("Unrelated fixture", "pit_ic_v1", 1).unwrap();
            assert!(
                crate::research_fixtures::bind_component_campaign(&mut other, &binding).is_err()
            );

            // This core test starts only the fixed calculation; durable approval
            // and campaign debit behavior are exercised by the service tests.
            let (result, usage) =
                crate::attempt_usage::measure(|| crate::research_fixtures::execute(&definition));
            let result = result.unwrap();
            assert_eq!(result["status"], "computed");
            assert_eq!(result["scope"], SCOPE);
            assert_eq!(result["arm"], which);
            assert_eq!(result["input_sha256"], policy::hash(PANEL.as_bytes()));
            assert_eq!(usage["subprocesses"].as_array().unwrap().len(), 1);
            assert_eq!(
                usage["subprocesses"][0]["worker_sha256"],
                result["worker_sha256"]
            );
        }
    }

    #[test]
    fn fixed_arms_compute_once_and_bind_real_process_identity() {
        let mut results = Vec::new();
        for which in ["baseline", "current"] {
            let fixture = format!("component_{which}_v1");
            let mut definition =
                crate::research_fixtures::definition("Fixed component execution", &fixture, 1)
                    .unwrap();
            crate::research_fixtures::bind_study_instance(&mut definition, &"b".repeat(64))
                .unwrap();
            let (result, usage) =
                crate::attempt_usage::measure(|| crate::research_fixtures::execute(&definition));
            let result = result.unwrap();
            assert_eq!(
                serde_json::from_slice::<Value>(&serde_json::to_vec(&result).unwrap()).unwrap(),
                result
            );
            assert_eq!(usage["subprocesses"].as_array().unwrap().len(), 1);
            assert_eq!(
                usage["subprocesses"][0]["worker_sha256"],
                result["worker_sha256"]
            );
            assert_eq!(usage["subprocesses"][0]["exit_code"], 0);
            assert_eq!(result["input_sha256"], policy::hash(PANEL.as_bytes()));
            assert_eq!(result["periods"][0]["pearson_ic"], 0.9607689228305228);
            assert_eq!(result["periods"][1]["pearson_ic"], -1.0);
            results.push(result);
        }
        assert_eq!(results[0]["periods"], results[1]["periods"]);
        assert!(results[1]["coverage"].is_null());
    }
    #[test]
    fn definition_is_python_free_and_requires_exact_instance_and_plan() {
        if std::env::var_os("ALPHA_COMPONENT_DRAFT_CHILD").is_some() {
            let mut plans = Vec::new();
            for fixture in ["component_baseline_v1", "component_current_v1"] {
                assert!(crate::research_fixtures::is_registered(fixture));
                assert!(
                    crate::research_fixtures::definition("Fixed component", fixture, 2).is_err()
                );
                let mut definition =
                    crate::research_fixtures::definition("Fixed component", fixture, 1).unwrap();
                assert_eq!(
                    serde_json::from_slice::<Value>(&serde_json::to_vec(&definition).unwrap())
                        .unwrap(),
                    definition
                );
                assert_eq!(
                    definition["inputs"]["documents"].as_array().unwrap().len(),
                    1
                );
                assert!(crate::research_fixtures::execute(&definition).is_err());
                crate::research_fixtures::bind_study_instance(&mut definition, &"a".repeat(64))
                    .unwrap();
                crate::research_fixtures::check_audit_inputs(&definition).unwrap();
                plans.push(definition["execution_admission"]["component_plan"].clone());
                let mut raised_limit = definition.clone();
                let admission = &mut raised_limit["execution_admission"];
                admission["component_plan"]["worker_limits"]["cpu_seconds"] = json!(6);
                admission["component_plan_sha256"] =
                    json!(policy::digest(&admission["component_plan"]));
                assert!(crate::research_fixtures::execute(&raised_limit).is_err());
                definition["execution_admission"]["component_plan"]["absolute_tolerance"] =
                    json!(0.1);
                assert!(crate::research_fixtures::execute(&definition).is_err());
            }
            assert_eq!(plans[0], plans[1]);
            return;
        }
        let temp = tempfile::tempdir().unwrap();
        // The running Linux image stays executable when a parallel Cargo build replaces its path.
        let output=std::process::Command::new("/proc/self/exe")
            .args(["--exact","research_component::tests::definition_is_python_free_and_requires_exact_instance_and_plan"])
            .env("ALPHA_COMPONENT_DRAFT_CHILD","1").env("PATH","/no-python-for-component-draft")
            .current_dir(temp.path()).output().unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}
