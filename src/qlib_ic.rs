//! Run the fixed Qlib statistic on a bounded, synthetic JSON panel.
pub(crate) use crate::fixed_python::MAX_INPUT_BYTES;
use crate::{policy, PROVENANCE};
use anyhow::{ensure, Result};
use serde_json::{json, Value};

pub(crate) const WORKER: &str = concat!(
    "\"\"\"\n",
    include_str!("../third_party/qlib/LICENSE"),
    "\"\"\"\n",
    include_str!("../workers/qlib_ic/calc_ic.py"),
    "\n",
    include_str!("../workers/qlib_ic/adapter.py")
);
pub(crate) const MAX_OBSERVATIONS: usize = 512;

pub fn evaluate(input: &[u8]) -> Result<Value> {
    finish(crate::fixed_python::run(WORKER, input)?, input)
}

pub(crate) fn evaluate_component(input: &[u8]) -> Result<Value> {
    finish(crate::fixed_python::run_component(WORKER, input)?, input)
}

pub(crate) fn evaluate_component_with_grant(
    input: &[u8],
    cpu_us: u64,
    wall_ns: u64,
) -> Result<Value> {
    finish(
        crate::fixed_python::run_component_with_grant(WORKER, input, cpu_us, wall_ns)?,
        input,
    )
}

fn finish(mut result: Value, input: &[u8]) -> Result<Value> {
    ensure!(
        result["engine"] == "qlib.calc_ic"
            && result["synthetic_only"] == true
            && result["deployment_permitted"] == false
            && result["research_validated"] == false,
        "unexpected Qlib receipt"
    );
    result["input_sha256"] = json!(policy::hash(input));
    result["worker_sha256"] = json!(policy::hash(WORKER.as_bytes()));
    result["provenance"] = json!(PROVENANCE);
    Ok(result)
}
