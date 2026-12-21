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

        calls = {"init": 0, "changes": 0, "reconcile": 0}

        def fake_initialize():
            calls["init"] += 1
            return {"status": "complete", "total": 0, "inserted": 0}

        def fake_reconcile():
            calls["reconcile"] += 1
            return {"status": "skipped", "checked": 0, "changed": 0}

        def fake_changes():
            calls["changes"] += 1
            return {"status": "no_changes", "apps": 0}

        worker.scheduler.initialize_catalog = fake_initialize
        worker.scheduler.reconcile_catalog = fake_reconcile
        worker.scheduler.check_changelist = fake_changes

        def stop_after_one_cycle(_seconds):
            # One reconcile during bootstrap, then one more at the end of the
            # first scheduled loop iteration.
            assert calls == {"init": 1, "changes": 1, "reconcile": 2}, calls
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
