use super::*;
use std::time::{Duration, Instant};

#[test]
fn evidence_tokens_are_exact_get_only_owner_and_assignment_grants() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("runs");
    let audit = temp.path().join("audit");
    let gateway = "a".repeat(64);
    let options = AuditOptions {
        directory: &audit,
        reviewer: "reviewer",
        read_only: false,
    };
    let start = |enabled, read_only| {
        ResearchService::start_with_evidence_readers(
            &root,
            &gateway,
            Some("author"),
            None,
            Some(AuditOptions {
                read_only,
                ..options
            }),
            enabled,
        )
        .unwrap()
    };
    let call = |service: &mut ResearchService,
                token: &str,
                method: &str,
                path: &str,
                body: &[u8],
                extra: &[(String, String)]| {
        let mut headers = vec![
            ("Authorization".into(), format!("Bearer {token}")),
            ("Content-Type".into(), "application/json".into()),
        ];
        headers.extend_from_slice(extra);
        dispatch_scoped(
            &root,
            &gateway,
            false,
            method,
            path,
            &headers,
            body,
            Some(service),
        )
    };
    let get = |service: &mut ResearchService, token: &str, path: &str| {
        call(service, token, "GET", path, b"", &[])
    };
    let mut service = start(true, false);
    let credentials: Value =
        serde_json::from_slice(&fs::read(root.join("research-evidence-readers.json")).unwrap())
            .unwrap();
    let researcher = credentials["researcher"]["token"].as_str().unwrap();
    let reviewer = credentials["reviewer"]["token"].as_str().unwrap();
    let agent: Value =
        serde_json::from_slice(&fs::read(root.join("research-agent-grant.json")).unwrap()).unwrap();
    let auditor: Value =
        serde_json::from_slice(&fs::read(audit.join("auditor-grant.json")).unwrap()).unwrap();
    let submit = |owner: &str, key: &str, service: &mut ResearchService| {
        let body = serde_json::to_vec(&json!({
            "idempotency_key": key, "question": "Synthetic evidence access",
            "fixture": "pit_ic_late_v1", "budget_units": 1,
        }))
        .unwrap();
        service
            .request(
                owner,
                true,
                false,
                "POST",
                research_service::ENDPOINT,
                &body,
            )
            .unwrap()
    };
    let run = submit("author", "one", &mut service);
    let foreign = submit("foreign", "two", &mut service);
    let id = run["run_id"].as_str().unwrap();
    let run_path = format!("{}/{id}", research_service::ENDPOINT);
    service
        .request(
            "author",
            false,
            false,
            "POST",
            &format!("{run_path}/approve"),
            &serde_json::to_vec(&json!({"definition_sha256":run["definition_sha256"]})).unwrap(),
        )
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    let terminal = loop {
        let seen = service
            .request("author", true, false, "GET", &run_path, b"")
            .unwrap();
        if seen["status"] == "blocked" {
            break seen;
        }
        assert!(
            Instant::now() < deadline,
            "synthetic late fixture did not finish"
        );
        std::thread::sleep(Duration::from_millis(10));
    };
    let assignment = serde_json::to_vec(&json!({
        "reviewer_principal": "reviewer", "attempt": 1,
        "definition_sha256": terminal["definition_sha256"],
        "manifest_sha256": terminal["manifest_sha256"],
    }))
    .unwrap();
    let assigned = service
        .request(
            "author",
            false,
            false,
            "POST",
            &format!("{run_path}/reviews"),
            &assignment,
        )
        .unwrap();
    let review_path = format!("{}/{}", REVIEWS, assigned["review_id"].as_str().unwrap());
    let read = get(&mut service, researcher, &run_path);
    assert_eq!(read.status, 200);
    assert_eq!(read.body, terminal);
    let reviewed = get(&mut service, reviewer, &review_path);
    assert_eq!(reviewed.status, 200);
    assert_eq!(reviewed.body, assigned);
    assert_eq!(
        call(
            &mut service,
            researcher,
            "GET",
            &format!(
                "{}/{}",
                research_service::ENDPOINT,
                foreign["run_id"].as_str().unwrap()
            ),
            b"",
            &[]
        )
        .status,
        404
    );
    for (token, allowed, forbidden) in [
        (researcher, &run_path, &review_path),
        (reviewer, &review_path, &run_path),
    ] {
        for (method, path, body) in [
            ("GET", forbidden.clone(), b"".as_slice()),
            ("POST", allowed.clone(), b"{}".as_slice()),
            ("GET", format!("{allowed}/verify"), b""),
            ("POST", format!("{run_path}/approve"), b"{}"),
            ("POST", format!("{run_path}/cancel"), b"{}"),
            ("POST", format!("{run_path}/reviews"), b"{}"),
            ("POST", research_service::ENDPOINT.to_owned(), b"{}"),
            (
                "POST",
                format!("{}/search", research_service::ENDPOINT),
                b"{}",
            ),
            ("GET", "/v1/workspace".to_owned(), b""),
            ("GET", format!("{allowed}?owner=foreign"), b""),
            ("GET", allowed.clone(), b"{}"),
            ("DELETE", allowed.clone(), b""),
        ] {
            assert_eq!(
                call(&mut service, token, method, &path, body, &[]).status,
                403,
                "{method} {path}"
            );
        }
        for header in [
            "X-Alpha-User-Id",
            "X-Alpha-Role",
            "X-Alpha-Principal",
            "X-Alpha-Owner",
        ] {
            assert_eq!(
                call(
                    &mut service,
                    token,
                    "GET",
                    allowed,
                    b"",
                    &[(header.into(), "author".into())]
                )
                .status,
                403
            );
        }
        assert_eq!(
            call(
                &mut service,
                token,
                "GET",
                allowed,
                b"",
                &[("Authorization".into(), format!("Bearer {token}"))]
            )
            .status,
            401
        );
    }
    // Existing role grants retain their prior read paths and identity rules.
    assert_eq!(
        get(&mut service, agent["token"].as_str().unwrap(), &run_path).status,
        200
    );
    assert_eq!(
        get(
            &mut service,
            auditor["token"].as_str().unwrap(),
            &review_path
        )
        .status,
        200
    );
    assert_eq!(
        service
            .read_review_evidence("foreign", assigned["review_id"].as_str().unwrap())
            .unwrap_err()
            .to_string(),
        "not_found"
    );
    drop(service);
    let saved = fs::read(root.join("research-evidence-readers.json")).unwrap();
    let mut disabled = start(false, true);
    assert_eq!(get(&mut disabled, researcher, &run_path).status, 401);
    assert_eq!(get(&mut disabled, reviewer, &review_path).status, 401);
    drop(disabled);
    let mut resumed = start(true, true);
    assert_eq!(
        fs::read(root.join("research-evidence-readers.json")).unwrap(),
        saved
    );
    assert_eq!(get(&mut resumed, researcher, &run_path).body, terminal);
    assert_eq!(get(&mut resumed, reviewer, &review_path).body, assigned);
}

