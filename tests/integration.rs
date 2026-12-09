use alpha_lab::{hooks, native::NativeLifecycle, store::Store};
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpStream,
    path::Path,
    process::{Child, Command, Stdio},
    time::Duration,
};
use tempfile::TempDir;
const BIN: &str = env!("CARGO_BIN_EXE_alpha-lab");

#[test]
fn research_cli_is_pure_and_rejects_oversized_input() {
    let dir = TempDir::new().unwrap();
    let state = dir.path().join("never-opened");
    for (bytes, expected_success) in [
        (
            include_bytes!("../examples/research/draft.synthetic.json").to_vec(),
            true,
        ),
        (b"{\"validated\":true}".to_vec(), false),
        (vec![b' '; 65_537], false),
    ] {
        let mut child = Command::new(BIN)
            .arg("--state")
            .arg(&state)
            .arg("research-evaluate")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(&bytes).unwrap();
        let output = child.wait_with_output().unwrap();
        assert_eq!(output.status.success(), expected_success);
        if expected_success {
            let value: Value = serde_json::from_slice(&output.stdout).unwrap();
            assert_eq!(value["status"], "data_blocked");
            assert_eq!(value["deployment_permitted"], false);
        }
        assert!(!state.exists());
    }
}
fn cli(root: &Path, args: &[&str]) -> Value {
    let o = Command::new(BIN)
        .arg("--state")
        .arg(root)
        .args(args)
        .output()
        .unwrap();
    assert!(o.status.success(), "{}", String::from_utf8_lossy(&o.stderr));
    serde_json::from_slice(&o.stdout).unwrap()
}
struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[test]
fn six_real_workers_demo_repeat_and_persistent_history() {
    let dir = TempDir::new().unwrap();
    let root = dir.path().join("state");
    let first = cli(&root, &["demo"]);
    let before = cli(&root, &["status"]);
    assert_eq!(first["model_calls"], 0);
    assert_eq!(before["workers"].as_array().unwrap().len(), 6);
    let repeat = cli(&root, &["demo"]);
    let after = cli(&root, &["status"]);
    assert_eq!(first["thread"], repeat["thread"]);
    assert_eq!(before, after);
    for task in after["tasks"].as_array().unwrap() {
        assert_eq!(task["status"], "succeeded");
        assert_eq!(task["attempt"], 1);
    }
    assert_eq!(
        cli(&root, &["history", first["thread"].as_str().unwrap()])
            .as_array()
            .unwrap()
            .len(),
        7
    );
    cli(
        &root,
        &["verify-checkpoint", first["checkpoint"].as_str().unwrap()],
    );
    let snapshot = cli(&root, &["site-export"]);
    assert_eq!(snapshot["schema_version"], 2);
    let tasks = snapshot["tasks"].as_array().unwrap();
    let mut roles: Vec<&str> = tasks
        .iter()
        .map(|task| task["role"].as_str().unwrap())
        .collect();
    roles.sort();
    assert_eq!(
        roles,
        [
            "architect",
            "implementer",
            "quant",
            "researcher",
            "reviewer",
            "validator"
        ]
    );
    for task in tasks {
        assert_eq!(task["role"], task["result"]["role"]);
    }
}

#[test]
fn cli_default_and_removed_development_aliases() {
    let help = Command::new(BIN).arg("--help").output().unwrap();
    assert!(help.status.success());
    let help = String::from_utf8(help.stdout).unwrap();
    assert!(help.contains(".ral/rust-responsibility-v2"));
    assert!(!help.contains(".ral/rust-synthetic"));
    let dir = TempDir::new().unwrap();
    let root = dir.path().join("state");
    cli(&root, &["init"]);
    let thread = cli(&root, &["thread", "role-rejection"]);
    for role in ["sol", "astra", "terra"] {
        let output = Command::new(BIN)
            .arg("--state")
            .arg(&root)
            .args([
                "submit",
                thread["thread"].as_str().unwrap(),
                role,
                role,
                "--values",
                "[1,2,3,4]",
            ])
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(2));
    }
    assert!(cli(&root, &["status"])["tasks"]
        .as_array()
        .unwrap()
        .is_empty());
}
#[test]
fn hooks_cli_and_integrity_without_native_dispatch() {
    let dir = TempDir::new().unwrap();
    let root = dir.path().join("state");
    assert!(
        hooks::handle(&json!({"hook_event_name":"SessionStart"}), &root)
            .unwrap()
            .to_string()
            .contains("RECONSTRUCTED_FROM_CHAT")
    );
    assert_eq!(
        hooks::handle(&json!({"hook_event_name":"Stop"}), &root).unwrap(),
        json!({})
    );
    cli(&root, &["demo"]);
    let s = Store::open(&root, false).unwrap();
    s.db.execute("UPDATE tasks SET status='failed'", [])
        .unwrap();
    assert_eq!(
        hooks::handle(&json!({"hook_event_name":"Stop"}), &root).unwrap()["decision"],
        "block"
    );
    assert_eq!(
        hooks::handle(
            &json!({"hook_event_name":"Stop","stop_hook_active":true}),
            &root
        )
        .unwrap(),
        json!({})
    );
    s.db.execute("UPDATE events SET body='{}' WHERE seq=1", [])
        .unwrap();
    assert!(hooks::handle(&json!({"hook_event_name":"Stop"}), &root).is_err());
    let mut child = Command::new(BIN)
        .arg("hook")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(b"sensitive-invalid-input")
        .unwrap();
    let o = child.wait_with_output().unwrap();
    assert_eq!(o.status.code(), Some(2));
    assert!(!String::from_utf8_lossy(&o.stderr).contains("sensitive-invalid-input"));
}
#[test]
fn native_adapter_is_protocol_only() {
    let mut requests = Vec::new();
    {
        let mut client = NativeLifecycle::new(|r: Value| {
            requests.push(r.clone());
            Ok(if r["method"] == "initialized" {
                None
            } else {
                Some(json!({"id":r["id"],"result":{"thread":{"id":"SYNTHETIC_PROTOCOL_FIXTURE"}}}))
            })
        });
        assert!(client.read("uninitialized").is_err());
        client.initialize().unwrap();
        client.start("/tmp", false).unwrap();
        client.start("/tmp", true).unwrap();
        client.read("SYNTHETIC_PROTOCOL_FIXTURE").unwrap();
        client.resume("SYNTHETIC_PROTOCOL_FIXTURE").unwrap();
        assert!(client.request("turn/start", json!({})).is_err());
    }
    assert_eq!(requests.len(), 6);
    assert_eq!(requests[1]["method"], "initialized");
    assert_eq!(requests[3]["params"]["ephemeral"], true);
}
#[test]
fn native_errors_and_correlation_rejected() {
    for response in [
        json!({"id":99,"result":{}}),
        json!({"id":1,"error":{"code":-1}}),
        json!({"id":1}),
    ] {
        let mut client = NativeLifecycle::new(move |_| Ok(Some(response.clone())));
        assert!(client.initialize().is_err());
    }
}

