use anyhow::{ensure, Result};
use serde_json::{json, Value};
/// Protocol-only adapter. No network transport, model or resume implementation is supplied.
pub struct NativeLifecycle<F> {
    transport: F,
    sequence: u64,
    initialized: bool,
}
impl<F: FnMut(Value) -> Result<Option<Value>>> NativeLifecycle<F> {
    pub fn new(transport: F) -> Self {
        Self {
            transport,
            sequence: 0,
            initialized: false,
        }
    }
    pub fn request(&mut self, method: &str, params: Value) -> Result<Value> {
        ensure!(
            ["initialize", "thread/start", "thread/read", "thread/resume"].contains(&method),
            "native turns disabled"
        );
        ensure!(
            method == "initialize" || self.initialized,
            "initialize required"
        );
        self.sequence += 1;
        let r = (self.transport)(json!({"id":self.sequence,"method":method,"params":params}))?
            .ok_or_else(|| anyhow::anyhow!("missing response"))?;
        ensure!(
            r["id"] == self.sequence && r.get("error").is_none() && r.get("result").is_some(),
            "protocol correlation/error"
        );
        Ok(r["result"].clone())
    }
    pub fn initialize(&mut self) -> Result<Value> {
        let r = self.request(
            "initialize",
            json!({"clientInfo":{"name":"retail_alpha_lab_rust","version":"0.1.0"}}),
        )?;
        (self.transport)(json!({"method":"initialized","params":{}}))?;
        self.initialized = true;
        Ok(r)
    }
    pub fn start(&mut self, cwd: &str, ephemeral: bool) -> Result<Value> {
        self.request(
            "thread/start",
            json!({"cwd":cwd,"ephemeral":ephemeral,"sandbox":"read-only","approvalPolicy":"never"}),
        )
    }
    pub fn read(&mut self, id: &str) -> Result<Value> {
        self.request("thread/read", json!({"threadId":id,"includeTurns":true}))
    }
    pub fn resume(&mut self, id: &str) -> Result<Value> {
        self.request(
            "thread/resume",
            json!({"threadId":id,"sandbox":"read-only","approvalPolicy":"never"}),
        )
    }
}
