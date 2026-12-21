import logging
from apscheduler.schedulers.background import BackgroundScheduler
from steam_utils import _create_client, get_change_number, get_changes_since, get_product_info
from db import get_state, set_state, insert_app
import config

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler()
_client = None


def _get_persistent_client():
    global _client
    if _client is None or not _client.connected:
        _client = _create_client()
    return _client


def check_changelist():
    client = _get_persistent_client()

    prev = get_state("change_number")
    current = get_change_number(client=client)

    if not current:
        return

    if not prev:
        set_state("change_number", str(current))
        return

    prev_int = int(prev)
    current_int = int(current)

    if prev_int == current_int:
        return

    changes = get_changes_since(prev_int, client=client)
    if not changes or not changes.get("apps"):
        set_state("change_number", str(current))
        return

    apps = changes["apps"]
    for i in range(0, len(apps), config.CHUNK_SIZE):
        chunk = apps[i : i + config.CHUNK_SIZE]
        try:
            results = get_product_info(chunk, client=client)
            for app_id, data in results.items():
                insert_app(app_id, data["name"], data["names"], current_int)
        except Exception:
            logger.warning("Failed to update chunk at %s", i, exc_info=True)

    set_state("change_number", str(current))
    logger.info("Updated %d apps to change %d", len(apps), current_int)


def start():
    scheduler.add_job(
        check_changelist, "interval", seconds=15, id="changelist",
        max_instances=1, misfire_grace_time=10,
    )
    scheduler.start()
    logger.info("Scheduler started")
