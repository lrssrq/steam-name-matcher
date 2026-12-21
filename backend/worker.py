"""Single worker process: migrations, bootstrap, reconciliation, and PICS sync.

Start exactly one instance of this process (Compose does so).  It is the only
component that writes the shared SQLite volume in normal operation.
"""
from __future__ import annotations

import gevent.monkey

gevent.monkey.patch_all()

import logging  # noqa: E402
import sqlite3  # noqa: E402
import time  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import scheduler  # noqa: E402

logger = logging.getLogger(__name__)


def _inspect_and_mark_not_ready() -> dict:
    """Read prior metadata and clear readiness before any migration begins."""
    meta = {
        "schema_version": None,
        "had_catalog": False,
        "last_reconcile_completed": None,
    }
    try:
        conn = db.get_conn()
    except sqlite3.Error:
        return meta
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "state" in tables:
            row = conn.execute(
                "SELECT value FROM state WHERE key = 'schema_version'"
            ).fetchone()
            meta["schema_version"] = row["value"] if row else None
            row = conn.execute(
                "SELECT value FROM state WHERE key = 'reconcile_last_completed_at'"
            ).fetchone()
            meta["last_reconcile_completed"] = row["value"] if row else None
            conn.execute(
                """
                INSERT INTO state (key, value) VALUES ('service_ready', '0')
                ON CONFLICT(key) DO UPDATE SET value = '0'
                """
            )
            conn.commit()
        if "apps" in tables:
            meta["had_catalog"] = (
                conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] > 0
            )
    except sqlite3.Error:
        logger.warning("Could not inspect previous catalog metadata", exc_info=True)
    finally:
        conn.close()
    return meta


def bootstrap() -> dict:
    """Reach a consistent, search-ready catalog or raise for a later retry."""
    previous = _inspect_and_mark_not_ready()
    db.init_db()
    rebuilt_fts = db.ensure_fts()

    need_reconcile = bool(
        previous["had_catalog"]
        and (
            previous["schema_version"] != db.SCHEMA_VERSION
            or previous["last_reconcile_completed"] is None
        )
    )
    if need_reconcile:
        db.set_state("reconcile_required", "1")

    # Capture this before GetAppList/full bootstrap.  It is the starting point
    # for catching up changes that occur while the large catalog is loading,
    # and it stays persisted if bootstrap is interrupted and retried.
    baseline_change = scheduler.capture_change_baseline()
    init_result = scheduler.initialize_catalog()
    if not previous["had_catalog"]:
        # A fresh full initialization has just fetched every name.  Existing
        # catalogs instead need the reconciliation pass below because an old
        # worker could have skipped a rename without missing the app ID.
        db.set_state("reconcile_last_completed_at", str(int(time.time())))
    reconcile_result = scheduler.reconcile_catalog()
    if db.count_apps() == 0:
        raise RuntimeError(
            "Catalog bootstrap produced zero usable apps; refusing to mark ready"
        )
    # The app list can be minutes old by the time initialization finishes.
    # Catch up every PICS change since the pre-initialization baseline before
    # opening the service; failures leave service_ready unset and are retried.
    catch_up_result = scheduler.check_changelist()
    db.set_state("service_ready", "1")
    ready, reason = db.readiness()
    if not ready:
        db.set_state("service_ready", "0")
        raise RuntimeError(f"Catalog readiness check failed after bootstrap: {reason}")
    db.set_state("worker_started_at", str(int(time.time())))
    summary = {
        "init": init_result,
        "baseline_change": baseline_change,
        "catch_up": catch_up_result,
        "reconcile": reconcile_result,
        "fts_rebuilt": rebuilt_fts,
        "reconciled_legacy_metadata": need_reconcile,
    }
    logger.info("Worker bootstrap complete: %s", summary)
    return summary


def _set_not_ready_safely() -> None:
    try:
        db.set_state("service_ready", "0")
    except Exception:
        logger.debug("Could not clear service_ready", exc_info=True)


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger.info("Steam catalog worker starting (database=%s)", config.DATABASE)
    startup_delay = max(1.0, min(float(config.SYNC_INTERVAL_SECONDS), 10.0))
    while True:
        try:
            bootstrap()
            break
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Worker bootstrap failed; readiness stays false and retry follows in %.0fs",
                startup_delay,
            )
            _set_not_ready_safely()
            time.sleep(startup_delay)

    logger.info(
        "Worker ready; polling PICS every %.0fs", config.SYNC_INTERVAL_SECONDS
    )
    while True:
        try:
            result = scheduler.check_changelist()
            logger.info("Scheduled sync result: %s", result)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Scheduled PICS sync failed; change_number was not advanced"
            )

        try:
            reconcile_result = scheduler.reconcile_catalog()
            if reconcile_result.get("status") != "skipped":
                logger.info("Scheduled reconciliation result: %s", reconcile_result)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Scheduled reconciliation failed; it will resume from reconcile_cursor"
            )

        try:
            pending_result = scheduler.retry_pending_products()
            if pending_result.get("status") not in ("idle", "waiting"):
                logger.info("Pending product compensation result: %s", pending_result)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Pending product compensation failed; queue retained for retry"
            )

        time.sleep(config.SYNC_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
