//! Frozen, embedded synthetic recipes. This is not a scientific admission authority.
use crate::{
    asof::{self, portfolio::optimizer},
    order_audit, policy, research, research_component, research_portfolio_study,
    research_weighted_difference, PROVENANCE,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, sync::OnceLock};

const POLICY_VERSION: &str = "synthetic-research-recipes-v1";
pub(crate) const FIXTURES: [&str; 9] = [
    "pit_ic_v1",
    "pit_ic_late_v1",
    "portfolio_v1",
    "weighted_difference_v1",
    "portfolio_study_baseline_v1",
    "portfolio_study_candidate_v1",
    "factor_grid_11_v1",
    "factor_grid_22_v1",
    "factor_grid_12_v1",
];

pub fn is_registered(fixture: &str) -> bool {
    is_plannable(fixture) || research_component::arm(fixture).is_some()
}

pub(crate) fn is_plannable(fixture: &str) -> bool {
    FIXTURES.contains(&fixture) || is_single_portfolio_case(fixture)
}

pub(crate) fn is_single_portfolio_case(fixture: &str) -> bool {
    order_audit::case_id(fixture).is_some() || optimizer::case_id(fixture).is_some()
}

pub fn is_portfolio(fixture: &str) -> bool {
    fixture == "portfolio_v1" || research_portfolio_study::arm(fixture).is_some()
}

fn uses_position_ledger(fixture: &str) -> bool {
    is_portfolio(fixture) || is_single_portfolio_case(fixture)
}
const QLIB_COMMIT: &str = "8a165037314818e6d6b93dc165841e5582063a74";
const REQUIREMENTS: &str = include_str!("../workers/qlib_ic/requirements.txt");
const PIT_QUERY: &str = include_str!("../examples/research/pit-ic/query.synthetic.json");
const PIT_ROSTER: &str = include_str!("../examples/research/pit-ic/roster.synthetic.json");
const PIT_SCORES: &str = include_str!("../examples/research/pit-ic/scores.synthetic.json");
const PIT_PRICES: &str = include_str!("../examples/research/pit-ic/prices.synthetic.json");
static EXECUTABLE: OnceLock<Value> = OnceLock::new();

struct Document {
    slot: &'static str,
    source: &'static str,
    original: &'static str,
    content: String,
}

impl Document {
    fn new(slot: &'static str, source: &'static str, original: &'static str) -> Self {
        Self {
            slot,
            source,
            original,
            content: original.to_owned(),
        }
    }

    fn manifest(&self) -> Value {
        json!({"slot": self.slot, "source": self.source,
            "embedded_source_sha256": policy::hash(self.original.as_bytes()),
            "sha256": policy::hash(self.content.as_bytes()), "bytes": self.content.len(),
            "encoding": "utf-8", "content": self.content})
    }
}

struct Recipe {
    calculator: &'static str,
    documents: Vec<Document>,
    transformation: Value,
}

