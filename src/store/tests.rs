use super::*;
use tempfile::TempDir;
fn setup() -> (TempDir, Store, String, String) {
    let dir = TempDir::new().unwrap();
    let s = Store::open(&dir.path().join("state"), true).unwrap();
    let t = s.thread("fixture").unwrap();
    let k = String::from_utf8(s.read_file("operator.key").unwrap()).unwrap();
    (dir, s, t, k)
}
fn job(s: &Store, t: &str) -> String {
    s.submit(
        t,
        "quant",
        "quantify_fixture",
        json!({"synthetic":true,"values":[1,2,3,4]}),
        "job",
    )
    .unwrap()
}
fn approved(s: &Store, t: &str, k: &str) -> String {
    let id = job(s, t);
    s.approve(&id, k, 300.).unwrap();
    id
}
fn succeed(s: &Store, t: &str, k: &str) -> String {
    let id = approved(s, t, k);
    s.run_with(&id, worker::execute).unwrap();
    id
}

#[test]
fn requires_operator_and_approval() {
    let (_d, s, t, k) = setup();
    let id = job(&s, &t);
    assert!(s.run_with(&id, worker::execute).is_err());
    assert!(s.approve(&id, "wrong", 300.).is_err());
    s.approve(&id, &k, 300.).unwrap();
    assert_eq!(
        s.run_with(&id, worker::execute).unwrap()["result"]["mean"],
        2.5
    );
}
#[test]
fn task_idempotency_and_conflict() {
    let (_d, s, t, _) = setup();
    let id = job(&s, &t);
    assert_eq!(id, job(&s, &t));
    assert!(s
        .submit(
            &t,
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[9]}),
            "job"
        )
        .is_err());
    let other = s.thread("other").unwrap();
    assert!(s
        .submit(
            &other,
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[1,2,3,4]}),
            "job"
        )
        .is_err());
}
#[test]
fn message_idempotency_and_reserved_keys() {
    let (_d, s, t, _) = setup();
    s.message(&t, "key", "body").unwrap();
    s.message(&t, "key", "body").unwrap();
    assert!(s.message(&t, "key", "different").is_err());
    assert!(s.message(&t, "result:task", "forged").is_err());
    assert_eq!(s.history(&t).unwrap().as_array().unwrap().len(), 1);
}
#[test]
fn expiry_policy_and_digest_binding() {
    for sql in [
        "UPDATE approvals SET expires=0",
        "UPDATE approvals SET policy='stale'",
        "UPDATE approvals SET digest='stale'",
    ] {
        let (_d, s, t, k) = setup();
        let id = approved(&s, &t, &k);
        s.db.execute(sql, []).unwrap();
        assert!(s.run_with(&id, worker::execute).is_err());
        assert!(s.status().unwrap()["workers"]
            .as_array()
            .unwrap()
            .is_empty());
    }
}
#[test]
fn task_tampering_rejected() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    s.db.execute("UPDATE tasks SET definition='{}'", [])
        .unwrap();
    assert!(s.task(&id).is_err());
    assert!(s.run_with(&id, worker::execute).is_err());
}
#[test]
fn revoke_requires_fresh_approval() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    s.revoke(&id, &k).unwrap();
    assert_eq!(s.task(&id).unwrap()["status"], "awaiting_approval");
    assert!(s.run_with(&id, worker::execute).is_err());
    s.approve(&id, &k, 300.).unwrap();
    s.run_with(&id, worker::execute).unwrap();
    assert!(s.revoke(&id, &k).is_err());
}
#[test]
fn revocation_during_execution_blocks_commit() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s
        .run_with(&id, |d| {
            s.revoke(&id, &k)?;
            worker::execute(d)
        })
        .is_err());
    assert_eq!(s.task(&id).unwrap()["status"], "failed");
    assert!(s.history(&t).unwrap().as_array().unwrap().is_empty());
}
#[test]
fn expiry_during_execution_blocks_commit() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s
        .run_with(&id, |d| {
            s.db.execute("UPDATE approvals SET expires=0", [])?;
            worker::execute(d)
        })
        .is_err());
    assert_eq!(s.task(&id).unwrap()["status"], "failed");
}
#[test]
fn stale_worker_does_not_overwrite_new_lease() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s
        .run_with(&id, |d| {
            s.db.execute("UPDATE tasks SET lease='new-owner'", [])?;
            worker::execute(d)
        })
        .is_err());
    assert_eq!(s.task(&id).unwrap()["lease"], "new-owner");
    assert_eq!(s.task(&id).unwrap()["status"], "running");
}
#[test]
fn failed_execution_recovery_needs_new_approval() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s.run_with(&id, |_| bail!("simulated failure")).is_err());
    s.recover(&id, &k).unwrap();
    assert!(s.run_with(&id, worker::execute).is_err());
    s.approve(&id, &k, 300.).unwrap();
    s.run_with(&id, worker::execute).unwrap();
    assert_eq!(s.task(&id).unwrap()["attempt"], 2);
}
#[test]
fn active_lease_cannot_recover_but_expired_can() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s
        .run_with(&id, |_| {
            assert!(s.recover(&id, &k).is_err());
            s.db.execute("UPDATE tasks SET deadline=0", [])?;
            s.recover(&id, &k)?;
            bail!("crashed process simulation")
        })
        .is_err());
    assert_eq!(s.task(&id).unwrap()["status"], "awaiting_approval");
    assert_eq!(s.status().unwrap()["workers"][0]["status"], "interrupted");
    assert!(s.run_with(&id, worker::execute).is_err());
}
#[test]
fn failed_commit_never_claims_success() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    s.db.execute_batch("CREATE TRIGGER fail_result BEFORE INSERT ON messages WHEN NEW.key LIKE 'result:%' BEGIN SELECT RAISE(ABORT,'synthetic injected commit failure'); END;").unwrap();
    assert!(s.run_with(&id, worker::execute).is_err());
    let task = s.task(&id).unwrap();
    assert_eq!(task["status"], "failed");
    assert!(task["checksum"].is_null());
    assert!(s.history(&t).unwrap().as_array().unwrap().is_empty());
    s.db.execute_batch("DROP TRIGGER fail_result").unwrap();
    s.recover(&id, &k).unwrap();
    s.approve(&id, &k, 300.).unwrap();
    s.run_with(&id, worker::execute).unwrap();
}
#[test]
fn successful_retry_does_not_spawn() {
    let (_d, s, t, k) = setup();
    let id = succeed(&s, &t, &k);
    s.run_with(&id, |_| panic!("must not execute")).unwrap();
    assert_eq!(s.status().unwrap()["workers"].as_array().unwrap().len(), 1);
}
#[test]
fn artifact_tamper_and_missing_rejected() {
    let (_d, s, t, k) = setup();
    let id = succeed(&s, &t, &k);
    let task = s.task(&id).unwrap();
    let path = s.path(string(&task, "artifact").unwrap()).unwrap();
    fs::write(&path, b"{}").unwrap();
    assert!(s.run_with(&id, |_| panic!()).is_err());
    fs::remove_file(path).unwrap();
    assert!(s.snapshot().is_err());
}
#[test]
fn audit_chain_tampering_rejected() {
    let (_d, s, _, _) = setup();
    s.db.execute("UPDATE events SET body='{}' WHERE seq=1", [])
        .unwrap();
    assert!(s.verify_events().is_err());
    assert!(s.checkpoint().is_err());
    assert!(s.snapshot().is_err());
}
#[test]
fn checkpoint_survives_reopen_without_replay() {
    let (dir, s, t, k) = setup();
    succeed(&s, &t, &k);
    let id = s.checkpoint().unwrap();
    let before = s.status().unwrap();
    drop(s);
    let s = Store::open(&dir.path().join("state"), false).unwrap();
    s.verify_checkpoint(&id).unwrap();
    assert_eq!(s.status().unwrap(), before);
}
#[test]
fn checkpoint_tamper_rejected() {
    let (_d, s, t, k) = setup();
    succeed(&s, &t, &k);
    let id = s.checkpoint().unwrap();
    fs::write(s.path(&format!("checkpoints/{id}.json")).unwrap(), b"{}").unwrap();
    assert!(s.verify_checkpoint(&id).is_err());
}
#[test]
fn running_task_blocks_checkpoint() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    s.run_with(&id, |d| {
        assert!(s.checkpoint().is_err());
        worker::execute(d)
    })
    .unwrap();
}
#[test]
fn traversal_symlink_and_hardlink_rejected() {
    use std::os::unix::fs::symlink;
    let (dir, s, _, _) = setup();
    assert!(s.write_file("../escape", b"x", false).is_err());
    assert!(s.path("/tmp/escape").is_err());
    symlink(dir.path(), s.root.join("linked")).unwrap();
    assert!(s.write_file("linked/escape", b"x", false).is_err());
    s.write_file("fixture", b"x", true).unwrap();
    fs::hard_link(s.root.join("fixture"), s.root.join("hardlink")).unwrap();
    assert!(s.read_file("fixture").is_err());
    let link = dir.path().join("alias");
    symlink(&s.root, &link).unwrap();
    assert!(Store::open(&link, false).is_err());
}
#[test]
fn formal_register_and_foreign_database_rejected() {
    let dir = TempDir::new().unwrap();
    assert!(Store::open(&dir.path().join("Register"), true).is_err());
    assert!(!dir.path().join("Register").exists());
    for old_schema in ["1", "rust-synthetic-v1"] {
        let state = dir.path().join(old_schema);
        let s = Store::open(&state, true).unwrap();
        let schema: String =
            s.db.query_row("SELECT value FROM meta WHERE key='schema'", [], |r| {
                r.get(0)
            })
            .unwrap();
        assert_eq!(schema, "rust-responsibility-v2");
        s.db.execute("UPDATE meta SET value=? WHERE key='schema'", [old_schema])
            .unwrap();
        drop(s);
        let path = state.join("state.sqlite3");
        let before = fs::read(&path).unwrap();
        let operator_before = fs::read(state.join("operator.key")).unwrap();
        for create in [false, true] {
            assert!(Store::open(&state, create).is_err());
            assert_eq!(before, fs::read(&path).unwrap());
            assert_eq!(
                operator_before,
                fs::read(state.join("operator.key")).unwrap()
            );
        }
    }
}

