"""Single worker: base catalog first, then background PICS enrichment/sync."""
from __future__ import annotations

import gevent.monkey

gevent.monkey.patch_all()

import logging  # noqa: E402
import time  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import scheduler  # noqa: E402

logger = logging.getLogger(__name__)


def bootstrap() -> dict:
    """Publish a complete GetAppList catalog without waiting for PICS."""
    db.init_db()
    result = scheduler.initialize_base_catalog()
    ready, reason = db.readiness()
    if not ready:
        raise RuntimeError(f"Base catalog readiness check failed: {reason}")
    db.set_state("worker_started_at", str(int(time.time())))
    logger.info("Worker bootstrap complete: %s", result)
    return result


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
        except db.DatabaseFormatError as exc:
            logger.error(
                "Unsupported catalog database format; refusing to modify it: %s",
                exc,
            )
            raise SystemExit(2) from exc
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Base catalog bootstrap failed; search stays unavailable and retry follows in %.0fs",
                startup_delay,
            )
            time.sleep(startup_delay)

    logger.info(
        "Catalog base is search-ready; PICS enrichment and sync continue in background"
    )
    while True:
        try:
            result = scheduler.run_once()
            if result.get("task") not in ("idle", "cooldown"):
                logger.info("Scheduled PICS step: %s", result)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.exception(
                "Scheduled PICS step failed; base search remains available"
            )
        time.sleep(config.SYNC_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