fn recipe(fixture: &str) -> Result<Recipe> {
    let mut result = match fixture {
        "pit_ic_v1" | "pit_ic_late_v1" => Recipe {
            calculator: "asof::pit_ic::evaluate",
            documents: vec![
                Document::new(
                    "query",
                    "examples/research/pit-ic/query.synthetic.json",
                    PIT_QUERY,
                ),
                Document::new(
                    "roster",
                    "examples/research/pit-ic/roster.synthetic.json",
                    PIT_ROSTER,
                ),
                Document::new(
                    "scores",
                    "examples/research/pit-ic/scores.synthetic.json",
                    PIT_SCORES,
                ),
                Document::new(
                    "prices",
                    "examples/research/pit-ic/prices.synthetic.json",
                    PIT_PRICES,
                ),
            ],
            transformation: Value::Null,
        },
        "portfolio_v1" => Recipe {
            calculator: "asof::portfolio::evaluate",
            documents: vec![
                Document::new(
                    "query",
                    "examples/research/portfolio/query.synthetic.json",
                    include_str!("../examples/research/portfolio/query.synthetic.json"),
                ),
                Document::new(
                    "roster1",
                    "examples/research/portfolio/roster1.synthetic.json",
                    include_str!("../examples/research/portfolio/roster1.synthetic.json"),
                ),
                Document::new(
                    "roster2",
                    "examples/research/portfolio/roster2.synthetic.json",
                    include_str!("../examples/research/portfolio/roster2.synthetic.json"),
                ),
                Document::new(
                    "roster3",
                    "examples/research/portfolio/roster3.synthetic.json",
                    include_str!("../examples/research/portfolio/roster3.synthetic.json"),
                ),
                Document::new(
                    "scores",
                    "examples/research/portfolio/scores.synthetic.json",
                    include_str!("../examples/research/portfolio/scores.synthetic.json"),
                ),
                Document::new(
                    "quotes",
                    "examples/research/portfolio/quotes.synthetic.json",
                    include_str!("../examples/research/portfolio/quotes.synthetic.json"),
                ),
            ],
            transformation: Value::Null,
        },
        name if is_single_portfolio_case(name) => {
            let mut documents = recipe("portfolio_v1")?.documents;
            documents.push(Document::new(
                "settlement",
                "examples/research/portfolio/settlement.synthetic.json",
                order_audit::CALENDAR,
            ));
            if let Some(id) = optimizer::case_id(name) {
                documents.push(Document::new(
                    "protocol",
                    "examples/research/portfolio-optimizer/protocol.synthetic.json",
                    optimizer::PROTOCOL,
                ));
                Recipe {
                    calculator: "asof::portfolio::optimizer::evaluate",
                    documents,
                    transformation: optimizer::transformation(id)?,
                }
            } else {
                documents.push(Document::new(
                    "protocol",
                    "examples/research/order-audit/protocol.synthetic.json",
                    order_audit::PROTOCOL,
                ));
                Recipe {
                    calculator: "order_audit::execute_case",
                    documents,
                    transformation: order_audit::plan(
                        order_audit::case_id(name).context("unknown order case")?,
                    )?,
                }
            }
        }
        "weighted_difference_v1" => Recipe {
            calculator: "research_weighted_difference::evaluate",
            documents: research_weighted_difference::DOCUMENTS
                .iter()
                .map(|(slot, source, content)| Document::new(slot, source, content))
                .collect(),
            transformation: research_weighted_difference::transformation()?,
        },
        "portfolio_study_baseline_v1" | "portfolio_study_candidate_v1" => {
            let arm = research_portfolio_study::arm(fixture).context("unknown study arm")?;
            Recipe {
                calculator: "research_portfolio_study::evaluate",
                documents: research_portfolio_study::documents(arm)
                    .into_iter()
                    .map(|(slot, source, content)| Document::new(slot, source, content))
                    .collect(),
                transformation: research_portfolio_study::transformation(arm)?,
            }
        }
        "factor_grid_11_v1" | "factor_grid_22_v1" | "factor_grid_12_v1" => {
            let member =
                research_weighted_difference::grid(fixture).context("unknown grid member")?;
            Recipe {
                calculator: "research_weighted_difference::evaluate_grid",
                documents: research_weighted_difference::grid_documents(member)
                    .into_iter()
                    .map(|(slot, source, content)| Document::new(slot, source, content))
                    .collect(),
                transformation: research_weighted_difference::grid_transformation(member)?,
            }
        }
        "component_baseline_v1" | "component_current_v1" => Recipe {
            calculator: "research_component::evaluate",
            documents: vec![Document::new(
                "panel",
                research_component::PANEL_SOURCE,
                research_component::PANEL,
            )],
            transformation: research_component::transformation(
                research_component::arm(fixture).context("unknown component arm")?,
            )?,
        },
        _ => anyhow::bail!("unsupported synthetic research fixture"),
    };
    if fixture == "pit_ic_late_v1" {
        // Change only one literal clock in the embedded bytes, then rebind its digest.
        // No caller can supply a mutation, data, path, executable or worker program.
        let query: Value = serde_json::from_str(PIT_QUERY)?;
        let decision = query["decision_utc_s"]
            .as_u64()
            .context("embedded decision missing")?;
        let late = decision.checked_add(1).context("embedded clock overflow")?;
        let original = "\"received_at_utc_s\": 210";
        ensure!(
            PIT_SCORES.matches(original).count() == 3,
            "embedded negative recipe drift"
        );
        let scores = PIT_SCORES.replacen(original, &format!("\"received_at_utc_s\": {late}"), 1);
        let old_hash = policy::hash(PIT_SCORES.as_bytes());
        ensure!(
            PIT_QUERY.matches(&old_hash).count() == 1,
            "embedded score binding drift"
        );
        result.documents[0].content =
            PIT_QUERY.replacen(&old_hash, &policy::hash(scores.as_bytes()), 1);
        result.documents[2].content = scores;
        result.transformation = json!({"version": 1, "kind": "first_score_received_after_decision",
            "base_fixture": "pit_ic_v1", "record_index": 0, "received_at_utc_s": late,
            "serialization": "single_literal_replacement_preserving_other_source_bytes",
            "query_digest_rebound": true});
    }
    Ok(result)
}

impl Recipe {
    fn inputs(&self) -> Value {
        let documents: Vec<Value> = self.documents.iter().map(Document::manifest).collect();
        json!({"sha256":policy::digest(&json!(documents)), "documents":documents})
    }
}

/// Bundled descriptors without measuring the executable or executing the recipe.
pub(crate) fn fixture_inputs(fixture: &str) -> Result<Value> {
    Ok(recipe(fixture)?.inputs())
}

