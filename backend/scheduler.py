"""Resumable catalog bootstrap, reconciliation, and reliable PICS updates.

Only the dedicated worker process calls these functions in production.  Each
state transition is persisted only after the corresponding Steam data has been
written successfully.  In particular, a failed product chunk never advances the
catalog change number.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Callable, Iterable

import config
import db
from steam_client import client_is_ready
from steam_utils import (
    SteamRequestError,
    _create_client,
    get_app_list,
    get_change_number,
    get_changes_since,
    get_product_info,
)

logger = logging.getLogger(__name__)

_client = None


class ReconcileMode(StrEnum):
    ROUTINE = "routine"
    FORCE = "force"


class IncompleteProductResponse(SteamRequestError):
    """Steam's response omitted requested app IDs after all retries."""

    def __init__(
        self,
        requested_ids: list[int],
        missing_ids: list[int],
        partial_results: dict | None = None,
    ):
        self.requested_ids = list(requested_ids)
        self.missing_ids = list(missing_ids)
        self.partial_results = dict(partial_results or {})
        preview = ", ".join(str(app_id) for app_id in self.missing_ids[:20])
        if len(self.missing_ids) > 20:
            preview += ", ..."
        super().__init__(
            "Steam product response omitted "
            f"{len(self.missing_ids)} of {len(self.requested_ids)} requested apps "
            f"after retries: {preview}"
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get_persistent_client():
    global _client
    if not client_is_ready(_client):
        _client = _create_client()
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


def _load_app_list(
    loader: Callable[[], Iterable[int]] | None = None,
) -> list[tuple[int, str]]:
    source = loader or get_app_list
    raw = source()
    raw_entries = getattr(raw, "entries", None)
    if raw_entries is None:
        raw_entries = raw
    entries: list[tuple[int, str]] = []
    seen: set[int] = set()
    for item in raw_entries:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            raw_id, raw_name = item[0], item[1]
            name = raw_name.strip() if isinstance(raw_name, str) else ""
        else:
            raw_id, name = item, ""
        app_id = int(raw_id)
        if app_id in seen:
            continue
        seen.add(app_id)
        entries.append((app_id, name))
    return entries


def _invoke_product_loader(
    product_loader: Callable[[list[int], Any], dict] | None,
    app_ids: list[int],
    client: Any,
) -> dict:
    if product_loader is not None:
        return product_loader(app_ids, client)
    return get_product_info(app_ids, client=client)


def _fetch_chunk(
    app_ids: list[int],
    *,
    client: Any = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
) -> dict:
    """Fetch one product chunk with bounded retries; raise if all fail."""
    attempts = (config.STEAM_RETRIES if retries is None else retries) + 1
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            active_client = (
                client if client is not None else _get_persistent_client()
            )
            return _invoke_product_loader(product_loader, app_ids, active_client)
        except BaseException as exc:
            # gevent.timeout.Timeout inherits BaseException, not Exception.
            # Keep the worker alive and retry instead of crashing on a Steam
            # PICS timeout.  KeyboardInterrupt/SystemExit are control flow.
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            last_error = exc
            logger.warning(
                "Product chunk failed (attempt %d/%d, %d ids, first=%s, last=%s): %s",
                attempt + 1,
                attempts,
                len(app_ids),
                app_ids[0] if app_ids else None,
                app_ids[-1] if app_ids else None,
                exc,
            )
            if client is None:
                _reset_client()
            if attempt + 1 < attempts:
                delay = config.STEAM_RETRY_BACKOFF_SECONDS * (2**attempt)
                if delay > 0:
                    time.sleep(delay)
    raise SteamRequestError(
        f"Steam product chunk failed after {attempts} attempts"
    ) from last_error


def _ids_preview(app_ids: list[int]) -> str:
    preview = ", ".join(str(app_id) for app_id in app_ids[:20])
    return preview + (", ..." if len(app_ids) > 20 else "")


def _is_unavailable(data: Any) -> bool:
    """True when an app was explicitly returned without a usable name."""
    if not isinstance(data, dict):
        return True
    return not (data.get("name") or data.get("names"))


def _fetch_complete_chunk(
    app_ids: list[int],
    *,
    client: Any = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
) -> dict:
    """Fetch a chunk and require an explicit outcome for every requested ID.

    A normal PICS response returns an entry for every app it could resolve.
    Apps that are present but have no usable name are marked unavailable and
    count as resolved.  IDs absent from the response are unexplained omissions:
    retry only those IDs; if they are still missing, raise so the caller keeps
    the old change number/cursor instead of silently advancing past them.
    """
    requested = list(dict.fromkeys(int(app_id) for app_id in app_ids))
    if not requested:
        return {}
    attempts = (config.STEAM_RETRIES if retries is None else retries) + 1
    merged: dict[int, Any] = {}
    pending = requested[:]

    for attempt in range(attempts):
        chunk_results = _fetch_chunk(
            pending,
            client=client,
            product_loader=product_loader,
            retries=retries,
        )
        normalized: dict[int, Any] = {}
        for raw_id, data in (chunk_results or {}).items():
            try:
                normalized[int(raw_id)] = data
            except (TypeError, ValueError):
                logger.warning("Ignoring product result with invalid app id %r", raw_id)
        for app_id in pending:
            if app_id in normalized:
                merged[app_id] = normalized[app_id]

        pending = [app_id for app_id in requested if app_id not in merged]
        if not pending:
            unavailable = [
                app_id for app_id in requested if _is_unavailable(merged[app_id])
            ]
            if unavailable:
                reasons = Counter(
                    str(merged[app_id].get("reason", "unavailable"))
                    if isinstance(merged[app_id], dict)
                    else "unavailable"
                    for app_id in unavailable
                )
                logger.info(
                    "Product batch accounted for %d explicitly unavailable/no-name "
                    "apps (%s): %s",
                    len(unavailable),
                    ", ".join(f"{reason}={count}" for reason, count in reasons.items()),
                    _ids_preview(unavailable),
                )
            return merged

        logger.warning(
            "Product response omitted %d/%d requested apps (attempt %d/%d): %s",
            len(pending),
            len(requested),
            attempt + 1,
            attempts,
            _ids_preview(pending),
        )
        if attempt + 1 < attempts:
            delay = config.STEAM_RETRY_BACKOFF_SECONDS * (2**attempt)
            if delay > 0:
                time.sleep(delay)

    raise IncompleteProductResponse(requested, pending, merged)


def _load_with_retry(
    loader: Callable[[Any], Any],
    *,
    client: Any = None,
    retries: int | None = None,
    description: str = "Steam request",
) -> Any:
    attempts = (config.STEAM_RETRIES if retries is None else retries) + 1
    last_error: BaseException | None = None
    for attempt in range(attempts):
        try:
            active_client = (
                client if client is not None else _get_persistent_client()
            )
            return loader(active_client)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            last_error = exc
            logger.warning(
                "%s failed (attempt %d/%d): %s",
                description,
                attempt + 1,
                attempts,
                exc,
            )
            if client is None:
                _reset_client()
            if attempt + 1 < attempts:
                delay = config.STEAM_RETRY_BACKOFF_SECONDS * (2**attempt)
                if delay > 0:
                    time.sleep(delay)
    raise SteamRequestError(
        f"{description} failed after {attempts} attempts"
    ) from last_error


def _records(results: dict | None) -> list[tuple[int, str, dict]]:
    records: list[tuple[int, str, dict]] = []
    for app_id, data in (results or {}).items():
        if _is_unavailable(data):
            continue
        records.append(
            (
                int(app_id),
                str(data.get("name") or ""),
                data.get("names") or {},
            )
        )
    return records


def _write_products(
    results: dict | None,
    *,
    change_number: int | None = None,
    only_if_changed: bool = False,
    clear_pending_ids: Iterable[int] | None = None,
) -> int:
    records = _records(results)
    if not records and not clear_pending_ids:
        return 0
    return db.upsert_apps(
        records,
        change_number=change_number,
        only_if_changed=only_if_changed,
        clear_pending_ids=clear_pending_ids,
    )


def _fetch_catalog_chunk(
    app_ids: Iterable[int],
    *,
    client: Any = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
    mode: ReconcileMode = ReconcileMode.ROUTINE,
) -> tuple[dict, list[int]]:
    """Fetch one catalog/name-reconciliation chunk with parked-ID isolation.

    Regular (non-parked) IDs are always strict: omissions, timeouts and other
    request failures propagate.  Already-parked IDs are attempted in a
    separate batch so they can recover, but missing data or a timeout only
    updates their backoff and returns them as deferred; a healthy catalog and
    the rest of the chunk can still make progress.  ``ReconcileMode.FORCE``
    keeps strict completeness and never defers parked IDs.
    """
    mode = ReconcileMode(mode)
    requested = list(dict.fromkeys(int(app_id) for app_id in app_ids))
    if not requested:
        return {}, []
    if mode == ReconcileMode.FORCE:
        return (
            _fetch_complete_chunk(
                requested,
                client=client,
                product_loader=product_loader,
                retries=retries,
            ),
            [],
        )

    parked_ids = db.get_parked_product_ids(config.PENDING_PRODUCT_PARK_AFTER)
    regular = [app_id for app_id in requested if app_id not in parked_ids]
    parked_requested = [app_id for app_id in requested if app_id in parked_ids]
    results: dict[int, Any] = {}
    deferred: list[int] = []

    if regular:
        results.update(
            _fetch_complete_chunk(
                regular,
                client=client,
                product_loader=product_loader,
                retries=retries,
            )
        )
    if parked_requested:
        try:
            results.update(
                _fetch_complete_chunk(
                    parked_requested,
                    client=client,
                    product_loader=product_loader,
                    retries=retries,
                )
            )
        except IncompleteProductResponse as exc:
            if exc.partial_results:
                results.update(exc.partial_results)
            deferred.extend(int(app_id) for app_id in exc.missing_ids)
            if deferred:
                db.record_pending_products(deferred, error=str(exc))
                logger.warning(
                    "Parked batch still missing %d app IDs; keeping them queued "
                    "with backoff: %s",
                    len(deferred),
                    _ids_preview(deferred),
                )
        except SteamRequestError as exc:
            deferred.extend(int(app_id) for app_id in parked_requested)
            db.record_pending_products(
                deferred,
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            logger.warning(
                "Parked batch request failed (%s); keeping %d app IDs queued "
                "with backoff: %s",
                exc,
                len(deferred),
                _ids_preview(deferred),
            )
    return results, deferred


def initialize_catalog(
    client: Any = None,
    *,
    app_list_loader: Callable[[], Iterable[int]] | None = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
    mode: ReconcileMode = ReconcileMode.ROUTINE,
) -> dict[str, Any]:
    """Initialize or resume the full catalog without interactive prompts.

    Progress is an index into the current Steam app list.  A second pass looks
    for any IDs missing *before* the saved index as well, then reports complete.
    """
    mode = ReconcileMode(mode)
    db.init_db()
    all_entries = _load_with_retry(
        lambda _client: _load_app_list(app_list_loader),
        client=client,
        retries=retries,
        description="Steam app-list request",
    )
    all_apps = [app_id for app_id, _name in all_entries]
    app_names = {
        app_id: name for app_id, name in all_entries if name
    }
    total = len(all_apps)
    if total == 0:
        raise SteamRequestError("Steam app-list request returned zero apps")
    saved_raw = db.get_state("init_progress")
    try:
        saved = max(0, min(int(saved_raw or 0), total))
    except ValueError:
        saved = 0
    logger.info("Catalog initialization: %d total apps, resuming at index %d", total, saved)
    db.set_state("init_total", total)
    db.set_state("init_status", "running")
    db.set_state("last_init_error", "")
    existing = db.get_all_app_ids()
    inserted = 0
    fallback_apps = 0

    def fetch_missing(missing_ids: list[int]) -> int:
        """Fetch missing IDs; parked failures become deferred, regular ones strict."""
        nonlocal fallback_apps
        if not missing_ids:
            return 0
        try:
            results, deferred = _fetch_catalog_chunk(
                missing_ids,
                client=client,
                product_loader=product_loader,
                retries=retries,
                mode=mode,
            )
        except IncompleteProductResponse as exc:
            db.record_pending_products(exc.missing_ids, error=str(exc))
            raise
        # PICS can omit a usable name for many valid AppIDs even though the
        # same AppID was already named by IStoreService GetAppList.  Use that
        # name as a fallback so initialization accounts for every named app;
        # PICS remains authoritative when it returned a name/localized names.
        for raw_app_id, data in list(results.items()):
            if not _is_unavailable(data):
                continue
            fallback_name = app_names.get(int(raw_app_id), "")
            if fallback_name:
                results[raw_app_id] = {"name": fallback_name, "names": {}}
                fallback_apps += 1
        written_here = _write_products(results, clear_pending_ids=results.keys())
        existing.update(int(app_id) for app_id in results)
        # Deferred parked IDs stay pending for the background retry loop but
        # count as accounted for this bootstrap's gap-backfill pass.
        existing.update(int(app_id) for app_id in deferred)
        return written_here

    try:
        for start in range(saved, total, config.CHUNK_SIZE):
            chunk = all_apps[start : start + config.CHUNK_SIZE]
            missing = [app_id for app_id in chunk if app_id not in existing]
            if missing:
                inserted += fetch_missing(missing)
            db.set_state("init_progress", min(start + len(chunk), total))
            logger.info("Catalog initialization progress: %d/%d", start + len(chunk), total)

        # The Steam app list can change between an interrupted initialization
        # and its resume, so the saved index is not a substitute for checking
        # all IDs for gaps.  Name reconciliation separately handles stale names.
        missing_all = [app_id for app_id in all_apps if app_id not in existing]
        for offset in range(0, len(missing_all), config.CHUNK_SIZE):
            chunk = missing_all[offset : offset + config.CHUNK_SIZE]
            inserted += fetch_missing(chunk)
            logger.info(
                "Catalog gap backfill: %d/%d",
                min(offset + len(chunk), len(missing_all)),
                len(missing_all),
            )

        if fallback_apps:
            logger.info(
                "Catalog initialization filled %d app names from GetAppList "
                "because PICS had no usable name",
                fallback_apps,
            )
        if db.count_apps() == 0:
            # All chunks can return "explicitly unavailable" entries, but a
            # brand-new deployment still has no searchable catalog.  Keep
            # init_status failed / service_ready false so /ready returns 503.
            raise SteamRequestError(
                "Catalog initialization resolved no usable Steam apps; "
                "readiness remains false"
            )

        db.set_state("init_progress", total)
        db.set_state("init_status", "complete")
        db.set_state("last_init_error", "")
        return {"status": "complete", "total": total, "inserted": inserted}
    except Exception as exc:
        db.set_state("init_status", "failed")
        db.set_state("last_init_error", f"{_now_iso()} {type(exc).__name__}: {str(exc)[:400]}")
        raise


def _valid_reconcile_task_state(
    task_key: str | None, mode: ReconcileMode | None
) -> bool:
    if mode == ReconcileMode.FORCE:
        return bool(task_key and task_key.startswith(f"{ReconcileMode.FORCE}:"))
    if mode == ReconcileMode.ROUTINE:
        return task_key == "standard"
    return False


def _parse_reconcile_cursor(raw: str | None) -> int | None:
    try:
        cursor = int(raw or 0)
    except (TypeError, ValueError):
        return None
    if cursor < 0 or cursor > 2**63 - 1:
        return None
    return cursor


def reconcile_catalog(
    client: Any = None,
    *,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
    mode: ReconcileMode = ReconcileMode.ROUTINE,
    task_key: str | None = None,
) -> dict[str, Any]:
    """Compare existing app IDs against Steam again, resuming from a cursor.

    The persisted mode is the policy for the whole task: ROUTINE may defer
    already-parked IDs, FORCE is strict in every chunk.  A task resume uses its
    own persisted mode even when the caller is the routine worker loop.
    """
    mode = ReconcileMode(mode)
    if task_key is not None:
        key_mode = (
            ReconcileMode.FORCE
            if task_key.startswith(f"{ReconcileMode.FORCE}:")
            else ReconcileMode.ROUTINE
        )
        if not _valid_reconcile_task_state(task_key, key_mode):
            raise ValueError(f"invalid reconciliation task key: {task_key!r}")
        if key_mode != mode:
            raise ValueError(
                f"reconciliation task key {task_key!r} conflicts with mode {mode.value!r}"
            )

    now = int(time.time())
    running = db.get_state("reconcile_running") == "1"
    current_task = db.get_state("reconcile_task_key")
    stored_mode_raw = db.get_state("reconcile_task_mode")
    try:
        current_mode: ReconcileMode | None = ReconcileMode(stored_mode_raw or "")
    except ValueError:
        current_mode = None

    corrupt_state = False
    if running and not _valid_reconcile_task_state(current_task, current_mode):
        logger.error(
            "Invalid reconciliation task state (task=%r, mode=%r); "
            "discarding it and starting a fresh %s task from cursor 0",
            current_task,
            stored_mode_raw,
            mode.value,
        )
        running = False
        corrupt_state = True
    cursor_value: int | None = None
    if running:
        cursor_value = _parse_reconcile_cursor(db.get_state("reconcile_cursor"))
        if cursor_value is None:
            logger.error(
                "Invalid reconciliation cursor %r for task %r (mode=%r); "
                "discarding it and starting a fresh %s task from cursor 0",
                db.get_state("reconcile_cursor"),
                current_task,
                stored_mode_raw,
                mode.value,
            )
            running = False
            corrupt_state = True

    start_new = False
    if running:
        active_task = current_task
        active_mode = current_mode
        if task_key is not None and task_key != active_task:
            logger.info(
                "Starting reconciliation task %s; discarding cursor %s of task %r",
                task_key,
                db.get_state("reconcile_cursor"),
                active_task,
            )
            start_new = True
            active_task = task_key
            active_mode = mode
        elif (
            task_key is None
            and mode == ReconcileMode.FORCE
            and active_mode != ReconcileMode.FORCE
        ):
            active_task = f"force:manual:{time.time_ns()}"
            active_mode = ReconcileMode.FORCE
            start_new = True
            logger.info(
                "Escalating routine reconciliation to strict force task %s; "
                "discarding cursor %s",
                active_task,
                db.get_state("reconcile_cursor"),
            )
        else:
            cursor = cursor_value
            logger.info(
                "Resuming catalog reconciliation task %s (mode=%s) from app_id > %d",
                active_task,
                active_mode.value,
                cursor,
            )
    else:
        last_task = db.get_state("reconcile_last_task_key")
        last_completed_raw = db.get_state("reconcile_last_completed_at")
        try:
            last_completed = int(last_completed_raw or 0)
        except ValueError:
            last_completed = 0
        try:
            last_mode: ReconcileMode | None = ReconcileMode(
                db.get_state("reconcile_last_task_mode") or ""
            )
        except ValueError:
            last_mode = None
        if not last_task or last_mode is None:
            last_completed = 0

        if (
            not corrupt_state
            and task_key is not None
            and last_task == task_key
            and last_mode == mode
            and last_completed > 0
        ):
            logger.info("Reconciliation task %s already completed; skipping", task_key)
            return {"status": "skipped", "checked": 0, "changed": 0}
        if (
            not corrupt_state
            and mode == ReconcileMode.ROUTINE
            and now - last_completed < config.RECONCILE_INTERVAL_SECONDS
        ):
            return {"status": "skipped", "checked": 0, "changed": 0}

        start_new = True
        active_mode = mode
        if task_key is not None:
            active_task = task_key
        elif mode == ReconcileMode.ROUTINE:
            active_task = "standard"
        else:
            active_task = f"force:manual:{time.time_ns()}"

    if start_new:
        db.set_states(
            {
                "reconcile_running": "1",
                "reconcile_cursor": "0",
                "reconcile_started_at": str(now),
                "reconcile_task_key": active_task,
                "reconcile_task_mode": active_mode.value,
            }
        )
        cursor = 0

    checked = 0
    changed = 0
    try:
        while True:
            ids = db.get_app_ids_after(cursor, config.CHUNK_SIZE)
            if not ids:
                break
            try:
                results, deferred = _fetch_catalog_chunk(
                    ids,
                    client=client,
                    product_loader=product_loader,
                    retries=retries,
                    mode=active_mode,
                )
            except IncompleteProductResponse as exc:
                # Strict for this attempt, but accumulate the per-ID attempts so
                # a persistently missing regular row can eventually be parked
                # when its threshold is reached on a later reconciliation.
                db.record_pending_products(exc.missing_ids, error=str(exc))
                raise
            written = _write_products(
                results,
                change_number=None,
                only_if_changed=True,
                clear_pending_ids=results.keys(),
            )
            checked += len(ids)
            changed += written
            cursor = ids[-1]
            db.set_state("reconcile_cursor", str(cursor))
            logger.info(
                "Catalog reconciliation: checked=%d, changed=%d, cursor=%d",
                checked,
                changed,
                cursor,
            )
            if deferred:
                logger.info(
                    "Catalog reconciliation deferred %d parked app IDs: %s",
                    len(deferred),
                    _ids_preview(deferred),
                )
        db.set_states(
            {
                "reconcile_running": "0",
                "reconcile_last_task_key": active_task,
                "reconcile_last_task_mode": active_mode.value,
                "reconcile_last_completed_at": str(int(time.time())),
                "last_reconcile_error": "",
            }
        )
        return {"status": "complete", "checked": checked, "changed": changed}
    except Exception as exc:
        db.set_state(
            "last_reconcile_error",
            f"{_now_iso()} {type(exc).__name__}: {str(exc)[:400]}",
        )
        raise


def _perform_force_refresh(
    client: Any = None,
    *,
    task_key: str | None = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    app_list_loader: Callable[[], Iterable[int]] | None = None,
    retries: int | None = None,
) -> dict[str, Any]:
    """Refresh the whole app list (when a real/injected list is available) and
    re-fetch every existing app name.  Only a successful return lets the caller
    advance the change window."""
    init_result = None
    # With an injected fake client and no app-list loader, avoid making a real
    # REST call; the full existing-catalog name refresh still runs below.
    if client is None or app_list_loader is not None:
        init_result = initialize_catalog(
            client=client,
            app_list_loader=app_list_loader,
            product_loader=product_loader,
            retries=retries,
            # Forced refresh is all-or-nothing in both phases, including IDs
            # not yet present in the database (reconcile cannot see those).
            mode=ReconcileMode.FORCE,
        )
    reconcile_result = reconcile_catalog(
        client=client,
        product_loader=product_loader,
        retries=retries,
        mode=ReconcileMode.FORCE,
        task_key=task_key,
    )
    return {"init": init_result, "reconcile": reconcile_result}


def capture_change_baseline(client: Any = None, retries: int | None = None) -> int:
    """Persist the PICS change number *before* fetching the full app list.

    If bootstrap is interrupted, this starting point stays in state and the
    next attempt will not replace it.  After initialization the normal
    changelist loop catches up every change since this saved baseline instead
    of adopting the (newer) current number as its starting point.
    """
    raw = db.get_state("change_number")
    if raw is not None and str(raw).strip():
        return int(raw)
    baseline = _load_with_retry(
        lambda active: get_change_number(client=active),
        client=client,
        retries=retries,
        description="PICS baseline change-number request",
    )
    baseline_int = int(baseline)
    if baseline_int <= 0:
        raise SteamRequestError("PICS baseline change number was empty")
    db.set_state("change_number", str(baseline_int))
    logger.info(
        "Captured PICS baseline change number %d before catalog initialization",
        baseline_int,
    )
    return baseline_int


def check_changelist(
    client: Any = None,
    *,
    changes_loader: Callable[[int, Any], dict] | None = None,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    app_list_loader: Callable[[], Iterable[int]] | None = None,
    retries: int | None = None,
) -> dict[str, Any]:
    """Apply one PICS change window and advance state only after every chunk.

    ``force_full_update``/``force_full_app_update`` trigger a full app-list
    refresh and name reconciliation before the change number moves.  Unexplained
    missing products are retried in-call and parked in the durable
    ``pending_products`` queue after repeated failures so one bad ID cannot
    block every future update; ``retry_pending_products`` drains that queue.
    """
    db.set_state("last_sync_attempt_at", _now_iso())

    try:
        prev_raw = db.get_state("change_number")
        if prev_raw is None or not str(prev_raw).strip():
            baseline = _load_with_retry(
                lambda active: get_change_number(client=active),
                client=client,
                retries=retries,
                description="PICS baseline change-number request",
            )
            baseline_int = int(baseline)
            if baseline_int <= 0:
                raise SteamRequestError("PICS baseline change number was empty")
            db.set_states(
                {
                    "change_number": str(baseline_int),
                    "last_sync_success_at": _now_iso(),
                    "last_sync_result": "baseline",
                    "last_sync_error": "",
                    "last_sync_unavailable_ids": "",
                    "last_sync_parked_ids": "",
                }
            )
            return {
                "status": "baseline",
                "previous": None,
                "advanced_to": baseline_int,
                "apps": 0,
                "written": 0,
            }

        previous = int(prev_raw)
        loader = changes_loader or (
            lambda change_number, active: get_changes_since(
                change_number, client=active
            )
        )
        changes = _load_with_retry(
            lambda active: loader(previous, active),
            client=client,
            retries=retries,
            description=f"PICS changes request since {previous}",
        )
        if not isinstance(changes, dict):
            raise SteamRequestError("PICS changes response was not a mapping")
        target = int(changes.get("current_change_number", previous))
        if target < previous:
            raise SteamRequestError(
                f"PICS change number moved backwards: {previous} -> {target}"
            )
        force_full_update = bool(changes.get("force_full_update", False))
        force_full_app_update = bool(changes.get("force_full_app_update", False))
        force_full = force_full_update or force_full_app_update
        apps = list(dict.fromkeys(int(app_id) for app_id in changes.get("apps", [])))
        if not apps and not force_full:
            success_state: dict[str, object] = {
                "last_sync_success_at": _now_iso(),
                "last_sync_result": "no_changes",
                "last_sync_error": "",
                "last_sync_unavailable_ids": "",
                "last_sync_parked_ids": "",
            }
            if target != previous:
                success_state["change_number"] = str(target)
            db.set_states(success_state)
            return {
                "status": "no_changes",
                "previous": previous,
                "advanced_to": target,
                "apps": 0,
                "written": 0,
                "full_refresh": False,
            }

        full_refresh_result = None
        if force_full:
            logger.info(
                "PICS requested full refresh: force_full_update=%s "
                "force_full_app_update=%s, target=%s",
                force_full_update,
                force_full_app_update,
                target,
            )
            full_refresh_result = _perform_force_refresh(
                client=client,
                task_key=f"force:{target}",
                product_loader=product_loader,
                app_list_loader=app_list_loader,
                retries=retries,
            )

        written = 0
        unavailable_ids: list[int] = []
        parked_ids: list[int] = []
        for start in range(0, len(apps), config.CHUNK_SIZE):
            chunk = apps[start : start + config.CHUNK_SIZE]
            try:
                results, deferred = _fetch_catalog_chunk(
                    chunk,
                    client=client,
                    product_loader=product_loader,
                    retries=retries,
                    mode=ReconcileMode.ROUTINE,
                )
            except IncompleteProductResponse as exc:
                attempts = db.record_pending_products(
                    exc.missing_ids,
                    change_number=target,
                    error=str(exc),
                )
                unparked = [
                    app_id
                    for app_id in exc.missing_ids
                    if attempts.get(app_id, 0)
                    < config.PENDING_PRODUCT_PARK_AFTER
                ]
                if unparked:
                    logger.warning(
                        "Keeping old change_number: %d unresolved app IDs have "
                        "not yet reached the per-app park threshold %d: %s",
                        len(unparked),
                        config.PENDING_PRODUCT_PARK_AFTER,
                        _ids_preview(unparked),
                    )
                    raise
                parked_ids.extend(exc.missing_ids)
                results = dict(exc.partial_results)
                logger.warning(
                    "Parked %d unresolved app IDs (each reached the per-app "
                    "threshold %d) in durable pending_products queue: %s",
                    len(exc.missing_ids),
                    config.PENDING_PRODUCT_PARK_AFTER,
                    _ids_preview(exc.missing_ids),
                )
            else:
                parked_ids.extend(deferred)
            unavailable_ids.extend(
                app_id
                for app_id in chunk
                if app_id in results and _is_unavailable(results[app_id])
            )
            # App rows and compensation-row cleanup commit/rollback together.
            written += _write_products(
                results,
                change_number=target,
                clear_pending_ids=results.keys(),
            )
            logger.info(
                "PICS chunk applied: window=%s->%s, chunk=%d..%d/%d, written_total=%d",
                previous,
                target,
                start,
                min(start + len(chunk), len(apps)),
                len(apps),
                written,
            )

        # Only now is the whole change window known to be written.
        db.set_states(
            {
                "change_number": str(target),
                "last_sync_success_at": _now_iso(),
                "last_sync_result": "updated",
                "last_sync_error": "",
                "last_sync_unavailable_ids": ",".join(
                    str(app_id) for app_id in unavailable_ids[:200]
                ),
                "last_sync_parked_ids": ",".join(
                    str(app_id) for app_id in parked_ids[:200]
                ),
            }
        )
        logger.info(
            "PICS update complete: change %d -> %d, apps=%d, written=%d, "
            "explicitly_unavailable=%d, parked=%d, full_refresh=%s",
            previous,
            target,
            len(apps),
            written,
            len(unavailable_ids),
            len(parked_ids),
            bool(force_full),
        )
        return {
            "status": "updated",
            "previous": previous,
            "advanced_to": target,
            "apps": len(apps),
            "written": written,
            "unavailable": len(unavailable_ids),
            "unavailable_ids": unavailable_ids[:20],
            "parked": len(parked_ids),
            "parked_ids": parked_ids[:20],
            "full_refresh": bool(force_full),
            "force_full_update": force_full_update,
            "force_full_app_update": force_full_app_update,
            "full_refresh_result": full_refresh_result,
        }
    except Exception as exc:
        db.set_state(
            "last_sync_error",
            f"{_now_iso()} {type(exc).__name__}: {str(exc)[:400]}",
        )
        raise


def retry_pending_products(
    client: Any = None,
    *,
    product_loader: Callable[[list[int], Any], dict] | None = None,
    retries: int | None = None,
) -> dict[str, Any]:
    """Drain a chunk of the durable compensation queue.

    Missing IDs remain queued if Steam still omits them; resolved or explicitly
    unavailable IDs are written/logged and removed.  This runs every worker
    cycle after normal changelist processing.
    """
    pending_ids = db.get_due_pending_product_ids(config.CHUNK_SIZE)
    if not pending_ids:
        remaining = db.count_pending_products()
        return {
            "status": "idle" if remaining == 0 else "waiting",
            "checked": 0,
            "written": 0,
            "remaining": remaining,
        }

    change_raw = db.get_state("change_number")
    try:
        change_number = int(change_raw) if change_raw is not None else None
    except ValueError:
        change_number = None
    checked = 0
    written = 0
    still_missing = 0
    for start in range(0, len(pending_ids), config.CHUNK_SIZE):
        chunk = pending_ids[start : start + config.CHUNK_SIZE]
        try:
            results = _fetch_complete_chunk(
                chunk,
                client=client,
                product_loader=product_loader,
                retries=retries,
            )
        except IncompleteProductResponse as exc:
            db.record_pending_products(exc.missing_ids, error=str(exc))
            still_missing += len(exc.missing_ids)
            if exc.partial_results:
                written += _write_products(
                    exc.partial_results,
                    change_number=change_number,
                    clear_pending_ids=exc.partial_results.keys(),
                )
                checked += len(exc.partial_results)
            logger.warning(
                "Pending product retry still missing %d app IDs: %s",
                len(exc.missing_ids),
                _ids_preview(exc.missing_ids),
            )
            continue
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            # A whole-batch timeout/connection failure must also move the
            # record's next_attempt_at forward; otherwise failing head rows
            # are selected again immediately and starve due tail records.
            db.record_pending_products(
                chunk,
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            still_missing += len(chunk)
            logger.warning(
                "Pending product batch request failed for %d app IDs; "
                "backoff scheduled: %s",
                len(chunk),
                exc,
            )
            continue
        written += _write_products(
            results,
            change_number=change_number,
            clear_pending_ids=results.keys(),
        )
        checked += len(chunk)
        logger.info(
            "Pending product retry resolved %d app IDs (written=%d)",
            len(chunk),
            written,
        )

    remaining = db.count_pending_products()
    return {
        "status": "complete" if remaining == 0 else "partial",
        "checked": checked,
        "written": written,
        "remaining": remaining,
        "still_missing": still_missing,
    }