#[test]
fn responsibility_roles_exact_and_development_aliases_rejected() {
    let (_d, s, thread, _) = setup();
    assert_eq!(
        ROLES.map(|(role, _)| role),
        [
            "researcher",
            "architect",
            "reviewer",
            "implementer",
            "validator",
            "quant"
        ]
    );
    for (role, operation) in [
        ("astra", "audit_fixture"),
        ("sol", "implement_fixture"),
        ("terra", "validate_fixture"),
    ] {
        let payload = json!({"synthetic":true,"values":[1,2,3,4]});
        assert!(s
            .submit(&thread, role, operation, payload.clone(), role)
            .is_err());
        assert!(
            worker::execute(&json!({"role":role,"operation":operation,"payload":payload})).is_err()
        );
    }
    assert!(s.status().unwrap()["tasks"].as_array().unwrap().is_empty());
}

fn state_files(root: &Path) -> std::collections::BTreeMap<String, String> {
    fn walk(root: &Path, directory: &Path, files: &mut std::collections::BTreeMap<String, String>) {
        for entry in fs::read_dir(directory).unwrap() {
            let path = entry.unwrap().path();
            let metadata = fs::symlink_metadata(&path).unwrap();
            let relative = path
                .strip_prefix(root)
                .unwrap()
                .to_string_lossy()
                .into_owned();
            if metadata.file_type().is_symlink() {
                files.insert(
                    relative,
                    format!("symlink:{}", fs::read_link(&path).unwrap().display()),
                );
            } else if metadata.is_dir() {
                files.insert(format!("{relative}/"), "directory".into());
                walk(root, &path, files);
            } else {
                files.insert(relative, hash(&fs::read(path).unwrap()));
            }
        }
    }
    let mut files = std::collections::BTreeMap::new();
    walk(root, root, &mut files);
    files
}