/// Describe only the fixed inputs compiled into this executable. Keep source rows private.
pub fn dataset_catalog() -> Result<Value> {
    let mut datasets = Vec::new();
    for fixture in FIXTURES {
        let recipe = recipe(fixture)?;
        let documents: Vec<_> = recipe
            .documents
            .iter()
            .map(|document| {
                let generated_reference = ((fixture == "weighted_difference_v1"
                    || research_weighted_difference::grid_member(fixture).is_some())
                    && ["query", "scores", "formula", "lineage"].contains(&document.slot))
                    || (research_portfolio_study::arm(fixture).is_some()
                        && ["query", "roster1", "roster2", "roster3", "scores", "quotes"]
                            .contains(&document.slot));
                let materialization = if generated_reference {
                    "embedded_generated_reference"
                } else if document.original == document.content {
                    "embedded_original"
                } else {
                    "derived_in_memory"
                };
                json!({
                    "slot": document.slot, "source": document.source,
                    "source_bytes": document.original.len(),
                    "source_sha256": policy::hash(document.original.as_bytes()),
                    "fixture_document_bytes": document.content.len(),
                    "fixture_document_sha256": policy::hash(document.content.as_bytes()),
                    "materialization": materialization,
                })
            })
            .collect();
        datasets.push(json!({
            "fixture": fixture, "kind": "registered_synthetic_fixture",
            "documents": documents, "derivation": recipe.transformation,
            "coverage": "Fixed bundled synthetic observations.",
            "real_data_rights": "not_assessed", "real_data_coverage": null,
        }));
    }
    Ok(json!({
        "schema_version": 1, "scope": "registered_synthetic_dataset_metadata",
        "datasets": datasets, "real_data_catalog": false, "synthetic_only": true,
        "research_validated": false, "deployment_permitted": false,
        "limitations": [
            "Digests describe this executable's embedded inputs and their fixed in-memory transformations.",
            "Real-market coverage, historical availability and data license grants require separate evidence."
        ]
    }))
}

/// Only the named, bundled synthetic documents may leave the run ledger as audit originals.
/// Compare their complete byte-bearing descriptors, independently of any stored scope label.
pub(crate) fn check_audit_inputs(definition: &Value) -> Result<()> {
    let deny = "evidence_release_denied";
    ensure!(
        definition["schema_version"] == 1
            && definition["scope"] == "synthetic_research_recipe"
            && definition["provenance"] == PROVENANCE
            && definition["synthetic_only"] == true
            && definition["research_validated"] == false
            && definition["deployment_permitted"] == false,
        "{deny}"
    );
    let fixture = definition["fixture"].as_str().context(deny)?;
    let permitted = fixture_inputs(fixture).map_err(|_| anyhow::anyhow!(deny))?;
    ensure!(definition["inputs"] == permitted, "{deny}");
    Ok(())
}

pub(crate) fn executable_identity() -> Result<Value> {
    if let Some(value) = EXECUTABLE.get() {
        return Ok(value.clone());
    }
    // Linux /proc refers to the running executable inode, even after pathname replacement.
    // The cache is process-local: a restarted/upgraded executable must measure itself again.
    let mut file =
        File::open("/proc/self/exe").context("running executable identity unavailable")?;
    let size = file.metadata()?.len();
    ensure!(
        size > 0 && size <= 512 * 1024 * 1024,
        "executable identity size limit"
    );
    let mut digest = Sha256::new();
    let mut seen = 0_u64;
    let mut buffer = [0_u8; 65536];
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        seen += count as u64;
        ensure!(seen <= size, "executable changed during identity read");
        digest.update(&buffer[..count]);
    }
    ensure!(seen == size, "incomplete executable identity");
    let value = json!({"sha256": format!("{:x}", digest.finalize()), "bytes": size,
        "kind": "running_linux_executable_bytes", "verification": "measured_in_current_process"});
    let _ = EXECUTABLE.set(value);
    Ok(EXECUTABLE
        .get()
        .context("executable identity cache unavailable")?
        .clone())
}

fn runtime_versions() -> Value {
    json!({"python": "3.12.14", "numpy": "2.3.5", "pandas": "2.2.3", "scipy": "1.17.0"})
}

