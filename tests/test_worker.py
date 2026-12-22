from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_worker_main_boots_logs_and_runs_one_sync_cycle(tmp_path):
    """Exercise the real entrypoint in a subprocess without Steam network.

    worker.py applies gevent monkey-patching at import time, so keep it out of
    the main pytest process.  Replacing only the network-facing scheduler
    routines lets this regression test catch missing names in worker.py's
    logging/bootstrap path (the original ``NameError: logger`` defect).
    """
    database = tmp_path / "worker.db"
    env = os.environ.copy()
    env["DATABASE"] = str(database)
    env["SYNC_INTERVAL_SECONDS"] = "1"
    env["STEAM_RETRIES"] = "0"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    code = textwrap.dedent(
        """
        import worker
        import db
        from gevent.timeout import Timeout

        calls = {"init": 0, "changes": 0, "reconcile": 0}
        boot_attempts = {"count": 0}
        real_bootstrap = worker.bootstrap

        def fake_initialize():
            calls["init"] += 1
            db.upsert_apps([(620, "Portal 2", {"english": "Portal 2"})])
            return {"status": "complete", "total": 1, "inserted": 1}

        def fake_reconcile():
            calls["reconcile"] += 1
            return {"status": "skipped", "checked": 0, "changed": 0}

        def fake_changes():
            calls["changes"] += 1
            return {"status": "no_changes", "apps": 0}

        worker.scheduler.initialize_catalog = fake_initialize
        worker.scheduler.reconcile_catalog = fake_reconcile
        worker.scheduler.check_changelist = fake_changes
        worker.scheduler.get_change_number = lambda client=None: 100
        worker.scheduler._get_persistent_client = lambda: object()

        def timeout_once_then_bootstrap():
            boot_attempts["count"] += 1
            if boot_attempts["count"] == 1:
                raise Timeout(15)
            return real_bootstrap()

        worker.bootstrap = timeout_once_then_bootstrap

        sleeps = {"count": 0}

        def stop_after_one_cycle(_seconds):
            sleeps["count"] += 1
            if sleeps["count"] == 1:
                return
            # One reconcile and one catch-up check during bootstrap, then one
            # more of each at the end of the first scheduled loop iteration.
            assert calls == {"init": 1, "changes": 2, "reconcile": 2}, calls
            raise SystemExit(0)

        worker.time.sleep = stop_after_one_cycle
        worker.main()
        """
    )

    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined = completed.stdout + completed.stderr

    assert completed.returncode == 0, combined
    assert "NameError" not in combined
    assert "Steam catalog worker starting" in combined
    assert "Worker bootstrap failed" in combined
    assert "Worker bootstrap complete" in combined
    assert "Scheduled sync result" in combined

    conn = sqlite3.connect(database)
    try:
        ready = conn.execute(
            "SELECT value FROM state WHERE key = 'service_ready'"
        ).fetchone()
    finally:
        conn.close()
    assert ready == ("1",)


def test_worker_bootstrap_refuses_to_mark_an_empty_catalog_ready(tmp_path):
    database = tmp_path / "empty-worker.db"
    env = os.environ.copy()
    env["DATABASE"] = str(database)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    code = textwrap.dedent(
        """
        import worker

        worker.scheduler.initialize_catalog = lambda: {
            "status": "complete", "total": 2, "inserted": 0
        }
        worker.scheduler.reconcile_catalog = lambda: {
            "status": "skipped", "checked": 0, "changed": 0
        }
        worker.scheduler.get_change_number = lambda client=None: 100
        worker.scheduler._get_persistent_client = lambda: object()

        try:
            worker.bootstrap()
        except RuntimeError as exc:
            print("BOOTSTRAP_REFUSED", exc)
        else:
            raise SystemExit(2)

        import db
        print("READINESS", db.readiness())
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined = completed.stdout + completed.stderr

    assert completed.returncode == 0, combined
    assert "BOOTSTRAP_REFUSED" in combined
    assert "zero usable apps" in combined
    assert "READINESS (False, 'initializing')" in combined

    conn = sqlite3.connect(database)
    try:
        assert conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        flag = conn.execute(
            "SELECT value FROM state WHERE key = 'service_ready'"
        ).fetchone()
        assert flag is None or flag[0] != "1"
    finally:
        conn.close()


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

    env = os.environ.copy()
    env["DATABASE"] = str(database)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    completed = subprocess.run(
        [sys.executable, "-c", "import worker; worker.main()"],
        cwd=ROOT,
        env=env,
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
        assert conn.execute(
            "SELECT value FROM state WHERE key = 'service_ready'"
        ).fetchone() is None
    finally:
        conn.close()