fn legacy_wal_fixture(root: &Path) -> Connection {
    fs::create_dir(root).unwrap();
    fs::set_permissions(root, fs::Permissions::from_mode(0o700)).unwrap();
    fs::write(
        root.join("operator.key"),
        "synthetic-old-operator-capability-fixture",
    )
    .unwrap();
    fs::write(
        root.join("site-reader.key"),
        "synthetic-old-reader-capability-fixture",
    )
    .unwrap();
    for folder in ["artifacts", "checkpoints"] {
        fs::create_dir(root.join(folder)).unwrap();
        fs::write(
            root.join(folder).join("historical-fixture.json"),
            b"{\"synthetic\":true}",
        )
        .unwrap();
    }
    let db = Connection::open(root.join("state.sqlite3")).unwrap();
    db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
        INSERT INTO meta VALUES ('schema','rust-synthetic-v1'),('mode','synthetic'),('fixture','initial');
        PRAGMA wal_checkpoint(TRUNCATE);
        UPDATE meta SET value='pending-checkpoint' WHERE key='fixture';").unwrap();
    assert!(root.join("state.sqlite3-wal").metadata().unwrap().len() > 0);
    assert!(!root.join("state-format.json").exists());
    db
}

fn assert_rejection_preserves_whole_state(root: &Path, label: &str) {
    for create in [false, true] {
        let before = state_files(root);
        assert!(
            Store::open(root, create).is_err(),
            "{label}, create={create}"
        );
        assert_eq!(state_files(root), before, "{label}, create={create}");
    }
}

