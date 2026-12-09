use crate::{policy::hash, store::Store};
use anyhow::{ensure, Result};
use serde_json::{json, Value};
use std::path::Path;
use subtle::ConstantTimeEq;
use tiny_http::{Header, Response, Server};

pub const SITE_ORIGIN: &str = "https://alphalab-csi1000-yuki.kindgem10.chatgpt.site";
pub struct Reply {
    pub status: u16,
    pub body: Value,
    pub cors: bool,
}
pub fn dispatch(
    root: &Path,
    token: &str,
    method: &str,
    path: &str,
    headers: &[(String, String)],
) -> Reply {
    let values = |name: &str| {
        headers
            .iter()
            .filter(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
            .collect::<Vec<_>>()
    };
    let origins = values("origin");
    let cors = origins == [SITE_ORIGIN];
    let reply = |status, body| Reply { status, body, cors };
    if ["POST", "PUT", "PATCH", "DELETE"].contains(&method) {
        return reply(405, json!({"error":"read_only_bridge"}));
    }
    if !origins.is_empty() && !cors {
        return reply(403, json!({"error":"origin_not_allowed"}));
    }
    if method == "OPTIONS" {
        if !["/v1/health", "/v1/snapshot"].contains(&path) {
            return reply(404, json!({"error":"unknown_route"}));
        }
        let methods = values("access-control-request-method");
        let allowed = values("access-control-request-headers");
        if (!methods.is_empty() && methods != ["GET"])
            || allowed.iter().any(|h| {
                h.split(',').any(|v| {
                    !v.trim().is_empty() && !v.trim().eq_ignore_ascii_case("authorization")
                })
            })
        {
            return reply(403, json!({"error":"preflight_not_allowed"}));
        }
        return reply(200, json!({"read_only":true}));
    }
    if method != "GET" {
        return reply(405, json!({"error":"read_only_bridge"}));
    }
    let auth = values("authorization");
    let candidate = if auth.len() == 1 {
        auth[0].strip_prefix("Bearer ").unwrap_or("")
    } else {
        ""
    };
    if token.len() < 32
        || !bool::from(
            hash(candidate.as_bytes())
                .as_bytes()
                .ct_eq(hash(token.as_bytes()).as_bytes()),
        )
    {
        return reply(401, json!({"error":"reader_capability_required"}));
    }
    if path == "/v1/health" {
        return reply(
            200,
            json!({"schema_version":2,"mode":"synthetic","read_only":true,"implementation":"rust","integration_status":"LOCAL_BRIDGE_ONLY_NOT_SITE_CONNECTED"}),
        );
    }
    if path != "/v1/snapshot" {
        return reply(404, json!({"error":"unknown_route"}));
    }
    match Store::open(root, false)
        .and_then(|s| s.snapshot())
        .and_then(|v| {
            ensure!(
                v["tasks"].as_array().unwrap().len() <= 1000
                    && serde_json::to_vec(&v)?.len() <= 2_000_000,
                "snapshot too large"
            );
            Ok(v)
        }) {
        Ok(v) => reply(200, v),
        Err(_) => reply(
            503,
            json!({"error":"state_integrity_or_availability_failed"}),
        ),
    }
}
pub fn serve(root: &Path, port: u16) -> Result<()> {
    let s = Store::open(root, false)?;
    let token = s.reader_key()?;
    drop(s);
    let server = Server::http(("127.0.0.1", port))
        .map_err(|e| anyhow::anyhow!("bridge bind failed: {e}"))?;
    println!(
        "{}",
        json!({"provenance":crate::PROVENANCE,"scope":"SYNTHETIC ONLY","listening":server.server_addr().to_string(),"integration_status":"LOCAL_BRIDGE_ONLY_NOT_SITE_CONNECTED"})
    );
    for request in server.incoming_requests() {
        let headers = request
            .headers()
            .iter()
            .map(|h| (h.field.to_string(), h.value.to_string()))
            .collect::<Vec<_>>();
        let r = dispatch(
            root,
            &token,
            request.method().as_str(),
            request.url(),
            &headers,
        );
        let mut response =
            Response::from_string(serde_json::to_string(&r.body)?).with_status_code(r.status);
        for (k, v) in [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Vary", "Origin"),
        ] {
            response.add_header(Header::from_bytes(k, v).unwrap());
        }
        if r.cors {
            for (k, v) in [
                ("Access-Control-Allow-Origin", SITE_ORIGIN),
                ("Access-Control-Allow-Methods", "GET, OPTIONS"),
                ("Access-Control-Allow-Headers", "Authorization"),
            ] {
                response.add_header(Header::from_bytes(k, v).unwrap());
            }
        }
        let _ = request.respond(response);
    }
    Ok(())
}
