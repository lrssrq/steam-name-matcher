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

        # First-time PICS enrichment has priority while any pending rows exist.
        # Its first batch records the change baseline before making a product
        # request; incremental/sync work waits until the initial pass is done.
        result = catalog.enrich_pics_batch(active_client, product_loader, guard)
        if result.get("status") not in ("complete",):
            return {"task": "pics_bootstrap", **result}

        # Initial enrichment complete: catch up every change since that saved
        # baseline.  A multi-batch window keeps this priority until finished.
        result = catalog.sync_changes_step(
            active_client,
            product_loader,
            guard,
            app_list_loader=app_list_loader,
        )
        sync_status = result.get("status")
        # Steam generates a small change window almost continuously.  Once a
        # window is fully committed (or there is nothing to do), let this same
        # tick continue to lower priorities; otherwise first-time enrichment
        # would be starved forever by priority 2.
        if sync_status not in ("up_to_date", "updated") or (
            sync_status == "updated" and result.get("remaining", 0) > 0
        ):
            return {"task": "incremental", **result}

        # Individual compensation due items.
        result = catalog.retry_pending_step(active_client, product_loader, guard)
        if result.get("status") not in ("idle", "updated"):
            return {"task": "compensation", **result}

        # Daily GetAppList refresh.
        if _catalog_refresh_due(now):
            return {"task": "catalog_refresh", **catalog.refresh_base_catalog(app_list_loader)}

        # Periodic all-app PICS reconciliation.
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
