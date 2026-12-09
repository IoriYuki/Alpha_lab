use crate::store::Store;
use anyhow::{bail, Result};
use serde_json::{json, Value};
use std::path::Path;
pub fn handle(payload: &Value, state: &Path) -> Result<Value> {
    match payload["hook_event_name"].as_str() {
        Some("SessionStart") => Ok(
            json!({"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"RECONSTRUCTED_FROM_CHAT. Rust responsibility-role control plane. Codex main Agent is Orchestrator. Lab runtime remains synthetic: no runtime model turns, paid APIs, live research, formal Register writes or inherited test claims. Current-conversation development collaboration follows the user's separate authorization."}}),
        ),
        Some("Stop") => {
            if payload["stop_hook_active"] == true || !state.exists() {
                return Ok(json!({}));
            }
            let s = Store::open(state, false)?;
            s.verify_events()?;
            for t in s.status()?["tasks"].as_array().unwrap() {
                if t["status"] == "running" || t["status"] == "failed" {
                    return Ok(
                        json!({"decision":"block","reason":"Synthetic tasks running or failed; report or recover before completion."}),
                    );
                }
                if t["status"] == "succeeded" {
                    s.verify_artifact(t)?;
                }
            }
            Ok(json!({}))
        }
        _ => bail!("unsupported hook event"),
    }
}
