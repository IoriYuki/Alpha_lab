//! Source-qualified score identity, with a generating expression only when archived.
use crate::{policy, research_fixtures, research_weighted_difference};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const FACTOR_VERSION: &str = "source-qualified-input-field-v1";
const DATA_VERSION: &str = "verified-non-query-documents-v1";
const FORMULA_VERSION: &str = "weighted-raw-difference-v1";
const FORMULA_DATA_VERSION: &str = "weighted-difference-original-data-v1";
const STUDY_SLOTS: [&str; 8] = [
    "observations",
    "plan",
    "query",
    "quotes",
    "roster1",
    "roster2",
    "roster3",
    "scores",
];

pub(crate) fn fixed_expression_weights(fixture: &str) -> Option<(i64, i64)> {
    if fixture == "weighted_difference_v1" {
        Some((1, 1))
    } else {
        research_weighted_difference::grid(fixture).map(|member| member.weights())
    }
}

fn name(value: &Value) -> Result<&str> {
    let text = value.as_str().context("integrity_failed")?;
    ensure!(
        !text.is_empty()
            && text.len() <= 120
            && text
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b)),
        "integrity_failed"
    );
    Ok(text)
}
fn checked_documents(definition: &Value) -> Result<BTreeMap<String, (&str, &str)>> {
    let documents = definition["inputs"]["documents"]
        .as_array()
        .context("integrity_failed")?;
    ensure!(
        (4..=8).contains(&documents.len())
            && definition["inputs"]["sha256"] == policy::digest(&json!(documents)),
        "integrity_failed"
    );
    let mut indexed = BTreeMap::new();
    for document in documents {
        let slot = name(&document["slot"])?;
        let content = document["content"].as_str().context("integrity_failed")?;
        let sha = document["sha256"].as_str().context("integrity_failed")?;
        ensure!(
            document["encoding"] == "utf-8"
                && document["bytes"].as_u64() == Some(content.len() as u64)
                && content.len() <= 256 * 1024
                && sha == policy::hash(content.as_bytes())
                && indexed.insert(slot.to_owned(), (content, sha)).is_none(),
            "integrity_failed"
        );
    }
    Ok(indexed)
}

