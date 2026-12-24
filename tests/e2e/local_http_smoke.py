#!/usr/bin/env python3
"""Local HTTP smoke test through the real Next.js and Flask processes.

This runs outside pytest because it starts two real servers. Docker is not
required. It verifies the public Next.js API routes, a valid short-lived
session cookie, dedupe/rate-limit behavior, the single-query path, and
the internal Python API boundary. Live Cloudflare Turnstile is not exercised:
the session cookie is minted with the same test secret instead.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
WORK = ROOT / ".work" / "e2e"
INTERNAL_TOKEN = "e2e-internal-token-0123456789abcdefghijklmnopqrstuvwxyz"
SESSION_SECRET = "e2e-session-secret-0123456789abcdefghijklmnopqrstuvwxyz"
SAMPLE_APPS = [
    (400, "Portal", {"english": "Portal", "schinese": "传送门"}),
    (620, "Portal 2", {"english": "Portal 2", "schinese": "传送门2"}),
    (1100, "Hades", {"english": "Hades"}),
    (1101, "Hades", {"english": "Hades"}),
    (1091500, "Cyberpunk 2077", {"english": "Cyberpunk 2077"}),
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_database(database: Path) -> None:
    if database.exists():
        database.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(database) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    os.environ["DATABASE"] = str(database)
    sys.path.insert(0, str(BACKEND))
    import config  # noqa: PLC0415

    config.DATABASE = str(database)
    import db  # noqa: PLC0415

    db.init_db()
    db.apply_catalog_entries([(app_id, name) for app_id, name, _ in SAMPLE_APPS])
    db.commit_pics_results(
        [
            {
                "app_id": app_id,
                "status": "complete",
                "pics_name": name,
                "names": localized,
            }
            for app_id, name, localized in SAMPLE_APPS
        ]
    )
    db.rebuild_fts()
    db.set_states(
        {
            "catalog_status": "ready",
            "catalog_total": str(len(SAMPLE_APPS)),
            "catalog_updated_at": str(int(time.time())),
            "service_ready": "1",
            "pics_status": "complete",
            "pics_total": str(len(SAMPLE_APPS)),
            "pics_guard_state": "NORMAL",
        }
    )


def _mint_session(secret: str, ttl_seconds: int = 30) -> str:
    expires_at = int(time.time() * 1000) + ttl_seconds * 1000
    payload = f"v1.{expires_at}.e2eclient01"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{payload}.{signature}"


def _wait_for(url: str, process: subprocess.Popen, log_path: Path) -> None:
    deadline = time.time() + 45
    last_error = ""
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"process exited early ({process.returncode}); log tail:\n"
                + log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
            )
        try:
            response = requests.get(url, timeout=1)
            if response.status_code < 500:
                return
        except requests.RequestException as exc:
            last_error = str(exc)
        time.sleep(0.3)
    raise TimeoutError(f"timed out waiting for {url}: {last_error}")


def main() -> int:
    if not (FRONTEND / ".next" / "BUILD_ID").is_file():
        raise SystemExit("frontend/.next is missing; run `npm run build` in frontend first")
    WORK.mkdir(parents=True, exist_ok=True)
    database = WORK / "e2e.db"
    _build_database(database)
    api_port = _free_port()
    web_port = _free_port()
    api_url = f"http://127.0.0.1:{api_port}"
    web_url = f"http://127.0.0.1:{web_port}"

    base_env = os.environ.copy()
    base_env["PYTHONIOENCODING"] = "utf-8"
    api_env = {
        **base_env,
        "DATABASE": str(database),
        "INTERNAL_API_TOKEN": INTERNAL_TOKEN,
        "LOG_LEVEL": "INFO",
    }
    web_env = {
        **base_env,
        "BACKEND_URL": api_url,
        "INTERNAL_API_TOKEN": INTERNAL_TOKEN,
        "TURNSTILE_SECRET_KEY": "e2e-turnstile-secret",
        "TURNSTILE_SITE_KEY": "e2e-site-key",
        "TURNSTILE_EXPECTED_HOSTNAME": "localhost",
        "SESSION_SECRET": SESSION_SECRET,
        "RATE_LIMIT_QUERIES": "5",
        "RATE_LIMIT_VERIFY": "5",
        "RATE_LIMIT_WINDOW_SECONDS": "60",
        "TRUST_PROXY": "false",
        "MAX_LINES": "100",
        "MAX_LINE_LENGTH": "200",
        "MAX_CANDIDATES": "10",
        "SEARCH_BATCH_SIZE": "25",
        "NEXT_TELEMETRY_DISABLED": "1",
    }

    api_log = WORK / "api.log"
    web_log = WORK / "web.log"
    api_handle = api_log.open("w", encoding="utf-8")
    web_handle = web_log.open("w", encoding="utf-8")
    api_process = None
    web_process = None
    try:
        api_code = (
            "import app; "
            f"app.app.run(host='127.0.0.1', port={api_port}, threaded=True, use_reloader=False)"
        )
        api_process = subprocess.Popen(
            [sys.executable, "-u", "-c", api_code],
            cwd=BACKEND,
            env=api_env,
            stdout=api_handle,
            stderr=subprocess.STDOUT,
        )
        next_bin = FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next"
        web_process = subprocess.Popen(
            ["node", str(next_bin), "start", "-H", "127.0.0.1", "-p", str(web_port)],
            cwd=FRONTEND,
            env=web_env,
            stdout=web_handle,
            stderr=subprocess.STDOUT,
        )
        _wait_for(f"{api_url}/health", api_process, api_log)
        _wait_for(f"{api_url}/ready", api_process, api_log)
        _wait_for(f"{web_url}/api/session", web_process, web_log)

        checks: list[str] = []
        ready = requests.get(f"{api_url}/ready", timeout=5)
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready"
        checks.append("worker-readiness-state: ready")

        internal_no_auth = requests.get(
            f"{api_url}/search", params={"q": "Portal 2"}, timeout=5
        )
        assert internal_no_auth.status_code == 401, internal_no_auth.text
        checks.append("internal-api-rejects-missing-token: 401")
        internal_ok = requests.get(
            f"{api_url}/search",
            params={"q": "Portal 2 15r", "strip_prices": "true"},
            headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"},
            timeout=5,
        )
        assert internal_ok.status_code == 200, internal_ok.text
        assert internal_ok.json()["query_used"] == "Portal 2"
        assert internal_ok.json()["price"] == "15r"
        checks.append("internal-api-authorized: 200")

        session_public = requests.get(f"{web_url}/api/session", timeout=5)
        assert session_public.status_code == 200
        assert session_public.json()["configured"] is True
        assert session_public.json()["verified"] is False
        checks.append("session-config: configured=true verified=false")

        cookie = {"sn-session": _mint_session(SESSION_SECRET)}
        verified_session = requests.get(
            f"{web_url}/api/session", cookies=cookie, timeout=5
        )
        assert verified_session.json()["verified"] is True
        checks.append("signed-session-cookie: accepted")

        batch_body = {
            "items": [
                {"id": "a", "query": "Portal 2 15r", "stripPrices": True},
                {"id": "b", "query": "Portal 2 15r", "stripPrices": True},
                {"id": "c", "query": "Hades", "stripPrices": True},
                {"id": "d", "query": "Portal 2 15r", "stripPrices": False},
            ]
        }
        unverified = requests.post(
            f"{web_url}/api/search/batch", json=batch_body, timeout=10
        )
        assert unverified.status_code == 403, unverified.text
        assert unverified.json()["error"]["code"] == "verification_required"
        checks.append("public-batch-without-session: 403")

        batch = requests.post(
            f"{web_url}/api/search/batch", json=batch_body, cookies=cookie, timeout=10
        )
        assert batch.status_code == 200, batch.text
        batch_json = batch.json()
        assert [item["id"] for item in batch_json["results"]] == ["a", "b", "c", "d"]
        assert batch_json["meta"]["uniqueQueries"] == 3
        by_id = {item["id"]: item for item in batch_json["results"]}
        assert by_id["a"]["candidates"][0]["app_id"] == 620
        assert by_id["b"]["candidates"][0]["app_id"] == 620
        assert by_id["c"]["match_type"] == "exact_ambiguous"
        assert by_id["c"]["candidates"][1]["app_id"] == 1101
        assert by_id["d"]["query_used"] == "Portal 2 15r"
        assert by_id["d"]["price"] is None
        assert batch.headers["X-RateLimit-Remaining"] == "2"
        checks.append("public-batch-authorized-and-deduped: 200 cost=3 remaining=2")
        checks.append("yellow-ambiguous-and-closed-strip semantics: ok")

        single_response = requests.get(
            f"{web_url}/api/search",
            params={"q": "Portal 2", "strip_prices": "true", "limit": 3},
            cookies=cookie,
            timeout=10,
        )
        assert single_response.status_code == 200, single_response.text
        single_payload = single_response.json()
        assert single_payload["match_type"] == "exact"
        assert single_payload["candidates"][0]["app_id"] == 620
        checks.append("single-query-path: 200")

        limited = requests.post(
            f"{web_url}/api/search/batch",
            json={
                "items": [
                    {"id": "x", "query": "Hades", "stripPrices": False},
                    {"id": "y", "query": "Cyberpunk 2077", "stripPrices": True},
                ]
            },
            cookies=cookie,
            timeout=10,
        )
        assert limited.status_code == 429, limited.text
        assert limited.headers.get("Retry-After")
        assert limited.json()["error"]["code"] == "rate_limited"
        checks.append("public-batch-over-volume: 429 with Retry-After")

        report = {
            "status": "ok",
            "checks": checks,
            "api_port": api_port,
            "web_port": web_port,
            "database": str(database.relative_to(ROOT)),
            "note": "Live Cloudflare Turnstile/siteverify is not exercised; a signed short-lived test cookie is used.",
        }
        (WORK / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        for process in (web_process, api_process):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        api_handle.close()
        web_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
