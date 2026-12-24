from __future__ import annotations

import json

import catalog
import config
import db
import steam_pics
from pics_guard import PicsGuard


def _guard():
    now = [1000.0]
    return PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))


def _batch(ids, classifications):
    valid = [app_id for app_id in ids if classifications.get(app_id) == "valid"]
    return {
        "requested": len(ids),
        "apps": {app_id: {"name": f"PICS {app_id}", "names": {}} for app_id in valid},
        "classifications": {app_id: classifications.get(app_id, "omitted") for app_id in ids},
        "diagnostics": {
            "requested": len(ids),
            "returned": len(ids),
            "valid_names": len(valid),
            "valid_ratio": len(valid) / len(ids) if ids else 0.0,
            "samples": [],
        },
    }


def test_moving_steam_target_does_not_reprocess_fixed_sync_window(empty_catalog, monkeypatch):
    catalog.bootstrap_base_catalog(lambda: [(1, "One"), (2, "Two"), (3, "Three")])
    db.set_state("change_number", "100")
    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 1)
    guard = _guard()
    changes_calls = []
    windows = [
        {"apps": [1, 2], "current_change_number": 200, "force_full_update": False},
        {"apps": [1, 2, 3], "current_change_number": 300, "force_full_update": False},
    ]

    def fake_changes(change_number, client=None):
        changes_calls.append(change_number)
        return windows.pop(0)

    processed = []

    def loader(ids, _client):
        processed.append(list(ids))
        return _batch(ids, {app_id: "valid" for app_id in ids})

    monkeypatch.setattr(steam_pics, "get_changes_since", fake_changes)
    first = catalog.sync_changes_step(object(), loader, guard)
    assert first["status"] == "updated"
    assert processed == [[1]]
    assert changes_calls == [100]
    assert db.get_state("change_number") == "100"
    assert db.get_state("sync_target_change_number") == "200"
    assert json.loads(db.get_state("sync_window_app_ids")) == [1, 2]
    assert first["remaining"] == 1

    # Steam's global change number has moved to 300, but this tick finishes
    # the fixed window at 200 without requesting or reprocessing a new one.
    second = catalog.sync_changes_step(object(), loader, guard)
    assert second["status"] == "updated"
    assert processed == [[1], [2]]
    assert changes_calls == [100]
    assert db.get_state("change_number") == "200"
    assert db.get_state("sync_target_change_number") == ""
    assert json.loads(db.get_state("sync_window_app_ids")) == []
    assert second["remaining"] == 0
    assert db.readiness() == (True, "ready")

    third = catalog.sync_changes_step(object(), loader, guard)
    assert third["status"] == "updated"
    assert changes_calls == [100, 200]
    assert processed == [[1], [2], [1]]
    assert db.get_state("change_number") == "200"
    assert db.get_state("sync_target_change_number") == "300"


def test_incremental_new_app_without_name_keeps_fts_aligned_and_ready(empty_catalog, monkeypatch):
    catalog.bootstrap_base_catalog(lambda: [(1, "One")])
    db.set_state("change_number", "100")
    guard = _guard()
    monkeypatch.setattr(
        steam_pics,
        "get_changes_since",
        lambda change_number, client=None: {
            "apps": [2, 3],
            "current_change_number": 200,
            "force_full_update": False,
        },
    )

    def loader(ids, _client):
        return _batch(ids, {2: "missing_token", 3: "malformed_vdf"})

    result = catalog.sync_changes_step(object(), loader, guard)
    assert result["status"] == "updated"
    assert db.get_state("change_number") == "200"
    assert db.count_apps() == 3
    assert db.get_app_by_id(2)["pics_status"] == "unavailable"
    assert db.get_app_by_id(3)["pics_status"] == "retry"
    assert db.count_pending_products() == 1
    assert db.readiness() == (True, "ready")

    # A ready base must not be rebuilt just because FTS needs a consistency
    # repair; rebuilding would discard PICS statuses.
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts WHERE rowid = 2")
        conn.commit()
    finally:
        conn.close()
    assert db.readiness()[0] is False
    result = catalog.ensure_base_catalog(
        lambda: (_ for _ in ()).throw(AssertionError("base catalog must not be rebuilt"))
    )
    assert result["reused"] is True
    assert result["fts_rebuilt"] is True
    assert db.readiness() == (True, "ready")
    assert db.get_app_by_id(2)["pics_status"] == "unavailable"