fn from_checked_inputs(definition: &Value) -> Result<Value> {
    let documents = checked_documents(definition)?;
    let (query_raw, _) = documents.get("query").context("integrity_failed")?;
    let (scores_raw, scores_sha) = documents.get("scores").context("integrity_failed")?;
    let query: Value =
        serde_json::from_str(query_raw).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    let scores: Value =
        serde_json::from_str(scores_raw).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
    let source = name(&query["score_source_id"])?;
    let field = name(&query["score_field"])?;
    let fixture = name(&definition["fixture"])?;
    ensure!(
        research_fixtures::FIXTURES.contains(&fixture),
        "integrity_failed"
    );
    let mode = if research_fixtures::is_portfolio(fixture) {
        "synthetic_portfolio_replay"
    } else {
        "synthetic_pit_ic"
    };
    ensure!(
        query["schema_version"] == 1
            && query["mode"] == mode
            && query["score_snapshot_sha256"] == *scores_sha
            && scores["schema_version"] == 1
            && scores["mode"] == "synthetic_asof"
            && scores["source_id"] == source,
        "integrity_failed"
    );
    let records = scores["records"].as_array().context("integrity_failed")?;
    ensure!((1..=1000).contains(&records.len()), "integrity_failed");
    let study_field = match fixture {
        "portfolio_study_baseline_v1" => Some(("baseline_score", "baseline")),
        "portfolio_study_candidate_v1" => Some(("candidate_score", "baseline_plus_fixed_overlay")),
        _ => None,
    };
    if let Some((plan_field, expected_field)) = study_field {
        ensure!(
            field == expected_field
                && source == "SYNTHETIC_PORTFOLIO_STUDY_SCORES"
                && documents.keys().map(String::as_str).eq(STUDY_SLOTS),
            "integrity_failed"
        );
        let (plan_raw, _) = documents.get("plan").context("integrity_failed")?;
        let (_, observations_sha) = documents.get("observations").context("integrity_failed")?;
        let plan: Value =
            serde_json::from_str(plan_raw).map_err(|_| anyhow::anyhow!("integrity_failed"))?;
        let fields = records
            .iter()
            .map(|record| name(&record["key"]["field"]))
            .collect::<Result<BTreeSet<_>>>()?;
        ensure!(
            plan["schema_version"] == 1
                && plan["mode"] == "synthetic_portfolio_marginal_study"
                && plan["observations_sha256"] == *observations_sha
                && plan["selection"][plan_field] == field
                && fields
                    == BTreeSet::from([
                        "baseline",
                        "candidate_overlay",
                        "baseline_plus_fixed_overlay"
                    ]),
            "integrity_failed"
        );
    } else {
        ensure!(
            records.iter().all(|row| row["key"]["field"] == field),
            "integrity_failed"
        );
    }
    if let Some((left_weight, right_weight)) = fixed_expression_weights(fixture) {
        let formula: Value =
            serde_json::from_str(documents.get("formula").context("integrity_failed")?.0)?;
        let raw: Value =
            serde_json::from_str(documents.get("raw_signals").context("integrity_failed")?.0)?;
        let raw_source = "SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE";
        let ast = json!({"op":"subtract",
            "left":{"op":"multiply","parameter":"left_weight","input":{"op":"input_field","source_id":raw_source,"field":"raw_a"}},
            "right":{"op":"multiply","parameter":"right_weight","input":{"op":"input_field","source_id":raw_source,"field":"raw_b"}}});
        let parameters = json!({"left_weight":left_weight,"right_weight":right_weight});
        let factor_sha =
            policy::digest(&json!({"version":FORMULA_VERSION,"ast":ast,"parameters":parameters}));
        ensure!(
            formula
                == json!({"version":FORMULA_VERSION,"ast":ast,"parameters":parameters,
            "ast_sha256":policy::digest(&ast),"parameters_sha256":policy::digest(&parameters),"factor_sha256":factor_sha})
                && source == format!("SYNTHETIC_FACTOR_RECIPE_SCORE_{factor_sha}")
                && field == "generated_weighted_difference"
                && raw["schema_version"] == 1
                && raw["mode"] == "synthetic_asof"
                && raw["source_id"] == raw_source,
            "integrity_failed"
        );
        let data_documents = documents
            .iter()
            .filter(|(slot, _)| ["prices", "raw_signals", "roster"].contains(&slot.as_str()))
            .map(|(slot, (_, sha))| json!({"slot":slot,"sha256":sha}))
            .collect::<Vec<_>>();
        ensure!(data_documents.len() == 3, "integrity_failed");
        let data_sha =
            policy::digest(&json!({"version":FORMULA_DATA_VERSION,"documents":data_documents}));
        return Ok(
            json!({"schema_version":1,"scope":"synthetic_input_factor_identity","canonicalization_version":FORMULA_VERSION,
            "factor_sha256":factor_sha,"factor_ast":ast,"parameters":parameters,"matching_level":"source_qualified_formula_and_parameters","formula_status":"known_fixed_expression",
            "data_version":{"version":FORMULA_DATA_VERSION,"sha256":data_sha,"documents":data_documents},"score_snapshot_sha256":scores_sha,
            "fingerprint_basis":{
                "factor_sha256":"SHA-256 of canonical JSON {version, ast, parameters}: the archived source-qualified fixed generating expression and its integer weights.",
                "data_version_sha256":"SHA-256 of canonical JSON {version, documents}: exact original prices, raw_signals and roster byte hashes sorted by slot; query, formula and generated artifacts are excluded.",
                "score_snapshot_sha256":"SHA-256 of exact generated scores UTF-8 bytes; this is a synthetic derived artifact, not proof of historical market publication."},
            "synthetic_only":true,"research_validated":false,"deployment_permitted":false}),
        );
    }
    let ast = json!({"op":"input_field","source_id":source,"field":field});
    let factor_sha = policy::digest(&json!({"version":FACTOR_VERSION,"ast":ast}));
    // BTreeMap fixes lexical slot order. The arm-specific query is excluded; shared
    // study plan and observation originals remain part of the study data version.
    let data_documents = documents
        .iter()
        .filter(|(slot, _)| slot.as_str() != "query")
        .map(|(slot, (_, sha))| json!({"slot":slot,"sha256":sha}))
        .collect::<Vec<_>>();
    let data_sha = policy::digest(&json!({"version":DATA_VERSION,"documents":data_documents}));
    let (factor_basis, data_basis) = if study_field.is_some() {
        (
            "SHA-256 of canonical JSON {version, ast}: the selected source-qualified study score field. See the pinned plan and observations for the declared synthetic rule; this identity does not verify an upstream formula.",
            "SHA-256 of canonical JSON {version, documents}: exact study plan, observations, and shared score, quote and roster bytes sorted by slot; the arm query is excluded.",
        )
    } else {
        (
            "SHA-256 of canonical JSON {version, ast}: a source-qualified stored input field, not its unknown generating economic formula.",
            "SHA-256 of canonical JSON {version, documents}: exact non-query original byte hashes, sorted by slot; query/protocol choices are excluded.",
        )
    };
    Ok(
        json!({"schema_version":1,"scope":"synthetic_input_factor_identity","canonicalization_version":FACTOR_VERSION,
        "factor_sha256":factor_sha,"factor_ast":ast,"matching_level":"source_qualified_score_input","formula_status":"upstream_generation_unknown",
        "data_version":{"version":DATA_VERSION,"sha256":data_sha,"documents":data_documents},
        "score_snapshot_sha256":scores_sha,
        "fingerprint_basis":{
            "factor_sha256":factor_basis,
            "data_version_sha256":data_basis,
            "score_snapshot_sha256":"SHA-256 of the exact archived scores UTF-8 bytes; availability clocks and all score records participate."},
        "synthetic_only":true,"research_validated":false,"deployment_permitted":false}),
    )
}

