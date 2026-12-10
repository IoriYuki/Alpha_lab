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

pub const GRID_MEMBERS: [(&str, &str); 3] = [
    ("factor_grid_11_v1", "w11"),
    ("factor_grid_22_v1", "w22"),
    ("factor_grid_12_v1", "w12"),
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum GridMember {
    W11,
    W22,
    W12,
}
impl GridMember {
    fn index(self) -> usize {
        match self {
            Self::W11 => 0,
            Self::W22 => 1,
            Self::W12 => 2,
        }
    }
    pub(crate) fn name(self) -> &'static str {
        GRID_MEMBERS[self.index()].1
    }
    pub(crate) fn weights(self) -> (i64, i64) {
        match self {
            Self::W11 => (1, 1),
            Self::W22 => (2, 2),
            Self::W12 => (1, 2),
        }
    }
}
pub(crate) fn grid(fixture: &str) -> Option<GridMember> {
    GRID_MEMBERS
        .iter()
        .position(|(name, _)| *name == fixture)
        .map(|index| [GridMember::W11, GridMember::W22, GridMember::W12][index])
}
pub(crate) fn grid_member(fixture: &str) -> Option<&'static str> {
    grid(fixture).map(GridMember::name)
}

const GRID_PLAN_TEMPLATE: &str =
    include_str!("../examples/research/factor-recipe/grid-plan.template.generated.json");
const GRID_ANALYSIS: &str = include_str!("../integrations/factor_recipe/sensitivity.py");
const W22_REFERENCES: [(&str, &str, &str); 4] = [
    (
        "query",
        "examples/research/factor-recipe/query.w22.generated.json",
        include_str!("../examples/research/factor-recipe/query.w22.generated.json"),
    ),
    (
        "scores",
        "examples/research/factor-recipe/scores.w22.generated.json",
        include_str!("../examples/research/factor-recipe/scores.w22.generated.json"),
    ),
    (
        "formula",
        "examples/research/factor-recipe/formula.w22.generated.json",
        include_str!("../examples/research/factor-recipe/formula.w22.generated.json"),
    ),
    (
        "lineage",
        "examples/research/factor-recipe/lineage.w22.generated.json",
        include_str!("../examples/research/factor-recipe/lineage.w22.generated.json"),
    ),
];
const W12_REFERENCES: [(&str, &str, &str); 4] = [
    (
        "query",
        "examples/research/factor-recipe/query.w12.generated.json",
        include_str!("../examples/research/factor-recipe/query.w12.generated.json"),
    ),
    (
        "scores",
        "examples/research/factor-recipe/scores.w12.generated.json",
        include_str!("../examples/research/factor-recipe/scores.w12.generated.json"),
    ),
    (
        "formula",
        "examples/research/factor-recipe/formula.w12.generated.json",
        include_str!("../examples/research/factor-recipe/formula.w12.generated.json"),
    ),
    (
        "lineage",
        "examples/research/factor-recipe/lineage.w12.generated.json",
        include_str!("../examples/research/factor-recipe/lineage.w12.generated.json"),
    ),
];
pub(crate) fn grid_documents(
    member: GridMember,
) -> [(&'static str, &'static str, &'static str); 8] {
    let mut documents = DOCUMENTS;
    let references = match member {
        GridMember::W11 => return documents,
        GridMember::W22 => W22_REFERENCES,
        GridMember::W12 => W12_REFERENCES,
    };
    for (index, reference) in [0, 2, 6, 7].into_iter().zip(references) {
        documents[index] = reference;
    }
    documents
}
fn grid_request(member: GridMember) -> Value {
    let (left, right) = member.weights();
    let mut input = request();
    input["parameters"] = json!({"left_weight":left,"right_weight":right});
    input
}
fn grid_adapter(member: GridMember) -> String {
    let (left, right) = member.weights();
    ADAPTER.replacen(
        "_request['parameters'] == {'left_weight': 1, 'right_weight': 1}",
        &format!("_request['parameters'] == {{'left_weight': {left}, 'right_weight': {right}}}"),
        1,
    )
}
static GRID_WORKERS: [OnceLock<String>; 3] = [OnceLock::new(), OnceLock::new(), OnceLock::new()];
fn grid_worker(member: GridMember) -> &'static str {
    GRID_WORKERS[member.index()]
        .get_or_init(|| format!("{PREFIX}\n{CREATOR}\n{}", grid_adapter(member)))
}

