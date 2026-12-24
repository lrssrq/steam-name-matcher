from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _env(database: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["DATABASE"] = str(database)
    env["SYNC_INTERVAL_SECONDS"] = "1"
    env["STEAM_RETRIES"] = "0"
    env["PICS_DIAGNOSTICS"] = "false"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    return env


def test_worker_bootstrap_publishes_base_catalog_without_pics(tmp_path):
    database = tmp_path / "worker.db"
    code = textwrap.dedent(
        """
        import catalog
        import db
        import logging
        import scheduler
        from steam_api import AppList
        import worker

        logging.basicConfig(level=logging.INFO)
        scheduler.initialize_base_catalog = lambda: catalog.bootstrap_base_catalog(
            lambda: AppList([(10, "Game Ten"), (20, "Game Twenty")])
        )
        result = worker.bootstrap()
        print("RESULT", result["status"], result["total"])
        print("READINESS", db.readiness())
        print("PICS_COUNTS", db.get_pics_counts())
        print("SERVICE_READY", db.get_state("service_ready"))
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=_env(database),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined = completed.stdout + completed.stderr
    assert completed.returncode == 0, combined
    assert "Worker bootstrap complete" in combined
    assert "RESULT ready 2" in combined
    assert "READINESS (True, 'ready')" in combined
    assert "PICS_COUNTS {'pending': 2, 'complete': 0, 'unavailable': 0, 'retry': 0}" in combined
    assert "SERVICE_READY 1" in combined


def test_worker_failed_base_catalog_does_not_mark_ready(tmp_path):
    database = tmp_path / "failed-base.db"
    code = textwrap.dedent(
        """
        import db
        import scheduler
        import worker

        def fail():
            raise RuntimeError("simulated GetAppList failure")

        scheduler.initialize_base_catalog = fail
        try:
            worker.bootstrap()
        except RuntimeError as exc:
            print("BOOTSTRAP_FAILED", exc)
        print("READINESS", db.readiness())
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=_env(database),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined = completed.stdout + completed.stderr
    assert completed.returncode == 0, combined
    assert "BOOTSTRAP_FAILED simulated GetAppList failure" in combined
    assert "READINESS (False, 'catalog_not_ready')" in combined


def test_worker_exits_without_modifying_an_incompatible_database(tmp_path):
    database = tmp_path / "old-format.db"
    conn = sqlite3.connect(database)
    try:
        conn.executescript(
            """
            CREATE TABLE apps (app_id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO apps (app_id, name) VALUES (620, 'Legacy Portal');
            INSERT INTO state (key, value) VALUES ('schema_version', '4');
            """
        )
        conn.commit()
    finally:
        conn.close()
    completed = subprocess.run(
        [sys.executable, "-c", "import worker; worker.main()"],
        cwd=ROOT,
        env=_env(database),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined = completed.stdout + completed.stderr
    assert completed.returncode == 2, combined
    assert "Unsupported catalog database format" in combined
    conn = sqlite3.connect(database)
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "pending_products" not in tables
        assert conn.execute("SELECT name FROM apps WHERE app_id = 620").fetchone()[0] == "Legacy Portal"
        assert conn.execute(
            "SELECT value FROM state WHERE key = 'schema_version'"
        ).fetchone()[0] == "4"
    finally:
        conn.close()