/// Only the already authorized, byte-exact synthetic originals can acquire an identity.
/// Question, budget, run/attempt ids and human naming are not factor or data identifiers.
pub(crate) fn identity(definition: &Value) -> Result<Value> {
    research_fixtures::check_audit_inputs(definition)?;
    from_checked_inputs(definition)
}

/// Inspect a future allowlisted fixture using only bundled input bytes. This does
/// not build a run definition, read /proc/self/exe, start a worker, or open state.
pub(crate) fn for_fixture(fixture: &str) -> Result<Value> {
    let inputs =
        research_fixtures::fixture_inputs(fixture).map_err(|_| anyhow::anyhow!("invalid_input"))?;
    from_checked_inputs(&json!({"fixture":fixture,"inputs":inputs}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grid_formulas_bind_their_exact_weights_on_one_shared_data_version() {
        let standalone = for_fixture("weighted_difference_v1").unwrap();
        let w11 = for_fixture("factor_grid_11_v1").unwrap();
        let w22 = for_fixture("factor_grid_22_v1").unwrap();
        let w12 = for_fixture("factor_grid_12_v1").unwrap();
        assert_eq!(w11, standalone);
        let alternatives = [
            ("factor_grid_11_v1", (1, 1), &w11),
            ("factor_grid_22_v1", (2, 2), &w22),
            ("factor_grid_12_v1", (1, 2), &w12),
        ];
        for (fixture, (left_weight, right_weight), identity) in alternatives {
            assert_eq!(identity["formula_status"], "known_fixed_expression");
            assert_eq!(
                identity["parameters"],
                json!({"left_weight":left_weight,"right_weight":right_weight})
            );
            assert_eq!(identity["data_version"], standalone["data_version"]);
            assert_eq!(
                identity["factor_sha256"],
                policy::digest(&json!({"version":FORMULA_VERSION,
                    "ast":identity["factor_ast"],"parameters":identity["parameters"]}))
            );
            assert_eq!(super::identity(&definition(fixture)).unwrap(), *identity);
        }
        assert_ne!(w11["factor_sha256"], w22["factor_sha256"]);
        assert_ne!(w11["factor_sha256"], w12["factor_sha256"]);
        assert_ne!(w22["factor_sha256"], w12["factor_sha256"]);

        let mut swapped = definition("factor_grid_11_v1");
        swapped["fixture"] = json!("factor_grid_22_v1");
        assert!(from_checked_inputs(&swapped).is_err());
        assert!(super::identity(&swapped).is_err());
    }

    #[test]
    fn study_arms_distinguish_score_fields_with_all_shared_originals_bound() {
        let baseline = for_fixture("portfolio_study_baseline_v1").unwrap();
        let candidate = for_fixture("portfolio_study_candidate_v1").unwrap();
        assert_ne!(baseline["factor_sha256"], candidate["factor_sha256"]);
        assert_eq!(baseline["data_version"], candidate["data_version"]);
        assert_eq!(
            baseline["score_snapshot_sha256"],
            candidate["score_snapshot_sha256"]
        );
        for (fixture, field, identity) in [
            ("portfolio_study_baseline_v1", "baseline", baseline),
            (
                "portfolio_study_candidate_v1",
                "baseline_plus_fixed_overlay",
                candidate,
            ),
        ] {
            assert_eq!(
                identity["factor_ast"],
                json!({"op":"input_field","source_id":"SYNTHETIC_PORTFOLIO_STUDY_SCORES","field":field})
            );
            assert_eq!(identity["formula_status"], "upstream_generation_unknown");
            assert_eq!(identity["matching_level"], "source_qualified_score_input");
            assert!(identity.get("parameters").is_none());
            let mut frozen = definition(fixture);
            assert_eq!(super::identity(&frozen).unwrap(), identity);
            let documents = checked_documents(&frozen).unwrap();
            let want = STUDY_SLOTS
                .iter()
                .filter(|slot| **slot != "query")
                .map(|slot| json!({"slot":slot,"sha256":documents[*slot].1}))
                .collect::<Vec<_>>();
            assert_eq!(identity["data_version"]["documents"], json!(want));
            assert_eq!(
                identity["data_version"]["sha256"],
                policy::digest(&json!({"version":DATA_VERSION,"documents":want}))
            );
            let plan = documents["plan"].0.to_owned() + "\n";
            replace_document(&mut frozen, "plan", plan);
            assert_ne!(
                from_checked_inputs(&frozen).unwrap()["data_version"]["sha256"],
                identity["data_version"]["sha256"]
            );
            assert!(super::identity(&frozen).is_err());
        }
        let mut swapped = definition("portfolio_study_baseline_v1");
        let mut query = document(&swapped, "query");
        query["score_field"] = json!("baseline_plus_fixed_overlay");
        replace_document(&mut swapped, "query", policy::canonical(&query));
        assert!(from_checked_inputs(&swapped).is_err());
    }

    #[test]
    fn weighted_expression_identity_binds_parameters_and_only_original_data() {
        let identity = for_fixture("weighted_difference_v1").unwrap();
        assert_eq!(identity["formula_status"], "known_fixed_expression");
        assert_eq!(
            identity["matching_level"],
            "source_qualified_formula_and_parameters"
        );
        assert_eq!(
            identity["parameters"],
            json!({"left_weight":1,"right_weight":1})
        );
        assert_eq!(identity["factor_ast"]["left"]["input"]["field"], "raw_a");
        assert_eq!(identity["factor_ast"]["right"]["input"]["field"], "raw_b");
        assert_eq!(
            identity["factor_sha256"],
            "e0c6a8a305667825036b393d3761ccf16b00c0fd9fce08578c81aacaea9153eb"
        );
        assert_eq!(
            identity["factor_sha256"],
            policy::digest(
                &json!({"version":FORMULA_VERSION,"ast":identity["factor_ast"],"parameters":identity["parameters"]})
            )
        );
        let documents = identity["data_version"]["documents"].as_array().unwrap();
        assert_eq!(
            documents
                .iter()
                .map(|d| d["slot"].as_str().unwrap())
                .collect::<Vec<_>>(),
            vec!["prices", "raw_signals", "roster"]
        );
        assert_eq!(
            identity["data_version"]["sha256"],
            policy::digest(&json!({"version":FORMULA_DATA_VERSION,"documents":documents}))
        );
        let mut frozen = definition("weighted_difference_v1");
        assert_eq!(super::identity(&frozen).unwrap(), identity);
        let mut formula = document(&frozen, "formula");
        formula["parameters"]["left_weight"] = json!(2);
        replace_document(&mut frozen, "formula", policy::canonical(&formula));
        assert!(super::identity(&frozen).is_err());
        assert!(from_checked_inputs(&frozen).is_err());
        for fixture in ["pit_ic_v1", "pit_ic_late_v1", "portfolio_v1"] {
            let old = for_fixture(fixture).unwrap();
            assert_eq!(old["canonicalization_version"], FACTOR_VERSION);
            assert_eq!(old["formula_status"], "upstream_generation_unknown");
            assert!(old.get("parameters").is_none());
            assert_ne!(old["factor_sha256"], identity["factor_sha256"]);
        }
    }
    fn definition(fixture: &str) -> Value {
        json!({"schema_version":1,"scope":"synthetic_research_recipe","provenance":crate::PROVENANCE,
            "fixture":fixture,"inputs":research_fixtures::fixture_inputs(fixture).unwrap(),
            "synthetic_only":true,"research_validated":false,"deployment_permitted":false})
    }
    fn replace_document(def: &mut Value, slot: &str, content: String) {
        let doc = def["inputs"]["documents"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|d| d["slot"] == slot)
            .unwrap();
        doc["bytes"] = json!(content.len());
        doc["sha256"] = json!(policy::hash(content.as_bytes()));
        doc["content"] = json!(content);
        def["inputs"]["sha256"] = json!(policy::digest(&def["inputs"]["documents"]));
    }
    fn document(def: &Value, slot: &str) -> Value {
        let doc = def["inputs"]["documents"]
            .as_array()
            .unwrap()
            .iter()
            .find(|d| d["slot"] == slot)
            .unwrap();
        serde_json::from_str(doc["content"].as_str().unwrap()).unwrap()
    }
    #[test]
    fn same_input_factor_new_data_and_different_source_are_distinct() {
        let base = for_fixture("pit_ic_v1").unwrap();
        let late = for_fixture("pit_ic_late_v1").unwrap();
        let portfolio = for_fixture("portfolio_v1").unwrap();
        assert_eq!(base["factor_sha256"], late["factor_sha256"]);
        assert_eq!(base["factor_ast"], late["factor_ast"]);
        assert_ne!(
            base["data_version"]["sha256"],
            late["data_version"]["sha256"]
        );
        assert_ne!(base["score_snapshot_sha256"], late["score_snapshot_sha256"]);
        assert_eq!(
            base["factor_ast"]["field"],
            portfolio["factor_ast"]["field"]
        );
        assert_ne!(
            base["factor_ast"]["source_id"],
            portfolio["factor_ast"]["source_id"]
        );
        assert_ne!(base["factor_sha256"], portfolio["factor_sha256"]);
        assert_eq!(base["formula_status"], "upstream_generation_unknown");
        assert_eq!(base["research_validated"], false);
        assert_eq!(base["deployment_permitted"], false);
    }
    #[test]
    fn human_metadata_budget_and_runtime_identity_do_not_change_fingerprints() {
        let mut first = definition("pit_ic_v1");
        first["question"] = json!("Momentum question");
        first["budget_units"] = json!(1);
        first["name"] = json!("Name A");
        first["run_id"] = json!("old");
        let mut renamed = first.clone();
        renamed["question"] = json!("完全不同的名称");
        renamed["budget_units"] = json!(10);
        renamed["name"] = json!("Renamed");
        renamed["run_id"] = json!("new");
        renamed["code"] = json!({"executable_sha256":"not_part_of_factor_identity"});
        assert_eq!(identity(&first).unwrap(), identity(&renamed).unwrap());
        let full =
            research_fixtures::definition("A real frozen definition", "pit_ic_v1", 2).unwrap();
        assert_eq!(identity(&full).unwrap(), for_fixture("pit_ic_v1").unwrap());
    }
    #[test]
    fn hashes_have_explicit_versioned_payloads_and_sorted_nonquery_data() {
        let result = for_fixture("portfolio_v1").unwrap();
        assert_eq!(
            result["factor_sha256"],
            policy::digest(&json!({"version":FACTOR_VERSION,"ast":result["factor_ast"]}))
        );
        assert_eq!(
            result["data_version"]["sha256"],
            policy::digest(
                &json!({"version":DATA_VERSION,"documents":result["data_version"]["documents"]})
            )
        );
        let slots = result["data_version"]["documents"]
            .as_array()
            .unwrap()
            .iter()
            .map(|d| d["slot"].as_str().unwrap())
            .collect::<Vec<_>>();
        assert_eq!(
            slots,
            vec!["quotes", "roster1", "roster2", "roster3", "scores"]
        );
        assert!(!slots.contains(&"query"));
        let mut def = definition("portfolio_v1");
        def["inputs"]["documents"].as_array_mut().unwrap().reverse();
        def["inputs"]["sha256"] = json!(policy::digest(&def["inputs"]["documents"]));
        // Public identity requires byte-exact allowlisted descriptors; the core
        // sorted data projection remains independent of enumeration order.
        assert!(identity(&def).is_err());
        assert_eq!(from_checked_inputs(&def).unwrap(), result);
    }
    #[test]
    fn score_source_field_and_digest_bindings_are_checked_independently() {
        for (key, value) in [
            ("score_source_id", "OTHER_SOURCE"),
            ("score_field", "other_field"),
            ("score_snapshot_sha256", "bad_digest"),
        ] {
            let mut def = definition("pit_ic_v1");
            let mut query = document(&def, "query");
            query[key] = json!(value);
            replace_document(&mut def, "query", policy::canonical(&query));
            assert!(from_checked_inputs(&def).is_err(), "{key}");
            assert_eq!(
                identity(&def).unwrap_err().to_string(),
                "evidence_release_denied"
            );
        }
        let mut def = definition("pit_ic_v1");
        let mut scores = document(&def, "scores");
        scores["records"][0]["key"]["field"] = json!("other_field");
        replace_document(&mut def, "scores", policy::canonical(&scores));
        let mut query = document(&def, "query");
        query["score_snapshot_sha256"] = json!(policy::hash(policy::canonical(&scores).as_bytes()));
        replace_document(&mut def, "query", policy::canonical(&query));
        assert!(from_checked_inputs(&def).is_err());
        assert!(identity(&def).is_err());
    }
    #[test]
    fn query_protocol_is_not_the_data_version_but_unknown_originals_are_denied() {
        let def = definition("pit_ic_v1");
        let original = identity(&def).unwrap();
        let mut changed = def.clone();
        let mut query = document(&changed, "query");
        query["decision_utc_s"] = json!(301);
        replace_document(&mut changed, "query", policy::canonical(&query));
        assert_eq!(from_checked_inputs(&changed).unwrap(), original);
        assert!(identity(&changed).is_err());
        let mut unknown = def.clone();
        unknown["fixture"] = json!("unlicensed_external_data");
        assert_eq!(
            identity(&unknown).unwrap_err().to_string(),
            "evidence_release_denied"
        );
        assert_eq!(
            for_fixture("unknown").unwrap_err().to_string(),
            "invalid_input"
        );
        let mut unmarked = def;
        unmarked["synthetic_only"] = json!(false);
        assert!(identity(&unmarked).is_err());
    }
}
