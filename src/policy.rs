use anyhow::{bail, ensure, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub const ROLES: [(&str, &str); 6] = [
    ("researcher", "curate_fixture"),
    ("architect", "design_fixture"),
    ("reviewer", "audit_fixture"),
    ("implementer", "implement_fixture"),
    ("validator", "validate_fixture"),
    ("quant", "quantify_fixture"),
];
pub fn hash(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
pub fn canonical(value: &Value) -> String {
    serde_json::to_string(value).expect("JSON value serialization")
}
pub fn digest(value: &Value) -> String {
    hash(canonical(value).as_bytes())
}
pub fn policy_hash() -> String {
    digest(
        &json!({"version":2,"implementation":"rust-responsibility-v2","roles":ROLES,
        "mode":"synthetic","approval":"operator-capability","network":false,
        "formal_register":false,"model_calls":false}),
    )
}
pub fn operation(role: &str) -> Result<&'static str> {
    ROLES
        .iter()
        .find(|x| x.0 == role)
        .map(|x| x.1)
        .ok_or_else(|| anyhow::anyhow!("role not permitted"))
}
pub fn validate(role: &str, op: &str, payload: &Value) -> Result<()> {
    ensure!(operation(role)? == op, "operation not permitted");
    let object = payload
        .as_object()
        .ok_or_else(|| anyhow::anyhow!("object required"))?;
    ensure!(
        object.len() == 2 && payload["synthetic"] == true && object.contains_key("values"),
        "synthetic fixture only"
    );
    let values = payload["values"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("values required"))?;
    ensure!(
        !values.is_empty() && values.len() <= 1000,
        "fixture size out of bounds"
    );
    for value in values {
        match value.as_f64() {
            Some(n) if n.is_finite() && n.abs() <= 1e9 => {}
            _ => bail!("finite bounded numbers required"),
        }
    }
    Ok(())
}
pub fn text(value: &str) -> Result<()> {
    ensure!(
        !value.is_empty() && value.chars().count() <= 500,
        "text length out of bounds"
    );
    Ok(())
}
pub fn id() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}
pub fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("system clock")
        .as_secs_f64()
}