pub(crate) fn grid_transformation(member: GridMember) -> Result<Value> {
    let documents = grid_documents(member);
    let formula: Value = serde_json::from_str(documents[6].2)?;
    let input = grid_request(member);
    ensure!(
        formula["parameters"] == input["parameters"],
        "fixed grid formula drift"
    );
    let mut result = transformation()?;
    result["kind"] = json!("fixed_grid_weighted_difference");
    result["grid_member"] = json!(member.name());
    result["grid_policy_version"] = json!("fixed-weighted-difference-grid-v1");
    for key in [
        "parameters",
        "factor_sha256",
        "ast_sha256",
        "parameters_sha256",
    ] {
        result[key] = formula[key].clone();
    }
    result["adapter_sha256"] = json!(policy::hash(
        format!("{PREFIX}\n{}", grid_adapter(member)).as_bytes()
    ));
    result["generator_worker_sha256"] = json!(policy::hash(grid_worker(member).as_bytes()));
    result["generation_input_sha256"] = json!(policy::digest(&input));
    Ok(result)
}

/// Exact sensitivity.freeze plan, with only the measured executable identity injected.
/// No Python, file reads, optional parameters, or additional original-document slots.
pub(crate) fn grid_plan(binary_sha256: &str) -> Result<Value> {
    ensure!(
        binary_sha256.len() == 64
            && binary_sha256
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid_input"
    );
    let mut plan: Value = serde_json::from_str(GRID_PLAN_TEMPLATE)?;
    ensure!(
        plan["engine"]["binary_sha256"] == "RUNNING_EXECUTABLE_SHA256"
            && plan["generator_sha256"] == policy::hash(CREATOR.as_bytes())
            && plan["analysis_sha256"] == policy::hash(GRID_ANALYSIS.as_bytes())
            && plan["max_recipe_attempts"] == 3
            && plan["max_retries"] == 0,
        "fixed grid plan source drift"
    );
    for (index, member) in [GridMember::W11, GridMember::W22, GridMember::W12]
        .into_iter()
        .enumerate()
    {
        let formula: Value = serde_json::from_str(grid_documents(member)[6].2)?;
        ensure!(
            plan["grid"][index]["parameters"] == formula["parameters"]
                && plan["grid"][index]["factor_sha256"] == formula["factor_sha256"],
            "fixed grid entry drift"
        );
    }
    plan["engine"]["binary_sha256"] = json!(binary_sha256);
    Ok(plan)
}