fn source_manifest(fixture: &str) -> Value {
    let files: [(&str, &[u8]); 11] = [
        ("Cargo.toml", include_bytes!("../Cargo.toml")),
        ("Cargo.lock", include_bytes!("../Cargo.lock")),
        (
            "src/research_fixtures.rs",
            include_bytes!("research_fixtures.rs"),
        ),
        ("src/research.rs", include_bytes!("research.rs")),
        ("src/qlib_ic.rs", include_bytes!("qlib_ic.rs")),
        ("src/fixed_python.rs", include_bytes!("fixed_python.rs")),
        ("src/attempt_usage.rs", include_bytes!("attempt_usage.rs")),
        ("src/asof.rs", include_bytes!("asof.rs")),
        ("src/asof/pit_ic.rs", include_bytes!("asof/pit_ic.rs")),
        ("src/asof/portfolio.rs", include_bytes!("asof/portfolio.rs")),
        ("src/asof/execution.rs", include_bytes!("asof/execution.rs")),
    ];
    let mut manifest = files
        .into_iter()
        .map(|(path, bytes)| json!({"path":path, "sha256":policy::hash(bytes)}))
        .collect::<Vec<_>>();
    if fixture == "weighted_difference_v1"
        || research_weighted_difference::grid_member(fixture).is_some()
    {
        manifest.extend([
            json!({"path":"src/research_weighted_difference.rs",
                "sha256":policy::hash(include_bytes!("research_weighted_difference.rs"))}),
            json!({"path":"integrations/factor_recipe/cli.py",
                "sha256":policy::hash(include_bytes!("../integrations/factor_recipe/cli.py"))}),
        ]);
    }
    if research_weighted_difference::grid_member(fixture).is_some() {
        manifest.extend([
            json!({"path":"integrations/factor_recipe/sensitivity.py",
                "sha256":policy::hash(include_bytes!("../integrations/factor_recipe/sensitivity.py"))}),
            json!({"path":"examples/research/factor-recipe/grid-plan.template.generated.json",
                "sha256":policy::hash(include_bytes!("../examples/research/factor-recipe/grid-plan.template.generated.json"))}),
        ]);
    }
    if research_portfolio_study::arm(fixture).is_some() {
        manifest.extend([
            json!({"path":"src/research_portfolio_study.rs",
                "sha256":policy::hash(include_bytes!("research_portfolio_study.rs"))}),
            json!({"path":"integrations/portfolio_study/compare.py",
                "sha256":policy::hash(include_bytes!("../integrations/portfolio_study/compare.py"))}),
        ]);
    }
    if is_single_portfolio_case(fixture) {
        manifest.push(json!({"path":"src/order_audit.rs","sha256":policy::hash(include_bytes!("order_audit.rs"))}));
    }
    if optimizer::case_id(fixture).is_some() {
        manifest.extend([
            json!({"path":"src/asof/portfolio/optimizer.rs","sha256":policy::hash(include_bytes!("asof/portfolio/optimizer.rs"))}),
            json!({"path":"src/asof/portfolio/settlement.rs","sha256":policy::hash(include_bytes!("asof/portfolio/settlement.rs"))}),
            json!({"path":"src/research_component.rs","sha256":policy::hash(include_bytes!("research_component.rs"))}),
        ]);
    }
    if research_component::arm(fixture).is_some() {
        manifest.extend(
            research_component::source_pins()
                .as_array()
                .expect("fixed source list")
                .iter()
                .map(|source| json!({"path":source["path"],"sha256":source["sha256"]})),
        );
    }
    json!(manifest)
}

fn environment(fixture: &str) -> Value {
    let files: [(&str, &[u8]); 5] = [
        (
            "workers/qlib_ic/calc_ic.py",
            include_bytes!("../workers/qlib_ic/calc_ic.py"),
        ),
        (
            "workers/qlib_ic/adapter.py",
            include_bytes!("../workers/qlib_ic/adapter.py"),
        ),
        (
            "workers/qlib_cost/position.py",
            include_bytes!("../workers/qlib_cost/position.py"),
        ),
        (
            "workers/qlib_cost/adapter.py",
            include_bytes!("../workers/qlib_cost/adapter.py"),
        ),
        (
            "third_party/qlib/LICENSE",
            include_bytes!("../third_party/qlib/LICENSE"),
        ),
    ];
    let optimizer = optimizer::case_id(fixture).is_some();
    let mut sources = files.to_vec();
    if optimizer {
        sources.extend([
            (
                "third_party/qlib/qlib/contrib/strategy/optimizer/base.py",
                include_bytes!("../third_party/qlib/qlib/contrib/strategy/optimizer/base.py")
                    .as_slice(),
            ),
            (
                "third_party/qlib/qlib/contrib/strategy/optimizer/optimizer.py",
                include_bytes!("../third_party/qlib/qlib/contrib/strategy/optimizer/optimizer.py")
                    .as_slice(),
            ),
            (
                "workers/qlib_optimizer/adapter.py",
                include_bytes!("../workers/qlib_optimizer/adapter.py").as_slice(),
            ),
        ]);
    }
    let worker_scope = if optimizer {
        "One fixed solver with the CPU and wall limits in the frozen recipe. Separate Qlib Position verification uses the existing 20-second timeout."
    } else if research_component::arm(fixture).is_some() {
        "The trusted numerical worker uses host PATH, isolated Python and the CPU and wall limits frozen in the component plan. Host and orchestration resources are outside those limits."
    } else {
        "The fixed Python runner uses host PATH, isolated Python and a 20-second GNU timeout; it is not hostile-code isolation."
    };
    let mut manifest = json!({"os":std::env::consts::OS, "arch":std::env::consts::ARCH,
        "qlib_commit":if fixture=="component_baseline_v1" {research_component::BASELINE_COMMIT}else{QLIB_COMMIT}, "requirements_sha256":policy::hash(REQUIREMENTS.as_bytes()),
        "requirements_text":REQUIREMENTS, "declared_versions":runtime_versions(),
        "version_evidence_at_definition":"declared_only_no_worker_started",
        "execution_version_policy":if optimizer {"exact_optimizer_if_invoked_ledger_versions_unreported"} else if uses_position_ledger(fixture) {"not_reported_by_existing_ledger_worker"} else {"require_exact_actual_ic_worker_versions_if_invoked"},
        "worker_sources":sources.into_iter().map(|(path, bytes)| json!({"path":path,"sha256":policy::hash(bytes)})).collect::<Vec<_>>(),
        "limitations":["Dependency source/binary content and host image are not attested.",
            "The existing portfolio ledger worker reports no runtime versions; its dependencies remain declared only.",
            worker_scope]});
    manifest["sha256"] = json!(policy::digest(&manifest));
    manifest
}