#[test]
fn unmarked_old_state_wal_cases_rejected_without_any_file_changes() {
    let dir = TempDir::new().unwrap();
    let live = dir.path().join("live");
    let writer = legacy_wal_fixture(&live);
    assert_rejection_preserves_whole_state(&live, "live committed uncheckpointed WAL");
    writer
        .execute_batch("BEGIN IMMEDIATE; UPDATE meta SET value='uncommitted' WHERE key='fixture';")
        .unwrap();
    assert_rejection_preserves_whole_state(&live, "live uncommitted writer");
    writer.execute_batch("ROLLBACK").unwrap();
    for (case, omitted) in [
        ("orphan-wal-and-shm", vec![]),
        ("wal-without-shm", vec!["state.sqlite3-shm"]),
        (
            "no-side-files",
            vec!["state.sqlite3-wal", "state.sqlite3-shm"],
        ),
    ] {
        let copy = dir.path().join(case);
        fs::create_dir(&copy).unwrap();
        for entry in fs::read_dir(&live).unwrap() {
            let path = entry.unwrap().path();
            let name = path.file_name().unwrap();
            if omitted.contains(&name.to_str().unwrap()) {
                continue;
            }
            if path.is_dir() {
                fs::create_dir(copy.join(name)).unwrap();
                for file in fs::read_dir(&path).unwrap() {
                    let file = file.unwrap().path();
                    fs::copy(&file, copy.join(name).join(file.file_name().unwrap())).unwrap();
                }
            } else {
                fs::copy(&path, copy.join(name)).unwrap();
            }
        }
        assert_rejection_preserves_whole_state(&copy, case);
    }
    drop(writer);
    assert!(!live.join("state.sqlite3-wal").exists());
    assert!(!live.join("state.sqlite3-shm").exists());
    assert_rejection_preserves_whole_state(&live, "normally closed checkpointed database");
}

