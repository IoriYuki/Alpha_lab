use alpha_lab::native::NativeLifecycle;
use serde_json::{json, Value};
fn main() -> anyhow::Result<()> {
    let mut requests = Vec::new();
    {
        let mut c = NativeLifecycle::new(|r: Value| {
            requests.push(r.clone());
            Ok(if r["method"] == "initialized" {
                None
            } else {
                Some(json!({"id":r["id"],"result":{"thread":{"id":"SYNTHETIC_PROTOCOL_FIXTURE"}}}))
            })
        });
        c.initialize()?;
        c.start("/tmp", false)?;
        c.start("/tmp", true)?;
        c.read("SYNTHETIC_PROTOCOL_FIXTURE")?;
        c.resume("SYNTHETIC_PROTOCOL_FIXTURE")?;
    }
    println!("{}", serde_json::to_string_pretty(&requests)?);
    Ok(())
}