/// Freeze an allowlisted engineering recipe without opening a database or starting a worker.
/// The persisted Value is readable after upgrades; only executing it requires an exact match.
pub fn definition(question: &str, fixture: &str, budget_units: u64) -> Result<Value> {
    ensure!(
        !question.trim().is_empty()
            && question.chars().count() <= 2000
            && question.len() <= 8000
            && !question.contains('\0'),
        "invalid research question"
    );
    ensure!(
        (1..=10).contains(&budget_units),
        "invalid synthetic invocation budget"
    );
    ensure!(
        (research_portfolio_study::arm(fixture).is_none()
            && research_weighted_difference::grid_member(fixture).is_none()
            && research_component::arm(fixture).is_none()
            && !is_single_portfolio_case(fixture))
            || budget_units == 1,
        "fixed study arm permits exactly one invocation unit"
    );
    let recipe = recipe(fixture)?;
    let inputs = recipe.inputs();
    let recipe_body = json!({"id":fixture, "version":1, "calculator":recipe.calculator,
        "inputs_sha256":inputs["sha256"], "transformation":recipe.transformation});
    let recipe = json!({"sha256":policy::digest(&recipe_body), "manifest":recipe_body});
    let code_body = json!({"package":env!("CARGO_PKG_NAME"), "package_version":env!("CARGO_PKG_VERSION"),
        "executable":executable_identity()?, "embedded_source_manifest":source_manifest(fixture)});
    let code = json!({"sha256":policy::digest(&code_body), "manifest":code_body});
    let environment = environment(fixture);
    let policy_body = json!({"version":POLICY_VERSION, "preflight_version":research::POLICY_VERSION,
        "fixture":fixture, "work_unit":"one_fixed_synthetic_invocation", "units_per_attempt":1,
        "question_sha256":policy::hash(question.as_bytes()), "budget_units":budget_units,
        "budget_enforcement":"caller_store_reserves_and_charges_before_execute",
        "scientific_admission":"blocked_until_independent_real_evidence_and_authority",
        "recipe_sha256":recipe["sha256"], "code_sha256":code["sha256"],
        "environment_sha256":environment["sha256"]});
    let policy = json!({"sha256":policy::digest(&policy_body), "manifest":policy_body});
    let mut request: Value =
        serde_json::from_str(include_str!("../examples/research/draft.synthetic.json"))?;
    request["candidate"] = json!({"id":fixture,"hypothesis":question});
    request["profile"]["market"] = json!("OTHER");
    request["profile"]["universe"] = json!("EMBEDDED_SYNTHETIC_FIXTURE_ONLY");
    request["profile"]["strategy"] = json!(if is_portfolio(fixture)
        || optimizer::case_id(fixture).is_some()
    {
        "portfolio_long_only"
    } else {
        "factor_long_only"
    });
    request["bindings"] = json!({"code_sha256":code["sha256"], "data_sha256":inputs["sha256"], "protocol_sha256":policy["sha256"]});
    // Never replace unknown scientific assertions with fabricated passes. The zero
    // declared monetary cost is separate from the store's synthetic invocation units.
    for assertion in research::ASSERTIONS {
        request["assertions"][assertion] = json!("unknown");
    }
    let preflight = json!({"request":request, "receipt":research::evaluate(&request)?});
    let mut definition = json!({"schema_version":1, "scope":"synthetic_research_recipe", "provenance":PROVENANCE,
        "question":question, "fixture":fixture, "budget_units":budget_units,
        "recipe":recipe, "inputs":inputs, "code":code, "environment":environment,
        "policy":policy, "preflight":preflight,
        "execution_admission":{"scope":"explicit_builtin_synthetic_recipe", "units_per_attempt":1,
            "requires_store_approval_and_budget_reservation":true,
            "question_role":"provenance_only_does_not_change_embedded_calculation",
            "scientific_execution_permitted":false,
            "reason":"A fixed engineering regression can exercise blocked cases; scientific preflight remains unchanged."},
        "synthetic_only":true, "research_validated":false, "deployment_permitted":false});
    if research_weighted_difference::grid_member(fixture).is_some() {
        let binary = definition["code"]["manifest"]["executable"]["sha256"]
            .as_str()
            .context("missing executable hash")?;
        let plan = research_weighted_difference::grid_plan(binary)?;
        definition["execution_admission"]["grid_plan_sha256"] = json!(policy::digest(&plan));
        definition["execution_admission"]["grid_plan"] = plan;
    }
    if research_component::arm(fixture).is_some() {
        let binary = definition["code"]["manifest"]["executable"]["sha256"]
            .as_str()
            .context("missing executable hash")?;
        let plan = research_component::plan(binary)?;
        definition["execution_admission"]["component_plan_sha256"] = json!(policy::digest(&plan));
        definition["execution_admission"]["component_plan"] = plan;
    }
    Ok(definition)
}

/// Attach an owner-scoped study context already authenticated by the caller.
/// This helper cannot create a study, assign an owner, or authorize execution.
pub(crate) fn bind_study_instance(definition: &mut Value, digest: &str) -> Result<()> {
    let fixture = definition["fixture"].as_str().context("invalid_input")?;
    ensure!(
        (research_portfolio_study::arm(fixture).is_some()
            || research_weighted_difference::grid_member(fixture).is_some()
            || research_component::arm(fixture).is_some())
            && digest.len() == 64
            && digest
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid_input"
    );
    let admission = definition["execution_admission"]
        .as_object_mut()
        .context("integrity_failed")?;
    ensure!(
        admission
            .get("study_instance_sha256")
            .is_none_or(|existing| existing == digest),
        "study_instance_conflict"
    );
    admission.insert("study_instance_sha256".into(), json!(digest));
    Ok(())
}