#[test]
fn evidence_credentials_are_private_bound_strict_and_never_repaired() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("runs");
    let audit = temp.path().join("audit");
    let gateway = "b".repeat(64);
    let options = AuditOptions {
        directory: &audit,
        reviewer: "reviewer",
        read_only: false,
    };
    let start = |author, audit_options| {
        ResearchService::start_with_evidence_readers(
            &root,
            &gateway,
            author,
            None,
            audit_options,
            true,
        )
    };
    for (author, options) in [
        (None, Some(options)),
        (Some("author"), None),
        (Some("reviewer"), Some(options)),
    ] {
        assert!(start(author, options).is_err());
        assert!(!root.exists());
    }
    drop(start(Some("author"), Some(options)).unwrap());
    let path = root.join("research-evidence-readers.json");
    let original = fs::read(&path).unwrap();
    let parsed: Value = serde_json::from_slice(&original).unwrap();
    assert_eq!(fs::metadata(&path).unwrap().mode() & 0o777, 0o600);
    let agent: Value =
        serde_json::from_slice(&fs::read(root.join("research-agent-grant.json")).unwrap()).unwrap();
    let auditor: Value =
        serde_json::from_slice(&fs::read(audit.join("auditor-grant.json")).unwrap()).unwrap();
    let mut variants = Vec::new();
    for replacement in [
        gateway.clone(),
        parsed["reviewer"]["token"].as_str().unwrap().into(),
        agent["token"].as_str().unwrap().into(),
        auditor["token"].as_str().unwrap().into(),
        "f".repeat(63),
    ] {
        let mut value = parsed.clone();
        value["researcher"]["token"] = json!(replacement);
        variants.push(serde_json::to_vec(&value).unwrap());
    }
    let mut changed = parsed.clone();
    changed["reviewer"]["owner"] = json!("different");
    variants.push(serde_json::to_vec(&changed).unwrap());
    let mut changed = parsed.clone();
    changed["reviewer"] = json!(["reviewer", "a".repeat(64)]);
    variants.push(serde_json::to_vec(&changed).unwrap());
    let mut changed = parsed.clone();
    changed["extra"] = json!(true);
    variants.push(serde_json::to_vec(&changed).unwrap());
    for bytes in variants {
        fs::write(&path, &bytes).unwrap();
        assert!(start(Some("author"), Some(options)).is_err());
        assert_eq!(fs::read(&path).unwrap(), bytes);
    }
    fs::write(&path, &original).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
    assert!(start(Some("author"), Some(options)).is_err());
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let link = temp.path().join("credential-link");
    fs::hard_link(&path, &link).unwrap();
    assert!(start(Some("author"), Some(options)).is_err());
    fs::remove_file(&link).unwrap();
    fs::remove_file(&path).unwrap();
    fs::write(&link, &original).unwrap();
    std::os::unix::fs::symlink(&link, &path).unwrap();
    assert!(start(Some("author"), Some(options)).is_err());
    assert_eq!(fs::read(&link).unwrap(), original);
}
