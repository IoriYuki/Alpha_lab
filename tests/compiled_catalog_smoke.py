"""Read a seeded fixture through the built Site and Codex App Server. Linux, loopback only."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
DAY = "2024-12-16"


def seed_sql(site):
    evidence = {
        "date": DAY, "definition": "synthetic/v1", "sourceRevision": "SYNTHETIC/1",
        "real": {"label": "Synthetic", "scope": "fixture", "status": "缺证", "reason": "Missing observations"},
        "teaching": {"ratio": 0.5, "cutoff": 0.6, "rows": []},
    }
    migration = (site / "drizzle/0000_exotic_rick_jones.sql").read_text()
    return migration + """
INSERT INTO factors VALUES (1,'fixture','CompiledFixture','test',20,'synthetic/v1','2024-12-16T00:00:00Z');
""" + f"INSERT INTO replays VALUES (1,1,'{DAY}','{json.dumps(evidence)}','2024-12-17T00:00:00Z');\n"


def verify(site, root):
    # Copy the build so its normally adjacent config, local data and secrets cannot be selected.
    server = root / "dist/server"
    shutil.copytree(site / "dist", root / "dist", ignore=shutil.ignore_patterns(".wrangler", ".env*", ".dev.vars*"))
    config = server / "wrangler.json"
    built = json.loads(config.read_text())
    if not (server / built["main"]).is_file():
        raise ValueError("Expected a built Site Worker")
    config.write_text(json.dumps({
        "name": "alphalab-catalog-test", "main": built["main"], "no_bundle": built["no_bundle"],
        "rules": built["rules"],
        "compatibility_date": built["compatibility_date"], "compatibility_flags": built["compatibility_flags"],
        "assets": {"directory": "../client"},
        "d1_databases": [{"binding": "CATALOG_DB", "database_name": "alphalab-catalog-test",
                          "database_id": "00000000-0000-4000-8000-000000000123"}],
        "vars": {"CATALOG_ID": "test-catalog", "CATALOG_OWNER_ID": "test-owner"},
    }))
    token = secrets.token_urlsafe(36)
    credentials = server / ".dev.vars"
    credentials.touch(mode=0o600)
    credentials.write_text(f"CATALOG_READER_TOKEN={token}\nCATALOG_SIGNING_KEY={secrets.token_urlsafe(40)}\n")
    env = {
        "PATH": os.environ["PATH"], "CI": "true", "WRANGLER_SEND_METRICS": "false",
        "CLOUDFLARE_CF_FETCH_ENABLED": "false", "WRANGLER_LOG_PATH": str(root / "logs"),
    }
    wrangler = ["node", str(site / "node_modules/wrangler/bin/wrangler.js")]
    local = ["--config", str(config), "--local", "--persist-to", str(root / "d1")]
    seed = root / "seed.sql"
    seed.write_text(seed_sql(site))
    subprocess.run([*wrangler, "d1", "execute", "CATALOG_DB", *local, "--file", str(seed)],
                   cwd=root, env=env, capture_output=True, check=True, timeout=60)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    url = origin + "/api/factor-catalog?tool=search_factors"
    client = build_opener(ProxyHandler({}))

    def read(headers=None):
        try:
            with client.open(Request(url, headers=headers or {}), timeout=4) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.loads(error.read())

    dev = [*wrangler, "dev", *local, "--ip", "127.0.0.1", "--port", str(port), "--inspector-port", "0"]
    with (root / "worker.log").open("w") as log:
        worker = subprocess.Popen(dev, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + 30
            while worker.poll() is None and time.monotonic() < deadline:
                try:
                    status, _ = read()
                    break
                except (URLError, OSError):
                    time.sleep(0.25)
            else:
                raise RuntimeError(f"Built Site did not accept local requests (exit={worker.poll()})")
            assert status == 401
            assert read({"oai-authenticated-user-id": "test-owner",
                         "oai-authenticated-user-email": "fixture@example.invalid"})[0] == 401
            status, receipt = read({"Authorization": "Bearer " + token})
            assert status == 200 and receipt["items"][0]["name"] == "CompiledFixture"
            subprocess.run([sys.executable, "-I", "-B", str(ROOT / "tests/codex_mcp_smoke.py"),
                            "--catalog-fixture", "CompiledFixture", DAY], cwd=ROOT, check=True,
                           env={**env, "CATALOG_URL": origin, "CATALOG_READER_TOKEN": token}, timeout=100)
            print("Built route passed: anonymous 401, untrusted identity 401, authorized read 200.")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(worker.pid, signal.SIGTERM)
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site_root", type=Path, help="Full Site checkout with a local production build")
    with tempfile.TemporaryDirectory(prefix="alphalab-built-catalog-") as temporary:
        verify(parser.parse_args().site_root.resolve(), Path(temporary))