/// Bind the ledger's immutable slot allocation after its owner and campaign
/// reservation checks. This validates metadata; it does not authorize a worker.
pub(crate) fn bind_component_campaign(definition: &mut Value, binding: &Value) -> Result<()> {
    let fixture = definition["fixture"].as_str().context("invalid_input")?;
    ensure!(research_component::arm(fixture).is_some(), "invalid_input");
    let instance = definition["execution_admission"]["study_instance_sha256"]
        .as_str()
        .context("study instance binding required")?;
    crate::component_campaign::validate_binding(binding, fixture, instance)?;
    let admission = definition["execution_admission"]
        .as_object_mut()
        .context("integrity_failed")?;
    ensure!(
        admission
            .get("component_campaign")
            .is_none_or(|existing| existing == binding),
        "component_campaign_conflict"
    );
    admission.insert("component_campaign".into(), binding.clone());
    Ok(())
}

/// Execute only the current binary's exact embedded recipe, never archived arbitrary data.
/// The caller must enforce identity, approval, budget reservation and attempt persistence.
pub fn execute(frozen: &Value) -> Result<Value> {
    ensure!(
        serde_json::to_vec(frozen)?.len() <= 256 * 1024,
        "research definition too large"
    );
    let question = frozen["question"]
        .as_str()
        .context("missing research question")?;
    let fixture = frozen["fixture"]
        .as_str()
        .context("missing research fixture")?;
    let budget = frozen["budget_units"]
        .as_u64()
        .context("missing research budget")?;
    let mut current = definition(question, fixture, budget)?;
    if research_portfolio_study::arm(fixture).is_some()
        || research_weighted_difference::grid_member(fixture).is_some()
        || research_component::arm(fixture).is_some()
    {
        let digest = frozen["execution_admission"]["study_instance_sha256"]
            .as_str()
            .context("study instance binding required")?;
        bind_study_instance(&mut current, digest)?;
    }
    if let Some(binding) = frozen["execution_admission"].get("component_campaign") {
        bind_component_campaign(&mut current, binding)?;
    }
    ensure!(
        *frozen == current,
        "frozen research definition drift or corruption"
    );
    let recipe = recipe(fixture)?;
    let bytes: Vec<_> = recipe
        .documents
        .iter()
        .map(|doc| doc.content.as_bytes())
        .collect();
    let receipt = if let Some(arm) = research_component::arm(fixture) {
        if let Some(binding) = current["execution_admission"].get("component_campaign") {
            research_component::evaluate_campaign(
                arm,
                binding["allocated_cpu_us"]
                    .as_u64()
                    .context("invalid CPU allocation")?,
                binding["allocated_wall_ns"]
                    .as_u64()
                    .context("invalid wall allocation")?,
            )?
        } else {
            research_component::evaluate(arm)?
        }
    } else if let Some(id) = order_audit::case_id(fixture) {
        order_audit::execute_case(id)?
    } else if let Some(id) = optimizer::case_id(fixture) {
        optimizer::evaluate(Some(id))?
    } else if let Some(arm) = research_portfolio_study::arm(fixture) {
        research_portfolio_study::evaluate(arm)?
    } else if let Some(member) = research_weighted_difference::grid(fixture) {
        research_weighted_difference::evaluate_grid(member)?
    } else if fixture == "weighted_difference_v1" {
        research_weighted_difference::evaluate()?
    } else if fixture == "portfolio_v1" {
        let rosters = bytes[1..4]
            .iter()
            .map(|bytes| bytes.to_vec())
            .collect::<Vec<_>>();
        asof::portfolio::evaluate(bytes[0], &rosters, bytes[4], bytes[5])?
    } else {
        asof::pit_ic::evaluate(bytes[0], bytes[1], bytes[2], bytes[3])?
    };
    ensure!(
        matches!(receipt["status"].as_str(), Some("computed" | "blocked"))
            && receipt["synthetic_only"] == true
            && receipt["research_validated"] == false
            && receipt["deployment_permitted"] == false,
        "unexpected calculator receipt"
    );
    if research_component::arm(fixture).is_some() {
        ensure!(
            receipt["runtime"] == current["environment"]["declared_versions"]
                && receipt["engine_commit"] == current["environment"]["qlib_commit"],
            "component runtime or source pin drift"
        );
    } else if receipt["status"] == "computed" && !uses_position_ledger(fixture) {
        let versions = &receipt["calculation"]["runtime"];
        ensure!(
            *versions == current["environment"]["declared_versions"],
            "actual worker runtime version drift"
        );
        ensure!(
            receipt["calculation"]["engine_commit"] == QLIB_COMMIT,
            "actual worker source pin drift"
        );
    }
    // Preserve the calculator receipt byte-for-byte at the Value level. The caller's
    // attempt manifest binds this receipt to the frozen definition and its preflight.
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dataset_catalog_agrees_with_each_compiled_recipe_without_returning_rows() {
        let catalog = dataset_catalog().unwrap();
        let mut derived = Vec::new();
        let entries = catalog["datasets"].as_array().unwrap();
        assert_eq!(entries.len(), FIXTURES.len());
        for (entry, fixture) in entries.iter().zip(FIXTURES) {
            assert_eq!(entry["fixture"], fixture);
            let inputs = fixture_inputs(fixture).unwrap();
            let documents = entry["documents"].as_array().unwrap();
            assert_eq!(
                documents.len(),
                inputs["documents"].as_array().unwrap().len()
            );
            for (metadata, original) in documents
                .iter()
                .zip(inputs["documents"].as_array().unwrap())
            {
                assert!(metadata.get("content").is_none());
                assert_eq!(metadata["slot"], original["slot"]);
                assert_eq!(
                    metadata["source_sha256"],
                    original["embedded_source_sha256"]
                );
                assert_eq!(metadata["fixture_document_sha256"], original["sha256"]);
                assert_eq!(metadata["fixture_document_bytes"], original["bytes"]);
                if metadata["materialization"] == "derived_in_memory" {
                    assert_ne!(
                        metadata["source_sha256"],
                        metadata["fixture_document_sha256"]
                    );
                    derived.push((fixture, metadata["slot"].as_str().unwrap()));
                }
            }
        }
        assert_eq!(
            derived,
            [("pit_ic_late_v1", "query"), ("pit_ic_late_v1", "scores")]
        );
        let weighted = entries
            .iter()
            .find(|entry| entry["fixture"] == "weighted_difference_v1")
            .unwrap();
        let generated: Vec<_> = weighted["documents"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|doc| doc["materialization"] == "embedded_generated_reference")
            .map(|doc| doc["slot"].as_str().unwrap())
            .collect();
        assert_eq!(generated, ["query", "scores", "formula", "lineage"]);
        for (fixture, member) in research_weighted_difference::GRID_MEMBERS {
            let entry = entries
                .iter()
                .find(|entry| entry["fixture"] == fixture)
                .unwrap();
            let generated: Vec<_> = entry["documents"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|doc| doc["materialization"] == "embedded_generated_reference")
                .map(|doc| doc["slot"].as_str().unwrap())
                .collect();
            assert_eq!(generated, ["query", "scores", "formula", "lineage"]);
            assert_eq!(entry["derivation"]["grid_member"], member);
        }
        for fixture in [
            "portfolio_study_baseline_v1",
            "portfolio_study_candidate_v1",
        ] {
            let entry = entries
                .iter()
                .find(|entry| entry["fixture"] == fixture)
                .unwrap();
            let references: Vec<_> = entry["documents"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|doc| doc["materialization"] == "embedded_generated_reference")
                .map(|doc| doc["slot"].as_str().unwrap())
                .collect();
            assert_eq!(
                references,
                ["query", "roster1", "roster2", "roster3", "scores", "quotes"]
            );
        }
    }

    #[test]
    fn archive_release_requires_identical_registered_originals() {
        let mut def = definition("Synthetic input release", "pit_ic_v1", 1).unwrap();
        check_audit_inputs(&def).unwrap();
        let doc = &mut def["inputs"]["documents"][1];
        let replacement = "unlicensed row with a new self-consistent digest";
        doc["content"] = json!(replacement);
        doc["sha256"] = json!(policy::hash(replacement.as_bytes()));
        doc["bytes"] = json!(replacement.len());
        def["inputs"]["sha256"] = json!(policy::digest(&def["inputs"]["documents"]));
        assert_eq!(
            check_audit_inputs(&def).unwrap_err().to_string(),
            "evidence_release_denied"
        );
        let mut unknown = definition("Scope", "portfolio_v1", 1).unwrap();
        unknown["fixture"] = json!("market_data");
        assert!(check_audit_inputs(&unknown).is_err());
    }

    #[test]
    fn weighted_recipe_freezes_generation_inputs_and_preserves_pit_receipt() {
        let frozen = definition("Fixed generated factor", "weighted_difference_v1", 1).unwrap();
        let documents = frozen["inputs"]["documents"].as_array().unwrap();
        let slots: Vec<_> = documents
            .iter()
            .map(|d| d["slot"].as_str().unwrap())
            .collect();
        assert_eq!(
            slots,
            [
                "query",
                "roster",
                "scores",
                "prices",
                "raw_signals",
                "base_query",
                "formula",
                "lineage"
            ]
        );
        let transform = &frozen["recipe"]["manifest"]["transformation"];
        assert_eq!(
            transform["parameters"],
            json!({"left_weight":1,"right_weight":1})
        );
        assert_eq!(transform["budget_units_per_attempt"], 1);
        assert_eq!(frozen["preflight"]["receipt"]["contract_status"], "blocked");
        check_audit_inputs(&frozen).unwrap();
        let receipt = execute(&frozen).unwrap();
        assert_eq!(receipt["scope"], "synthetic_pit_ic");
        assert_eq!(receipt["status"], "computed");
        assert!(receipt.get("generation").is_none());
        assert_eq!(receipt["calculation"]["runtime"], runtime_versions());
        for index in [0, 2, 4, 6, 7] {
            let mut changed = frozen.clone();
            let doc = &mut changed["inputs"]["documents"][index];
            let content = format!("{}\n", doc["content"].as_str().unwrap());
            doc["sha256"] = json!(policy::hash(content.as_bytes()));
            doc["bytes"] = json!(content.len());
            doc["content"] = json!(content);
            changed["inputs"]["sha256"] = json!(policy::digest(&changed["inputs"]["documents"]));
            assert!(execute(&changed).is_err());
            assert!(check_audit_inputs(&changed).is_err());
        }
        let mut changed = frozen;
        changed["recipe"]["manifest"]["transformation"]["parameters"]["left_weight"] = json!(2);
        assert!(execute(&changed).is_err());
    }

    #[test]
    fn frozen_manifest_round_trips_and_preserves_unknown_scientific_gates() {
        let definition = definition("Check the fixed PIT recipe", "pit_ic_v1", 2).unwrap();
        assert_eq!(
            definition,
            serde_json::from_slice::<Value>(&serde_json::to_vec(&definition).unwrap()).unwrap()
        );
        assert_eq!(
            definition["preflight"]["receipt"]["contract_status"],
            "blocked"
        );
        assert_eq!(definition["preflight"]["receipt"]["validated"], false);
        assert_eq!(definition["inputs"]["documents"][0]["content"], PIT_QUERY);
        assert_eq!(
            definition["inputs"]["documents"][2]["sha256"],
            policy::hash(PIT_SCORES.as_bytes())
        );
    }

    #[test]
    fn changed_or_corrupt_manifest_is_rejected_before_calculation() {
        let original = definition("Fixed recipe", "pit_ic_v1", 1).unwrap();
        for pointer in [
            "/inputs/documents/0/content",
            "/code/manifest/executable/sha256",
            "/environment/declared_versions/python",
            "/policy/sha256",
            "/preflight/receipt/contract_status",
            "/recipe/manifest/transformation",
        ] {
            let mut changed = original.clone();
            *changed.pointer_mut(pointer).unwrap() = json!("corrupt");
            assert!(execute(&changed).is_err(), "{pointer}");
        }
        let mut extra = original;
        extra["arbitrary_command"] = json!("not_allowed");
        assert!(execute(&extra).is_err());
        let mut changed_budget = definition("Fixed recipe", "pit_ic_v1", 1).unwrap();
        changed_budget["budget_units"] = json!(2);
        assert!(execute(&changed_budget).is_err());
    }

    #[test]
    fn embedded_late_recipe_blocks_without_calling_qlib() {
        let frozen = definition("Exercise late evidence", "pit_ic_late_v1", 1).unwrap();
        let receipt = execute(&frozen).unwrap();
        assert_eq!(receipt["status"], "blocked");
        assert_eq!(receipt["block"]["stage"], "score");
        assert_eq!(receipt["calculation"], Value::Null);
        assert_eq!(frozen["preflight"]["receipt"]["contract_status"], "blocked");
    }

    #[test]
    fn existing_pit_and_portfolio_calculators_produce_unchanged_results() {
        let frozen = definition("Fixed PIT calculation", "pit_ic_v1", 2).unwrap();
        let wrapped = execute(&frozen).unwrap();
        let direct = asof::pit_ic::evaluate(
            PIT_QUERY.as_bytes(),
            PIT_ROSTER.as_bytes(),
            PIT_SCORES.as_bytes(),
            PIT_PRICES.as_bytes(),
        )
        .unwrap();
        assert_eq!(wrapped, direct);
        assert_eq!(wrapped["calculation"]["runtime"], runtime_versions());
        assert_eq!(frozen["preflight"]["receipt"]["contract_status"], "blocked");
        let portfolio =
            execute(&definition("Fixed portfolio calculation", "portfolio_v1", 1).unwrap())
                .unwrap();
        assert_eq!(portfolio["status"], "computed");
        assert_eq!(portfolio["result"]["ending_cash_minor"], 2070);
        assert_eq!(portfolio["result"]["runtime"], Value::Null);
        let recipe = recipe("portfolio_v1").unwrap();
        let documents: Vec<_> = recipe
            .documents
            .iter()
            .map(|doc| doc.content.as_bytes())
            .collect();
        let rosters = documents[1..4]
            .iter()
            .map(|bytes| bytes.to_vec())
            .collect::<Vec<_>>();
        assert_eq!(
            portfolio,
            asof::portfolio::evaluate(documents[0], &rosters, documents[4], documents[5]).unwrap()
        );
    }

    #[test]
    fn only_bounded_questions_budgets_and_named_recipes_are_accepted() {
        for fixture in ["", "../pit_ic_v1", "native_agent"] {
            assert!(definition("q", fixture, 1).is_err());
        }
        for budget in [0, 11, u64::MAX] {
            assert!(definition("q", "pit_ic_v1", budget).is_err());
        }
        for question in [
            "".to_owned(),
            " ".to_owned(),
            "x\0y".to_owned(),
            "x".repeat(2001),
        ] {
            assert!(definition(&question, "pit_ic_v1", 1).is_err());
        }
    }
}
