use crate::{policy, PROVENANCE};
use anyhow::{ensure, Result};
use serde_json::{json, Value};
pub fn execute(job: &Value) -> Result<Value> {
    let role = job["role"].as_str().unwrap_or("");
    policy::validate(
        role,
        job["operation"].as_str().unwrap_or(""),
        &job["payload"],
    )?;
    let values: Vec<f64> = job["payload"]["values"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_f64().unwrap())
        .collect();
    let n = values.len();
    let result = match role {
        "researcher" => json!({"source":"generated_fixture","observations":n}),
        "architect" => json!({"flow":["fixture","approval","worker","checksum","checkpoint"]}),
        "reviewer" => json!({"scope":"synthetic_only","reviewed_count":n}),
        "implementer" => json!({"transformed":values.iter().map(|x|x*2.).collect::<Vec<_>>()}),
        "validator" => json!({"fixture_count":n,"all_finite":true}),
        "quant" => {
            let mean = values.iter().sum::<f64>() / n as f64;
            json!({"mean":mean,"population_variance":values.iter().map(|x|(x-mean).powi(2)).sum::<f64>()/n as f64})
        }
        _ => unreachable!(),
    };
    Ok(json!({"provenance":PROVENANCE,"synthetic":true,"role":role,"result":result}))
}
pub fn check(result: &Value, role: &str) -> Result<()> {
    ensure!(
        result["provenance"] == PROVENANCE
            && result["synthetic"] == true
            && result["role"] == role
            && result["result"].is_object(),
        "invalid worker result"
    );
    Ok(())
}
