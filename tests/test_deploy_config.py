from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import backup_sqlite
import config
import db

ROOT = Path(__file__).resolve().parents[1]


def _compose() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))


def test_compose_has_exactly_web_api_worker_and_only_web_publishes_a_loopback_port():
    compose = _compose()
    assert compose["name"] == "steam-name-matcher"
    services = compose["services"]
    assert set(services) == {"web", "api", "worker"}
    assert services["worker"]["image"] == "ghcr.io/lrssrq/steam-name-matcher-backend:${IMAGE_TAG:-latest}"
    assert services["api"]["image"] == services["worker"]["image"]
    assert services["web"]["image"] == "ghcr.io/lrssrq/steam-name-matcher-web:${IMAGE_TAG:-latest}"

    assert services["web"]["ports"] == ["127.0.0.1:${WEB_PORT:-3000}:3000"]
    assert "ports" not in services["api"]
    assert services["api"]["expose"] == ["5000"]
    assert "ports" not in services["worker"]
    assert services["worker"]["environment"]["DATABASE"] == "/data/steam_names.db"
    assert services["api"]["environment"]["DATABASE"] == "/data/steam_names.db"
    assert services["worker"]["volumes"] == ["catalog-data:/data"]
    assert services["api"]["volumes"] == ["catalog-data:/data"]
    assert services["worker"]["logging"]["driver"] == "json-file"
    assert services["worker"]["logging"]["options"]["max-size"] == "20m"
    assert services["worker"]["logging"]["options"]["max-file"] == "5"
    assert "catalog-data" in compose["volumes"]


def test_database_format_uses_the_renamed_project():
    assert db.DATABASE_FORMAT == "steam-name-matcher-catalog-v2"
    assert db.SCHEMA_VERSION == "5"


