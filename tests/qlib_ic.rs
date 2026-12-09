use alpha_lab::policy::hash;
use serde_json::Value;
use std::io::Write;
use std::process::{Command, Output, Stdio};
use tempfile::tempdir;

const EXAMPLE: &[u8] = include_bytes!("../examples/research/qlib/ic.synthetic.json");

fn run(input: &[u8]) -> Output {
    let directory = tempdir().unwrap();
    let state = directory.path().join("never-initialized");
    let mut child = Command::new(env!("CARGO_BIN_EXE_alpha-lab"))
        .args(["--state", state.to_str().unwrap(), "research-ic"])
        .current_dir(directory.path())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(!state.exists());
    output
}

#[test]
fn cli_calls_pinned_qlib_and_binds_panel_bytes() {
    let output = run(EXAMPLE);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let receipt: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(
        receipt["engine_commit"],
        "8a165037314818e6d6b93dc165841e5582063a74"
    );
    assert_eq!(receipt["input_sha256"], hash(EXAMPLE));
    assert_eq!(receipt["worker_sha256"].as_str().unwrap().len(), 64);
    assert_eq!(receipt["synthetic_only"], true);
    assert_eq!(receipt["research_validated"], false);
    assert_eq!(receipt["deployment_permitted"], false);
    assert_eq!(receipt["observation_count"], 6);
    let periods = receipt["periods"].as_array().unwrap();
    assert_eq!(periods.len(), 2);
    // For labels [0, 1, 4] and scores [1, 2, 3], Pearson r is sqrt(12/13).
    for (period, (ic, rank_ic)) in periods
        .iter()
        .zip([((12.0_f64 / 13.0).sqrt(), 1.), (-1., -1.)])
    {
        assert_eq!(period["sample_size"], 3);
        assert!((period["pearson_ic"].as_f64().unwrap() - ic).abs() < 1e-12);
        assert!((period["rank_ic"].as_f64().unwrap() - rank_ic).abs() < 1e-12);
    }
}

#[test]
fn unusable_panel_produces_no_receipt() {
    let mut panel: Value = serde_json::from_slice(EXAMPLE).unwrap();
    let first = &mut panel["observations"][0];
    first["score_available_utc_s"] = (first["decision_utc_s"].as_i64().unwrap() + 1).into();
    let output = run(&serde_json::to_vec(&panel).unwrap());
    assert_eq!(output.status.code(), Some(2));
    assert!(output.stdout.is_empty());
    assert!(serde_json::from_slice::<Value>(&output.stderr).unwrap()["error"].is_string());
}