#[test]
fn state_marker_is_private_and_matches_new_database_identity() {
    let (_dir, store, _, _) = setup();
    let marker: Value =
        serde_json::from_slice(&store.read_file("state-format.json").unwrap()).unwrap();
    assert_eq!(
        marker,
        json!({"schema":"rust-responsibility-v2","mode":"synthetic","identity":store.identity})
    );
    assert_eq!(
        fs::metadata(store.root.join("state-format.json"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
}

#[test]
fn malformed_old_missing_and_linked_markers_are_rejected_before_sqlite() {
    use std::os::unix::fs::symlink;
    for (case, content) in [
        ("malformed", b"not-json".as_slice()),
        ("old", br#"{"schema":"rust-synthetic-v1","mode":"synthetic","identity":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}"#.as_slice()),
        ("missing-field", br#"{"schema":"rust-responsibility-v2","mode":"synthetic"}"#.as_slice()),
        ("unknown-field", br#"{"schema":"rust-responsibility-v2","mode":"synthetic","identity":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","extra":true}"#.as_slice()),
        ("bad-identity", br#"{"schema":"rust-responsibility-v2","mode":"synthetic","identity":"not-an-identity"}"#.as_slice()),
    ] {
        let dir = TempDir::new().unwrap();
        let state = dir.path().join(case);
        let writer = legacy_wal_fixture(&state);
        fs::write(state.join("state-format.json"), content).unwrap();
        assert_rejection_preserves_whole_state(&state, case);
        drop(writer);
    }
    let dir = TempDir::new().unwrap();
    let state = dir.path().join("linked-marker");
    let writer = legacy_wal_fixture(&state);
    let outside = dir.path().join("marker.json");
    fs::write(&outside, br#"{"schema":"rust-responsibility-v2","mode":"synthetic","identity":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}"#).unwrap();
    symlink(&outside, state.join("state-format.json")).unwrap();
    assert_rejection_preserves_whole_state(&state, "symlink marker");
    fs::remove_file(state.join("state-format.json")).unwrap();
    fs::hard_link(&outside, state.join("state-format.json")).unwrap();
    assert_rejection_preserves_whole_state(&state, "hardlinked marker");
    drop(writer);
}
#[test]
fn reader_and_operator_are_separate_private_capabilities() {
    let (_d, s, _, k) = setup();
    let reader = s.reader_key().unwrap();
    assert_ne!(reader, k);
    assert!(s.operator(&reader).is_err());
    assert_eq!(reader, s.reader_key().unwrap());
    for file in ["operator.key", "site-reader.key", "state.sqlite3"] {
        assert_eq!(
            fs::metadata(s.root.join(file))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
    }
}
#[test]
fn concurrent_claim_only_executes_once() {
    use std::sync::mpsc;
    let (dir, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    let root = dir.path().join("state");
    let ident = id.clone();
    let (tx, rx) = mpsc::channel();
    let (release, go) = mpsc::channel();
    let worker = std::thread::spawn(move || {
        let s = Store::open(&root, false).unwrap();
        s.run_with(&ident, |d| {
            tx.send(()).unwrap();
            go.recv().unwrap();
            worker::execute(d)
        })
        .unwrap()
    });
    rx.recv_timeout(Duration::from_secs(5)).unwrap();
    assert!(s.run_with(&id, |_| panic!("duplicate worker")).is_err());
    release.send(()).unwrap();
    worker.join().unwrap();
    assert_eq!(s.status().unwrap()["workers"].as_array().unwrap().len(), 1);
}
#[test]
fn worker_envelope_validation() {
    let (_d, s, t, k) = setup();
    let id = approved(&s, &t, &k);
    assert!(s
        .run_with(&id, |_| Ok(json!({"synthetic":false,"role":"quant"})))
        .is_err());
    assert_eq!(s.task(&id).unwrap()["status"], "failed");
}
#[test]
fn worker_timeout_and_minimal_environment() {
    let dir = TempDir::new().unwrap();
    let script = dir.path().join("worker.sh");
    fs::write(&script, "#!/bin/sh\nexec /bin/sleep 5\n").unwrap();
    fs::set_permissions(&script, fs::Permissions::from_mode(0o700)).unwrap();
    assert!(run_worker(&script, &json!({}), Duration::from_millis(30)).is_err());
    fs::write(
        &script,
        "#!/bin/sh\nprintf '{\"home\":\"%s\",\"cargo\":\"%s\"}' \"$HOME\" \"$CARGO_HOME\"\n",
    )
    .unwrap();
    assert_eq!(
        run_worker(&script, &json!({}), Duration::from_secs(2)).unwrap(),
        json!({"home":"","cargo":""})
    );
}
#[test]
fn role_payload_and_approval_bounds() {
    let (_d, s, t, k) = setup();
    for (role, op, payload) in [
        (
            "operator",
            "quantify_fixture",
            json!({"synthetic":true,"values":[1]}),
        ),
        (
            "quant",
            "curate_fixture",
            json!({"synthetic":true,"values":[1]}),
        ),
        (
            "quant",
            "quantify_fixture",
            json!({"synthetic":false,"values":[1]}),
        ),
        (
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[true]}),
        ),
        (
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[1e10]}),
        ),
        (
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[]}),
        ),
        (
            "quant",
            "quantify_fixture",
            json!({"synthetic":true,"values":[1],"url":"https://example.invalid"}),
        ),
    ] {
        assert!(s.submit(&t, role, op, payload, "bad").is_err());
    }
    let id = job(&s, &t);
    for ttl in [0., -1., 3601., f64::NAN] {
        assert!(s.approve(&id, &k, ttl).is_err());
    }
}