pub(crate) fn evaluate_grid(member: GridMember) -> Result<Value> {
    let input = policy::canonical(&grid_request(member));
    let generated = fixed_python::run(grid_worker(member), input.as_bytes())?;
    let documents = grid_documents(member);
    ensure!(
        generated
            .as_object()
            .context("invalid fixed generation receipt")?
            .len()
            == 7
            && generated["schema_version"] == 1
            && generated["scope"] == "fixed_weighted_difference_generation"
            && generated["input_sha256"] == policy::hash(input.as_bytes()),
        "fixed generation binding mismatch"
    );
    for (key, index) in [
        ("query_json", 0),
        ("scores_json", 2),
        ("formula_json", 6),
        ("lineage_json", 7),
    ] {
        ensure!(
            generated[key].as_str() == Some(documents[index].2),
            "fixed grid generation output mismatch: {key}"
        );
    }
    asof::pit_ic::evaluate(
        generated["query_json"]
            .as_str()
            .context("missing query")?
            .as_bytes(),
        ROSTER.as_bytes(),
        generated["scores_json"]
            .as_str()
            .context("missing scores")?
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
            for (fixture, _) in GRID_MEMBERS {
                let mut grid = crate::research_fixtures::definition(
                    "Freeze the fixed grid without Python",
                    fixture,
                    1,
                )
                .unwrap();
                assert_eq!(grid["inputs"]["documents"].as_array().unwrap().len(), 8);
                assert_eq!(
                    grid["execution_admission"]["grid_plan_sha256"],
                    policy::digest(&grid["execution_admission"]["grid_plan"])
                );
                crate::research_fixtures::bind_study_instance(&mut grid, &"a".repeat(64)).unwrap();
                crate::research_fixtures::check_audit_inputs(&grid).unwrap();
            }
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

    #[test]
    fn grid_plan_matches_python_freeze_including_canonical_bytes() {
        let analysis = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("integrations/factor_recipe/sensitivity.py");
        let script = r#"
import importlib.util, sys
spec = importlib.util.spec_from_file_location('alpha_fixed_grid_test', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
_, plan = module.freeze(None)
sys.stdout.buffer.write(module.recipe.canonical(plan))
"#;
        let output = std::process::Command::new("python3")
            .args(["-I", "-B", "-c", script])
            .arg(analysis)
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let python: Value = serde_json::from_slice(&output.stdout).unwrap();
        let rust = grid_plan(python["engine"]["binary_sha256"].as_str().unwrap()).unwrap();
        assert_eq!(rust, python);
        assert_eq!(policy::canonical(&rust).as_bytes(), output.stdout);
        assert_eq!(policy::digest(&rust), policy::hash(&output.stdout));
        assert!(grid_plan("not-a-digest").is_err());
    }

    #[test]
    fn grid_members_recompute_their_own_scores_with_existing_qlib() {
        for (member, scores) in [
            (GridMember::W11, [1.0, 2.0, 4.0]),
            (GridMember::W22, [2.0, 4.0, 8.0]),
            (GridMember::W12, [-2.0, -3.0, -2.0]),
        ] {
            let output = evaluate_grid(member).unwrap();
            let documents = grid_documents(member);
            let direct = asof::pit_ic::evaluate(
                documents[0].2.as_bytes(),
                ROSTER.as_bytes(),
                documents[2].2.as_bytes(),
                PRICES.as_bytes(),
            )
            .unwrap();
            assert_eq!(output, direct);
            assert_eq!(output["status"], "computed");
            for (index, expected) in scores.into_iter().enumerate() {
                assert_eq!(
                    output["worker_input"]["observations"][index]["score"],
                    expected
                );
            }
            let period = &output["calculation"]["periods"][0];
            let expected = if member == GridMember::W12 {
                1.0_f64 / 13.0_f64.sqrt()
            } else {
                19.0_f64 / 364.0_f64.sqrt()
            };
            assert!((period["pearson_ic"].as_f64().unwrap() - expected).abs() < 1e-12);
            assert_eq!(
                period["rank_ic"],
                if member == GridMember::W12 { 0.0 } else { 1.0 }
            );
            assert_eq!(output["research_validated"], false);
            assert_eq!(output["deployment_permitted"], false);
        }
        assert_eq!(grid_documents(GridMember::W11), DOCUMENTS);
        assert_eq!(grid_worker(GridMember::W11), worker());
    }

    #[test]
    fn grid_adapter_never_accepts_a_different_fixed_point() {
        for member in [GridMember::W11, GridMember::W22, GridMember::W12] {
            let mut input = grid_request(member);
            input["parameters"]["left_weight"] = json!(9);
            assert!(
                fixed_python::run(grid_worker(member), policy::canonical(&input).as_bytes())
                    .is_err()
            );
        }
        // Registering 2/2 does not broaden the historical standalone 1/1 adapter.
        assert!(fixed_python::run(
            worker(),
            policy::canonical(&grid_request(GridMember::W22)).as_bytes()
        )
        .is_err());
    }

    #[test]
    fn grid_admission_requires_one_unit_instance_and_exact_plan() {
        let mut shared_plan = None;
        for (fixture, _) in GRID_MEMBERS {
            assert!(crate::research_fixtures::definition("Grid", fixture, 2).is_err());
            let mut frozen = crate::research_fixtures::definition("Grid", fixture, 1).unwrap();
            assert!(crate::research_fixtures::execute(&frozen).is_err());
            let plan = frozen["execution_admission"]["grid_plan"].clone();
            assert_eq!(
                plan["engine"]["binary_sha256"],
                frozen["code"]["manifest"]["executable"]["sha256"]
            );
            if let Some(previous) = &shared_plan {
                assert_eq!(previous, &plan);
            }
            shared_plan = Some(plan);
            crate::research_fixtures::bind_study_instance(&mut frozen, &"b".repeat(64)).unwrap();
            assert!(
                crate::research_fixtures::bind_study_instance(&mut frozen, &"c".repeat(64))
                    .is_err()
            );
            for pointer in [
                "/execution_admission/grid_plan_sha256",
                "/execution_admission/grid_plan/max_retries",
                "/execution_admission/grid_plan/engine/binary_sha256",
                "/recipe/manifest/transformation/parameters/left_weight",
                "/inputs/documents/2/content",
            ] {
                let mut changed = frozen.clone();
                *changed.pointer_mut(pointer).unwrap() = json!("corrupt");
                assert!(
                    crate::research_fixtures::execute(&changed).is_err(),
                    "{fixture}: {pointer}"
                );
            }
            assert_eq!(
                crate::research_fixtures::execute(&frozen).unwrap()["status"],
                "computed"
            );
            let renamed =
                crate::research_fixtures::definition("Changed question", fixture, 1).unwrap();
            assert_eq!(
                renamed["execution_admission"]["grid_plan"],
                frozen["execution_admission"]["grid_plan"]
            );
        }
        let old = crate::research_fixtures::definition("Old weighted", "weighted_difference_v1", 2)
            .unwrap();
        assert!(old["execution_admission"].get("grid_plan").is_none());
        assert_eq!(
            old["recipe"]["manifest"]["transformation"],
            transformation().unwrap()
        );
    }
}