fn request(address: &str, method: &str, path: &str, headers: &str) -> (u16, String) {
    let mut stream = TcpStream::connect(address).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    write!(
        stream,
        "{method} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n{headers}\r\n"
    )
    .unwrap();
    let mut body = String::new();
    stream.read_to_string(&mut body).unwrap();
    let status = body.split_whitespace().nth(1).unwrap().parse().unwrap();
    (status, body)
}
#[test]
fn actual_http_bridge_auth_origin_writes_and_integrity() {
    let dir = TempDir::new().unwrap();
    let root = dir.path().join("state");
    cli(&root, &["demo"]);
    let mut process = Process(
        Command::new(BIN)
            .arg("--state")
            .arg(&root)
            .args(["bridge", "--port", "0"])
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap(),
    );
    let stdout = process.0.stdout.take().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut line = String::new();
        BufReader::new(stdout).read_line(&mut line).unwrap();
        let _ = tx.send(line);
    });
    let info: Value =
        serde_json::from_str(&rx.recv_timeout(Duration::from_secs(5)).unwrap()).unwrap();
    let addr = info["listening"].as_str().unwrap();
    assert!(addr.starts_with("127.0.0.1:"));
    let s = Store::open(&root, false).unwrap();
    let token = s.reader_key().unwrap();
    let key = String::from_utf8(s.read_file("operator.key").unwrap()).unwrap();
    let auth = format!("Authorization: Bearer {token}\r\n");
    assert_eq!(request(addr, "GET", "/v1/snapshot", "").0, 401);
    assert_eq!(request(addr, "GET", "/v1/health", "").0, 401);
    assert_eq!(
        request(
            addr,
            "GET",
            "/v1/snapshot",
            &format!("Authorization: Bearer {key}\r\n")
        )
        .0,
        401
    );
    assert_eq!(
        request(addr, "GET", "/v1/snapshot", &format!("{auth}{auth}")).0,
        401
    );
    let (status, response) = request(addr, "GET", "/v1/snapshot", &auth);
    assert_eq!(status, 200);
    assert!(!response.contains(&token));
    assert!(!response.contains(&key));
    assert!(response.contains("local_synthetic"));
    let snapshot: Value = serde_json::from_str(response.split_once("\r\n\r\n").unwrap().1).unwrap();
    assert_eq!(snapshot["schema_version"], 2);
    let (status, health) = request(addr, "GET", "/v1/health", &auth);
    assert_eq!(status, 200);
    let health: Value = serde_json::from_str(health.split_once("\r\n\r\n").unwrap().1).unwrap();
    assert_eq!(health["schema_version"], 2);
    let before = s.status().unwrap();
    for method in ["POST", "PUT", "PATCH", "DELETE"] {
        assert_eq!(request(addr, method, "/v1/snapshot", &auth).0, 405);
    }
    for path in ["/operator.key", "/../state.sqlite3", "/v1/snapshot?token=x"] {
        assert_eq!(request(addr, "GET", path, &auth).0, 404);
    }
    assert_eq!(
        request(
            addr,
            "GET",
            "/v1/snapshot",
            &format!("{auth}Origin: null\r\n")
        )
        .0,
        403
    );
    let origin = format!("Origin: {}\r\n", alpha_lab::bridge::SITE_ORIGIN);
    assert_eq!(request(addr,"OPTIONS","/v1/snapshot",&format!("{origin}Access-Control-Request-Method: GET\r\nAccess-Control-Request-Headers: Authorization\r\n")).0,200);
    assert_eq!(
        request(
            addr,
            "OPTIONS",
            "/v1/snapshot",
            &format!("{origin}Access-Control-Request-Method: POST\r\n")
        )
        .0,
        403
    );
    assert_eq!(s.status().unwrap(), before);
    let task = &before["tasks"][0];
    std::fs::write(s.path(task["artifact"].as_str().unwrap()).unwrap(), b"{}").unwrap();
    assert_eq!(request(addr, "GET", "/v1/snapshot", &auth).0, 503);
}
