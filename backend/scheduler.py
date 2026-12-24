"""Single-session priority scheduler for base catalog and PICS work."""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

import catalog
import config
import db
from pics_guard import PicsGuard, get_guard
from steam_client import client_is_ready

logger = logging.getLogger(__name__)

_client = None


def _get_persistent_client():
    global _client
    if not client_is_ready(_client):
        from steam_client import create_client

        _client = create_client()
    return _client


def _reset_client() -> None:
    global _client
    old = _client
    _client = None
    if old is not None:
        try:
            old.disconnect()
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.debug("Failed to disconnect Steam client", exc_info=True)


def initialize_base_catalog(app_list_loader: Callable | None = None) -> dict:
    """Build/validate the GetAppList directory without needing WebSocket."""
    return catalog.ensure_base_catalog(app_list_loader)


def _catalog_refresh_due(now: float) -> bool:
    try:
        updated = float(db.get_state("catalog_updated_at") or 0)
    except ValueError:
        updated = 0.0
    return now - updated >= config.CATALOG_REFRESH_INTERVAL_SECONDS


def _reconcile_due(now: float) -> bool:
    try:
        completed = float(db.get_state("reconcile_completed_at") or 0)
    except ValueError:
        completed = 0.0
    return completed <= 0 or now - completed >= config.RECONCILE_INTERVAL_SECONDS


def run_once(
    *,
    client=None,
    product_loader: Callable | None = None,
    app_list_loader: Callable | None = None,
    guard: PicsGuard | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Run at most one PICS product batch, honoring priority and cooldown."""
    guard = guard or get_guard()
    now = time.time() if now is None else float(now)
    if not db.readiness()[0]:
        return {"task": "catalog", **catalog.ensure_base_catalog(app_list_loader)}

    if guard.is_cooldown_active():
        if _catalog_refresh_due(now):
            return {"task": "catalog_refresh", **catalog.refresh_base_catalog(app_list_loader)}
        return {"task": "cooldown", "status": "cooldown", "cooldown_seconds": guard.cooldown_remaining()}

    try:
        active_client = client if client is not None else _get_persistent_client()
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        logger.warning("Steam WebSocket client unavailable; base search stays ready: %s", exc)
        return {"task": "connect", "status": "steam_unavailable", "error": str(exc)[:300]}

    try:
        if guard.needs_probe():
            return {"task": "probe", **catalog.probe_pics(active_client, product_loader, guard)}

        # Priority 2: incremental changes from the last safe change number.
        result = catalog.sync_changes_step(
            active_client,
            product_loader,
            guard,
            app_list_loader=app_list_loader,
        )
        if result.get("status") != "up_to_date":
            return {"task": "incremental", **result}

        # Priority 3: individual compensation due items.
        result = catalog.retry_pending_step(active_client, product_loader, guard)
        if result.get("status") != "idle":
            return {"task": "compensation", **result}

        # Priority 4: initial PICS enrichment, one safe batch at a time.
        result = catalog.enrich_pics_batch(active_client, product_loader, guard)
        if result.get("status") not in ("complete",):
            return {"task": "pics_bootstrap", **result}

        # Priority 5: daily GetAppList refresh.
        if _catalog_refresh_due(now):
            return {"task": "catalog_refresh", **catalog.refresh_base_catalog(app_list_loader)}

        # Priority 6: periodic all-app PICS reconciliation.
        if _reconcile_due(now):
            return {
                "task": "reconcile",
                **catalog.reconcile_step(active_client, product_loader, guard),
            }
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        logger.warning("PICS task failed; base catalog remains ready: %s", exc)
        if client is None:
            _reset_client()
        return {"task": "steam_request", "status": "error", "error": str(exc)[:300]}

    return {"task": "idle", "status": "idle"}
