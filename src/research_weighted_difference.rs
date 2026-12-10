//! Fixed generated factor: freeze references without Python, recompute after approval.
use crate::{asof, fixed_python, policy};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::sync::OnceLock;

const CREATOR: &str = include_str!("../integrations/factor_recipe/cli.py");
const PREFIX: &str = "__name__ = 'alpha_lab_fixed_weighted_difference'\n__file__ = '/embedded/alpha_lab/integrations/factor_recipe/cli.py'\n";
const ADAPTER: &str = r#"
_request_bytes = sys.stdin.buffer.read(65537)
require(len(_request_bytes) <= 65536, 'input_size_limit')
_request = decode(_request_bytes)
require(
    type(_request) is dict and set(_request) == {
        'raw_json', 'roster_json', 'prices_json', 'base_query_json', 'parameters'
    },
    'invalid_fixed_generation_request',
)
require(
    _request['parameters'] == {'left_weight': 1, 'right_weight': 1},
    'unsupported_fixed_parameters',
)
_prepared = prepare(
    _request['raw_json'].encode(), _request['roster_json'].encode(),
    _request['prices_json'].encode(), _request['base_query_json'].encode(),
    _request['parameters'],
)
print(canonical({'schema_version': 1, 'scope': 'fixed_weighted_difference_generation',
    'input_sha256': sha(_request_bytes),
    'formula_json': canonical(_prepared['recipe']).decode(),
    'scores_json': _prepared['scores_bytes'].decode(),
    'query_json': _prepared['query_bytes'].decode(),
    'lineage_json': canonical(_prepared['lineage']).decode()}).decode())
"#;
static WORKER: OnceLock<String> = OnceLock::new();

pub(crate) const QUERY: &str =
    include_str!("../examples/research/factor-recipe/query.generated.json");
pub(crate) const SCORES: &str =
    include_str!("../examples/research/factor-recipe/scores.generated.json");
pub(crate) const FORMULA: &str =
    include_str!("../examples/research/factor-recipe/formula.generated.json");
pub(crate) const LINEAGE: &str =
    include_str!("../examples/research/factor-recipe/lineage.generated.json");
pub(crate) const RAW: &str =
    include_str!("../examples/research/factor-recipe/raw-signals.synthetic.json");
const ROSTER: &str = include_str!("../examples/research/pit-ic/roster.synthetic.json");
const PRICES: &str = include_str!("../examples/research/pit-ic/prices.synthetic.json");
const BASE_QUERY: &str = include_str!("../examples/research/pit-ic/query.synthetic.json");

pub(crate) const DOCUMENTS: [(&str, &str, &str); 8] = [
    (
        "query",
        "examples/research/factor-recipe/query.generated.json",
        QUERY,
    ),
    (
        "roster",
        "examples/research/pit-ic/roster.synthetic.json",
        ROSTER,
    ),
    (
        "scores",
        "examples/research/factor-recipe/scores.generated.json",
        SCORES,
    ),
    (
        "prices",
        "examples/research/pit-ic/prices.synthetic.json",
        PRICES,
    ),
    (
        "raw_signals",
        "examples/research/factor-recipe/raw-signals.synthetic.json",
        RAW,
    ),
    (
        "base_query",
        "examples/research/pit-ic/query.synthetic.json",
        BASE_QUERY,
    ),
    (
        "formula",
        "examples/research/factor-recipe/formula.generated.json",
        FORMULA,
    ),
    (
        "lineage",
        "examples/research/factor-recipe/lineage.generated.json",
        LINEAGE,
    ),
];

fn worker() -> &'static str {
    WORKER.get_or_init(|| format!("{PREFIX}\n{CREATOR}\n{ADAPTER}"))
}
fn request() -> Value {
    json!({"raw_json":RAW,"roster_json":ROSTER,"prices_json":PRICES,
        "base_query_json":BASE_QUERY,"parameters":{"left_weight":1,"right_weight":1}})
}

/// All definition-time work is Rust parsing/hashing of embedded literal bytes.
pub(crate) fn transformation() -> Result<Value> {
    let formula: Value = serde_json::from_str(FORMULA)?;
    ensure!(
        formula["parameters"] == json!({"left_weight":1,"right_weight":1}),
        "fixed formula parameter drift"
    );
    Ok(json!({"version":1,"kind":"weighted_raw_difference",
        "formula_version":"weighted-raw-difference-v1","formula_slot":"formula",
        "raw_slot":"raw_signals","base_query_slot":"base_query",
        "generated_slots":["query","scores","formula","lineage"],
        "parameters":formula["parameters"],"factor_sha256":formula["factor_sha256"],
        "ast_sha256":formula["ast_sha256"],"parameters_sha256":formula["parameters_sha256"],
        "creator_source_sha256":policy::hash(CREATOR.as_bytes()),
        "adapter_sha256":policy::hash(format!("{PREFIX}\n{ADAPTER}").as_bytes()),
        "generator_worker_sha256":policy::hash(worker().as_bytes()),
        "generation_input_sha256":policy::digest(&request()),
        "generation_policy":"recompute_after_approval_require_exact_frozen_outputs",
        "clock_semantics":"synthetic_maximum_input_availability_not_historical_publication",
        "budget_units_per_attempt":1}))
}

