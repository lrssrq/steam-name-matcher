"""Two-phase catalog management: GetAppList base directory and PICS enrichment."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Callable

import config
import db
import pics_diagnostics
import steam_api
import steam_pics
from pics_guard import get_guard

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_app_list(raw) -> list[tuple[int, str]]:
    entries = getattr(raw, "entries", None)
    if entries is None:
        entries = raw
    result: list[tuple[int, str]] = []
    seen: set[int] = set()
    for item in entries:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            raw_id, raw_name = item[0], item[1]
            name = raw_name.strip() if isinstance(raw_name, str) else ""
        else:
            raw_id, name = item, ""
        app_id = int(raw_id)
        if app_id in seen:
            continue
        seen.add(app_id)
        result.append((app_id, name))
    return result


def _fetch_app_list(loader: Callable | None = None) -> list[tuple[int, str]]:
    source = loader or steam_api.get_app_list
    attempts = config.STEAM_RETRIES + 1
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            entries = _normalize_app_list(source())
            if not entries:
                raise steam_pics.SteamRequestError("Steam app-list request returned zero apps")
            return entries
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            last_error = exc
            logger.warning(
                "Steam app-list request failed (attempt %d/%d): %s",
                attempt + 1,
                attempts,
                exc,
            )
            if attempt + 1 < attempts:
                time.sleep(config.STEAM_RETRY_BACKOFF_SECONDS * (2**attempt))
    raise steam_pics.SteamRequestError(
        f"Steam app-list request failed after {attempts} attempts"
    ) from last_error


def ensure_base_catalog(loader: Callable | None = None) -> dict:
    db.init_db()
    if db.readiness()[0]:
        return {"status": "ready", "reused": True, "total": db.count_apps()}
    if db.get_state("catalog_status") == "ready" and db.count_apps() > 0:
        repaired_fts = db.ensure_fts()
        if db.validate_fts():
            db.set_state("service_ready", "1")
            if db.readiness()[0]:
                return {
                    "status": "ready",
                    "reused": True,
                    "fts_rebuilt": repaired_fts,
                    "total": db.count_apps(),
                }
    return bootstrap_base_catalog(loader)


def bootstrap_base_catalog(loader: Callable | None = None) -> dict:
    """Build the complete searchable store-name directory from GetAppList."""
    db.init_db()
    entries = _fetch_app_list(loader)
    db.set_states({"catalog_status": "building", "service_ready": "0"})
    db.reset_catalog_for_rebuild()
    written = 0
    size = config.CATALOG_WRITE_BATCH_SIZE
    for start in range(0, len(entries), size):
        written += db.apply_catalog_entries(entries[start : start + size])
    fts_rows = db.rebuild_fts()
    if db.count_apps() != len(entries) or fts_rows != len(entries):
        raise RuntimeError("Base catalog row/FTS count mismatch")
    if not db.validate_fts():
        raise RuntimeError("Base catalog FTS validation failed")
    now = int(time.time())
    db.set_states(
        {
            "catalog_status": "ready",
            "catalog_total": str(len(entries)),
            "catalog_updated_at": str(now),
            "service_ready": "1",
            "pics_status": "pending",
            "pics_cursor": "0",
            "pics_total": str(len(entries)),
            "pics_guard_state": "NORMAL",
            "pics_cooldown_until": "0",
            "pics_cooldown_count": "0",
            "pics_recovery_healthy_batches": "0",
            "pics_last_failure_reason": "",
            "pics_last_valid_ratio": "0",
            "pics_next_allowed_at": "0",
            "reconcile_cursor": "0",
            "reconcile_completed_at": "0",
            "change_number": "",
            "sync_target_change_number": "",
            "sync_window_app_ids": "[]",
            "sync_window_started_at": "",
            "last_sync_result": "",
            "last_sync_error": "",
        }
    )
    logger.info("Catalog base ready: %d apps from GetAppList", len(entries))
    return {
        "status": "ready",
        "total": len(entries),
        "inserted": written,
        "fts_rows": fts_rows,
    }


def refresh_base_catalog(loader: Callable | None = None) -> dict:
    """Refresh store names/app IDs from a fully validated GetAppList response."""
    db.init_db()
    before = db.get_all_app_ids()
    entries = _fetch_app_list(loader)
    written = 0
    size = config.CATALOG_WRITE_BATCH_SIZE
    for start in range(0, len(entries), size):
        written += db.apply_catalog_entries(entries[start : start + size])
    fts_rows = db.rebuild_fts()
    if db.count_apps() != fts_rows or not db.validate_fts():
        raise RuntimeError("Catalog refresh FTS validation failed")
    after = db.get_all_app_ids()
    now = int(time.time())
    db.set_states(
        {
            "catalog_status": "ready",
            "catalog_total": str(len(entries)),
            "catalog_updated_at": str(now),
            "pics_total": str(db.count_apps()),
        }
    )
    counts = db.get_pics_counts()
    if counts["pending"] > 0 and db.get_state("pics_status") == "complete":
        db.set_state("pics_status", "pending")
    return {
        "status": "updated",
        "total": len(entries),
        "written": written,
        "added": len(after - before),
        "fts_rows": fts_rows,
    }


def ensure_change_baseline(client) -> int:
    raw = db.get_state("change_number")
    if raw is None or raw == "":
        baseline = steam_pics.get_change_number(client=client)
        db.set_state("change_number", str(baseline))
        return baseline
    return int(raw)


def _fetch_batch(
    ids: list[int], client, product_loader: Callable | None, guard
) -> tuple[dict, float]:
    waited = guard.reserve(len(ids))
    if product_loader is None:
        batch = steam_pics.get_product_batch(client, ids)
    else:
        batch = product_loader(ids, client)
    diag = dict(batch.get("diagnostics") or {})
    diag["rate_wait_ms"] = int(waited * 1000)
    try:
        if not hasattr(client, "_pics_session_started_at"):
            client._pics_session_started_at = time.monotonic()
            client._pics_session_requested_appids = 0
            client._pics_total_requested_appids = 0
        client._pics_session_requested_appids += len(ids)
        client._pics_total_requested_appids += len(ids)
        diag.setdefault("cm_node", str(getattr(client, "current_server_addr", "") or ""))
        diag.setdefault(
            "session_duration",
            int(time.monotonic() - client._pics_session_started_at),
        )
        diag.setdefault(
            "session_requested_appids", int(client._pics_session_requested_appids)
        )
        diag.setdefault(
            "total_requested_appids", int(client._pics_total_requested_appids)
        )
    except (AttributeError, TypeError):
        pass
    return batch, waited


def _updates_for_batch(
    ids: list[int], batch: dict, level: str, *, operation: str, change_number: int | None
) -> list[dict]:
    classifications = batch.get("classifications") or {}
    records = batch.get("apps") or {}
    updates: list[dict] = []
    allow_unavailable = (
        level == "HEALTHY"
        or len(ids) < config.PICS_QUALITY_MIN_BATCH_SIZE
        or operation == "compensation"
    )
    for app_id in ids:
        classification = classifications.get(app_id, "omitted")
        if classification == "valid":
            record = records.get(app_id) or {}
            updates.append(
                {
                    "app_id": app_id,
                    "status": "complete",
                    "pics_name": record.get("name", ""),
                    "names": record.get("names") or {},
                    "change_number": change_number,
                }
            )
        elif classification in ("malformed_vdf", "omitted") or not allow_unavailable:
            updates.append(
                {
                    "app_id": app_id,
                    "status": "retry",
                    "last_error": classification,
                    "change_number": change_number,
                }
            )
        else:
            updates.append(
                {
                    "app_id": app_id,
                    "status": "unavailable",
                    "last_error": classification,
                    "change_number": change_number,
                }
            )
    return updates


def probe_pics(client, product_loader: Callable | None = None, guard=None) -> dict:
    guard = guard or get_guard()
    ids = db.get_pics_healthy_sample_ids(config.PICS_RECOVERY_PROBE_SIZE)
    if not ids:
        seconds = guard.enter_cooldown("no healthy PICS samples available for probe")
        return {"status": "cooldown", "cooldown_seconds": seconds, "level": "CRITICAL"}
    guard.begin_probe()
    batch, waited = _fetch_batch(ids, client, product_loader, guard)
    decision = guard.record_probe(batch.get("diagnostics") or {})
    pics_diagnostics.record_batch(
        dict(batch.get("diagnostics") or {}, rate_wait_ms=int(waited * 1000)),
        operation="probe",
        level=decision["level"],
        action=decision["action"],
        cooldown_seconds=decision.get("cooldown_seconds"),
    )
    return {
        "status": decision["action"],
        "level": decision["level"],
        "cooldown_seconds": decision.get("cooldown_seconds", 0),
        "valid_ratio": decision.get("ratio", 0),
    }


def enrich_pics_batch(
    client,
    product_loader: Callable | None = None,
    guard=None,
) -> dict:
    guard = guard or get_guard()
    if guard.is_cooldown_active():
        return {"status": "cooldown", "cooldown_seconds": guard.cooldown_remaining()}
    if guard.needs_probe():
        return probe_pics(client, product_loader, guard)
    ids = db.get_pics_pending_ids(config.PRODUCT_INFO_BATCH_SIZE)
    if not ids:
        db.set_state("pics_status", "complete")
        return {"status": "complete", "processed": 0, "remaining": 0}
    ensure_change_baseline(client)
    batch, waited = _fetch_batch(ids, client, product_loader, guard)
    diag = dict(batch.get("diagnostics") or {}, rate_wait_ms=int(waited * 1000))
    decision = guard.evaluate_batch(diag, operation="bootstrap")
    pics_diagnostics.record_batch(
        diag,
        operation="bootstrap",
        level=decision["level"],
        action=decision["action"],
        cooldown_seconds=decision.get("cooldown_seconds"),
    )
    if decision["action"] != "commit":
        return {
            "status": decision["action"],
            "level": decision["level"],
            "cooldown_seconds": decision.get("cooldown_seconds", 0),
            "remaining": len(ids),
        }
    updates = _updates_for_batch(ids, batch, decision["level"], operation="bootstrap", change_number=None)
    db.commit_pics_results(updates)
    counts = db.get_pics_counts()
    remaining = counts["pending"]
    db.set_states(
        {
            "pics_cursor": str(max(ids)),
            "pics_total": str(db.count_apps()),
            "pics_status": "running" if remaining else "complete",
        }
    )
    if not remaining and db.get_state("reconcile_completed_at") in (None, "", "0"):
        db.set_state("reconcile_completed_at", str(int(time.time())))
    return {
        "status": "updated",
        "level": decision["level"],
        "processed": len(updates),
        "remaining": remaining,
        "valid_ratio": decision.get("ratio", 0),
    }


def _load_sync_window() -> tuple[int, list[int]] | None:
    raw_target = db.get_state("sync_target_change_number") or ""
    raw_ids = db.get_state("sync_window_app_ids") or ""
    if not raw_target or not raw_ids:
        return None
    try:
        target = int(raw_target)
        ids = [int(app_id) for app_id in json.loads(raw_ids)]
    except (TypeError, ValueError, json.JSONDecodeError):
        logger.warning("Discarding malformed persisted incremental sync window")
        return None
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return None
    return target, unique_ids


def _finish_sync_window(target: int) -> None:
    db.set_states(
        {
            "change_number": str(target),
            "sync_target_change_number": "",
            "sync_window_app_ids": "[]",
            "sync_window_started_at": "",
            "last_sync_success_at": _now_iso(),
            "last_sync_result": "updated",
            "last_sync_error": "",
        }
    )


def sync_changes_step(
    client,
    product_loader: Callable | None = None,
    guard=None,
    app_list_loader: Callable | None = None,
) -> dict:
    guard = guard or get_guard()
    if guard.is_cooldown_active():
        return {"status": "cooldown", "cooldown_seconds": guard.cooldown_remaining()}
    if guard.needs_probe():
        return probe_pics(client, product_loader, guard)
    current = ensure_change_baseline(client)
    window = _load_sync_window()
    if window is None:
        changes = steam_pics.get_changes_since(current, client=client)
        target = int(changes.get("current_change_number", current))
        if changes.get("force_full_update") or changes.get("force_full_app_update"):
            refresh_base_catalog(app_list_loader)
            db.set_state("reconcile_cursor", "0")
            db.set_state("reconcile_completed_at", "0")
            _finish_sync_window(target)
            logger.info("Forced catalog refresh requested by Steam at change %d", target)
            return {"status": "force_refresh", "change_number": target}
        apps = list(dict.fromkeys(int(app_id) for app_id in changes.get("apps", [])))
        if not apps:
            _finish_sync_window(target)
            return {"status": "up_to_date", "change_number": target}
        # A Steam change window is fixed once captured.  The target number can
        # keep moving while batches are processed; every AppID from this
        # window must be handled before the global cursor may advance.
        db.set_states(
            {
                "sync_target_change_number": str(target),
                "sync_window_app_ids": json.dumps(apps, separators=(",", ":")),
                "sync_window_started_at": _now_iso(),
                "last_sync_result": "running",
                "last_sync_error": "",
            }
        )
        logger.info(
            "Incremental sync window started target=%d apps=%d from=%d",
            target,
            len(apps),
            current,
        )
    else:
        target, apps = window

    pending = db.get_apps_pending_change_sync(apps, target, config.PRODUCT_INFO_BATCH_SIZE)
    if not pending:
        _finish_sync_window(target)
        return {"status": "updated", "change_number": target, "processed": 0}

    batch, waited = _fetch_batch(pending, client, product_loader, guard)
    diag = dict(batch.get("diagnostics") or {}, rate_wait_ms=int(waited * 1000))
    decision = guard.evaluate_batch(diag, operation="incremental")
    pics_diagnostics.record_batch(
        diag,
        operation="incremental",
        level=decision["level"],
        action=decision["action"],
        cooldown_seconds=decision.get("cooldown_seconds"),
    )
    if decision["action"] != "commit":
        return {
            "status": decision["action"],
            "level": decision["level"],
            "cooldown_seconds": decision.get("cooldown_seconds", 0),
            "change_number": int(db.get_state("change_number") or current),
        }
    updates = _updates_for_batch(
        pending,
        batch,
        decision["level"],
        operation="incremental",
        change_number=target,
    )
    db.commit_pics_results(updates)
    pending_after = db.get_apps_pending_change_sync(apps, target, len(apps))
    if not pending_after:
        _finish_sync_window(target)
    return {
        "status": "updated",
        "level": decision["level"],
        "processed": len(updates),
        "remaining": len(pending_after),
        "change_number": target,
    }


def retry_pending_step(
    client, product_loader: Callable | None = None, guard=None
) -> dict:
    guard = guard or get_guard()
    if guard.is_cooldown_active():
        return {"status": "cooldown", "cooldown_seconds": guard.cooldown_remaining()}
    if guard.needs_probe():
        return probe_pics(client, product_loader, guard)
    ids = db.get_due_pending_product_ids(config.PRODUCT_INFO_BATCH_SIZE)
    if not ids:
        return {"status": "idle", "processed": 0}
    batch, waited = _fetch_batch(ids, client, product_loader, guard)
    diag = dict(batch.get("diagnostics") or {}, rate_wait_ms=int(waited * 1000))
    decision = guard.evaluate_batch(diag, operation="compensation")
    pics_diagnostics.record_batch(
        diag,
        operation="compensation",
        level=decision["level"],
        action=decision["action"],
        cooldown_seconds=decision.get("cooldown_seconds"),
    )
    if decision["action"] != "commit":
        return {
            "status": decision["action"],
            "level": decision["level"],
            "cooldown_seconds": decision.get("cooldown_seconds", 0),
        }
    updates = _updates_for_batch(
        ids, batch, decision["level"], operation="compensation", change_number=None
    )
    db.commit_pics_results(updates)
    return {
        "status": "updated",
        "level": decision["level"],
        "processed": len(updates),
        "remaining": db.count_pending_products(),
    }


def reconcile_step(
    client, product_loader: Callable | None = None, guard=None
) -> dict:
    guard = guard or get_guard()
    if db.get_pics_counts()["pending"] > 0:
        return {"status": "waiting_pics", "processed": 0}
    if guard.is_cooldown_active():
        return {"status": "cooldown", "cooldown_seconds": guard.cooldown_remaining()}
    if guard.needs_probe():
        return probe_pics(client, product_loader, guard)
    try:
        cursor = int(db.get_state("reconcile_cursor") or 0)
    except ValueError:
        cursor = 0
    ids = db.get_app_ids_after(cursor, config.PRODUCT_INFO_BATCH_SIZE)
    if not ids:
        db.set_states(
            {
                "reconcile_cursor": "0",
                "reconcile_completed_at": str(int(time.time())),
            }
        )
        return {"status": "complete", "processed": 0}
    batch, waited = _fetch_batch(ids, client, product_loader, guard)
    diag = dict(batch.get("diagnostics") or {}, rate_wait_ms=int(waited * 1000))
    decision = guard.evaluate_batch(diag, operation="reconcile")
    pics_diagnostics.record_batch(
        diag,
        operation="reconcile",
        level=decision["level"],
        action=decision["action"],
        cooldown_seconds=decision.get("cooldown_seconds"),
    )
    if decision["action"] != "commit":
        return {
            "status": decision["action"],
            "level": decision["level"],
            "cooldown_seconds": decision.get("cooldown_seconds", 0),
        }
    updates = _updates_for_batch(
        ids, batch, decision["level"], operation="reconcile", change_number=None
    )
    db.commit_pics_results(updates)
    db.set_state("reconcile_cursor", str(max(ids)))
    return {
        "status": "updated",
        "level": decision["level"],
        "processed": len(updates),
        "reconcile_cursor": max(ids),
    }