def test_compose_separates_entries_and_waits_for_readiness():
    services = _compose()["services"]
    assert services["worker"]["command"] == ["python", "-u", "worker.py"]
    assert services["api"]["command"] == ["sh", "start.sh"]
    assert services["web"]["build"]["context"] == "./frontend"
    assert services["worker"]["build"]["context"] == "./backend"
    assert services["api"]["build"]["context"] == "./backend"
    assert services["worker"]["environment"] == services["api"]["environment"]
    assert services["api"]["depends_on"]["worker"]["condition"] == "service_started"
    assert services["web"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert services["web"]["environment"]["BACKEND_URL"] == "http://api:5000"
    assert services["web"]["environment"]["TRUST_PROXY"] == "true"
    assert services["web"]["environment"]["CLIENT_IP_HEADER"] == "x-real-ip"
    for key in (
        "INTERNAL_API_TOKEN",
        "TURNSTILE_SITE_KEY",
        "TURNSTILE_SECRET_KEY",
        "TURNSTILE_EXPECTED_HOSTNAME",
        "SESSION_SECRET",
    ):
        assert ":?" in services["web"]["environment"][key]
    assert ":?" in services["api"]["environment"]["INTERNAL_API_TOKEN"]


def test_only_the_worker_entrypoint_runs_catalog_initialization_or_scheduling():
    app_source = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    start_script = (ROOT / "backend" / "start.sh").read_text(encoding="utf-8")
    worker_source = (ROOT / "backend" / "worker.py").read_text(encoding="utf-8")
    init_source = (ROOT / "backend" / "init_db.py").read_text(encoding="utf-8")
    scheduler_source = (ROOT / "backend" / "scheduler.py").read_text(encoding="utf-8")

    assert "import scheduler" not in app_source
    assert "start_scheduler" not in app_source
    assert "init_db" not in start_script
    assert "scheduler_daemon" not in start_script
    assert not (ROOT / "backend" / "scheduler_daemon.py").exists()
    assert "scheduler.py" not in start_script
    assert "&" not in start_script.split("set -eu", 1)[1].split("exec gunicorn", 1)[0]
    assert "initialize_base_catalog" in worker_source
    assert "run_once" in worker_source
    assert "BackgroundScheduler" not in scheduler_source
    for source in (worker_source, init_source, scheduler_source):
        assert "input(" not in source


def test_dockerfiles_run_as_non_root_and_use_the_expected_build_layout():
    backend_dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    frontend_dockerfile = (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER app" in backend_dockerfile
    assert "DATABASE=/data/steam_names.db" in backend_dockerfile
    assert "start.sh" in backend_dockerfile
    assert "AS runner" in frontend_dockerfile
    assert "USER nextjs" in frontend_dockerfile
    assert ".next/standalone" in frontend_dockerfile
    assert "node\", \"server.js" in frontend_dockerfile


def test_nginx_example_overwrites_client_ip_and_never_proxies_directly_to_python():
    nginx = (ROOT / "deploy" / "nginx" / "steam-name-matcher.conf").read_text(
        encoding="utf-8"
    )
    assert "proxy_pass http://steam_name_matcher_web;" in nginx
    assert "server 127.0.0.1:3000;" in nginx
    assert "proxy_set_header X-Real-IP $remote_addr;" in nginx
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in nginx
    assert ":5000" not in nginx
    assert "proxy_pass http://127.0.0.1:5000" not in nginx
    assert "limit_req zone=sn_web" in nginx


def test_env_example_has_all_required_names_without_prefilled_secrets():
    values: dict[str, str] = {}
    for raw in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    for required in (
        "TURNSTILE_SITE_KEY",
        "TURNSTILE_SECRET_KEY",
        "TURNSTILE_EXPECTED_HOSTNAME",
        "SESSION_SECRET",
        "INTERNAL_API_TOKEN",
    ):
        assert required in values
        assert values[required] == ""
    assert values["RATE_LIMIT_QUERIES"] == "120"
    assert values["RATE_LIMIT_WINDOW_SECONDS"] == "60"
    assert values["MAX_LINES"] == "100"
    assert values["SEARCH_BATCH_SIZE"] == "25"
    assert values["USE_PROXY"] == "false"
    assert values["IMAGE_TAG"] == "latest"
    for key in (
        "CATALOG_WRITE_BATCH_SIZE",
        "CATALOG_REFRESH_INTERVAL_SECONDS",
        "PICS_APPIDS_PER_MINUTE",
        "PICS_MIN_REQUEST_INTERVAL_SECONDS",
        "PICS_QUALITY_MIN_BATCH_SIZE",
        "PICS_COOLDOWN_INITIAL_SECONDS",
        "PICS_RECOVERY_PROBE_SIZE",
        "PICS_DIAGNOSTICS",
        "PICS_DIAGNOSTIC_SAMPLE_SIZE",
    ):
        assert key in values
    assert values["PICS_LOG_DIR"] == "/data/logs"
    services = _compose()["services"]
    assert services["worker"]["environment"]["PICS_LOG_DIR"] == "${PICS_LOG_DIR:-/data/logs}"
    assert "CHUNK_SIZE" not in values
    assert "PENDING_PRODUCT_PARK_AFTER" not in values


def test_ci_publishes_both_images_to_ghcr_on_release_and_manual_dispatch():
    workflow_path = ROOT / ".github" / "workflows" / "publish-images.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    # PyYAML treats "on" as a boolean key; accept the original YAML event name.
    triggers = workflow.get("on") or workflow.get(True)
    assert "published" in triggers["release"]["types"]
    assert "workflow_dispatch" in triggers
    assert workflow["permissions"]["packages"] == "write"
    assert set(workflow["jobs"]) == {"backend", "web"}
    sources = workflow_path.read_text(encoding="utf-8")
    assert "ghcr.io/lrssrq/steam-name-matcher-backend" in sources
    assert "ghcr.io/lrssrq/steam-name-matcher-web" in sources
    assert "docker/login-action@v3" in sources
    assert "docker/build-push-action@v6" in sources
    assert "secrets.GITHUB_TOKEN" in sources
    assert "type=sha" not in sources
    assert "github.event.release.tag_name" in sources


def test_online_backup_is_consistent_does_not_overwrite_and_reports_counts(catalog, tmp_path):
    output = tmp_path / "backups" / "steam_names-test.db"
    report = backup_sqlite.backup_database(config.DATABASE, output)
    source_count = db.count_apps()
    conn = db.get_conn(readonly=True)
    try:
        localized_count = conn.execute(
            "SELECT COUNT(*) FROM app_localized_names"
        ).fetchone()[0]
    finally:
        conn.close()

    assert report["status"] == "ok"
    assert report["integrity_check"] == "ok"
    assert report["apps"] == source_count
    assert report["localized_names"] == localized_count
    assert report["state"]["schema_version"] == db.SCHEMA_VERSION
    assert report["state"]["fts_version"] == db.FTS_VERSION
    assert report["bytes"] == output.stat().st_size

    with pytest.raises(FileExistsError):
        backup_sqlite.backup_database(config.DATABASE, output)
    # A refused overwrite must leave the original backup untouched.
    assert output.is_file()
    assert not list(output.parent.glob(f".{output.name}.*.partial"))

    restored = pytest.importorskip("sqlite3").connect(str(output))
    try:
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert restored.execute("SELECT name FROM apps WHERE app_id = 620").fetchone()[0] == "Portal 2"
    finally:
        restored.close()