fn check_generation(generated: &Value, input_sha: &str) -> Result<()> {
    let object = generated
        .as_object()
        .context("invalid fixed generation receipt")?;
    ensure!(
        object.len() == 7
            && generated["schema_version"] == 1
            && generated["scope"] == "fixed_weighted_difference_generation"
            && generated["input_sha256"] == input_sha,
        "fixed generation binding mismatch"
    );
    for (field, expected) in [
        ("formula_json", FORMULA),
        ("scores_json", SCORES),
        ("query_json", QUERY),
        ("lineage_json", LINEAGE),
    ] {
        ensure!(
            generated[field].as_str() == Some(expected),
            "fixed generation output mismatch: {field}"
        );
    }
    Ok(())
}

/// One approved invocation includes both deterministic score construction and Qlib.
/// It never loads a Python program or a user-supplied path from the working tree.
pub(crate) fn evaluate() -> Result<Value> {
    let input = policy::canonical(&request());
    let generated = fixed_python::run(worker(), input.as_bytes())?;
    check_generation(&generated, &policy::hash(input.as_bytes()))?;
    // Pass the actual recomputed bytes, after exact frozen-reference verification.
    // Keep the existing PIT result schema intact for historical workflow consumers.
    asof::pit_ic::evaluate(
        generated["query_json"]
            .as_str()
            .context("generated query missing")?
            .as_bytes(),
        ROSTER.as_bytes(),
        generated["scores_json"]
            .as_str()
            .context("generated scores missing")?
            .as_bytes(),
        PRICES.as_bytes(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn definition_without_python_or_project_cwd() {
        if std::env::var_os("ALPHA_WEIGHTED_DEFINITION_CHILD").is_some() {
            let def = crate::research_fixtures::definition(
                "Freeze without Python",
                "weighted_difference_v1",
                1,
            )
            .unwrap();
            assert_eq!(def["inputs"]["documents"].as_array().unwrap().len(), 8);
            assert_eq!(
                def["recipe"]["manifest"]["transformation"],
                transformation().unwrap()
            );
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        let output = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "research_weighted_difference::tests::definition_without_python_or_project_cwd",
                "--nocapture",
            ])
            .env("ALPHA_WEIGHTED_DEFINITION_CHILD", "1")
            .env("PATH", "/no-python-for-definition")
            .current_dir(dir.path())
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
    #[test]
    fn actual_prepare_recomputes_all_references_and_existing_qlib_matches() {
        let input = policy::canonical(&request());
        let generated = fixed_python::run(worker(), input.as_bytes()).unwrap();
        check_generation(&generated, &policy::hash(input.as_bytes())).unwrap();
        let output = evaluate().unwrap();
        let direct = asof::pit_ic::evaluate(
            QUERY.as_bytes(),
            ROSTER.as_bytes(),
            SCORES.as_bytes(),
            PRICES.as_bytes(),
        )
        .unwrap();
        assert_eq!(output, direct);
        assert_eq!(output["status"], "computed");
        assert_eq!(output["worker_input"]["observations"][2]["score"], 4.0);
        let actual = output["calculation"]["periods"][0]["pearson_ic"]
            .as_f64()
            .unwrap();
        assert!((actual - 19.0_f64 / 364.0_f64.sqrt()).abs() < 1e-12);
        assert_eq!(output["research_validated"], false);
        assert_eq!(output["deployment_permitted"], false);
    }
    #[test]
    fn changed_raw_is_recomputed_then_refused_instead_of_replaying_scores() {
        let mut supplied = request();
        let mut raw: Value = serde_json::from_str(RAW).unwrap();
        raw["records"][0]["value"] = json!(5);
        supplied["raw_json"] = json!(policy::canonical(&raw));
        let input = policy::canonical(&supplied);
        let generated = fixed_python::run(worker(), input.as_bytes()).unwrap();
        assert_ne!(generated["scores_json"], SCORES);
        assert!(check_generation(&generated, &policy::hash(input.as_bytes())).is_err());
    }
    #[test]
    fn incomplete_or_late_raw_and_parameter_variants_fail_the_fixed_adapter() {
        for late in [false, true] {
            let mut supplied = request();
            let mut raw: Value = serde_json::from_str(RAW).unwrap();
            if late {
                raw["records"][0]["received_at_utc_s"] = json!(301);
            } else {
                raw["records"].as_array_mut().unwrap().pop();
            }
            supplied["raw_json"] = json!(policy::canonical(&raw));
            assert!(fixed_python::run(worker(), policy::canonical(&supplied).as_bytes()).is_err());
        }
        let mut supplied = request();
        supplied["parameters"]["left_weight"] = json!(2);
        assert!(fixed_python::run(worker(), policy::canonical(&supplied).as_bytes()).is_err());
    }
    #[test]
    fn output_bytes_and_request_bindings_are_not_replaceable() {
        let input = policy::canonical(&request());
        let original = fixed_python::run(worker(), input.as_bytes()).unwrap();
        for name in [
            "formula_json",
            "scores_json",
            "query_json",
            "lineage_json",
            "input_sha256",
        ] {
            let mut changed = original.clone();
            changed[name] = json!("replacement");
            assert!(check_generation(&changed, &policy::hash(input.as_bytes())).is_err());
        }
        let mut unknown = original;
        unknown["extra"] = json!(true);
        assert!(check_generation(&unknown, &policy::hash(input.as_bytes())).is_err());
    }
}
