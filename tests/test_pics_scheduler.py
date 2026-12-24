from __future__ import annotations

import catalog
import db
import scheduler
import steam_pics
from pics_guard import PicsGuard


def _prepare(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(1, "One")])
    db.set_state("change_number", "100")
    db.set_state("catalog_updated_at", str(10**12))
    db.set_state("reconcile_completed_at", str(10**12))


def test_probe_has_highest_priority(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    db.set_state("pics_guard_state", "SUSPECT")
    calls = []
    monkeypatch.setattr(scheduler, "_get_persistent_client", lambda: object())
    monkeypatch.setattr(catalog, "probe_pics", lambda *a, **k: calls.append("probe") or {"status": "recovering"})
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: calls.append("sync") or {"status": "up_to_date"})
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "probe"
    assert calls == ["probe"]


def test_bootstrap_runs_before_incremental_until_pending_is_done(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    calls = []
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: calls.append("bootstrap") or {"status": "updated", "processed": 50})
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: (_ for _ in ()).throw(AssertionError("incremental must wait")))
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "pics_bootstrap"
    assert calls == ["bootstrap"]


def test_completed_bootstrap_releases_incremental(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    calls = []
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: calls.append("bootstrap") or {"status": "complete"})
    monkeypatch.setattr(
        catalog,
        "sync_changes_step",
        lambda *a, **k: calls.append("sync") or {"status": "updated", "processed": 2, "remaining": 1},
    )
    monkeypatch.setattr(catalog, "retry_pending_step", lambda *a, **k: calls.append("retry") or {"status": "idle"})
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "incremental"
    assert calls == ["bootstrap", "sync"]


def test_completed_incremental_window_allows_compensation_same_tick(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    calls = []
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: calls.append("bootstrap") or {"status": "complete"})
    monkeypatch.setattr(
        catalog,
        "sync_changes_step",
        lambda *a, **k: calls.append("sync") or {"status": "updated", "processed": 2, "remaining": 0},
    )
    monkeypatch.setattr(catalog, "retry_pending_step", lambda *a, **k: calls.append("retry") or {"status": "updated", "processed": 3})
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "idle"
    assert calls == ["bootstrap", "sync", "retry"]


def test_cooldown_stops_product_tasks_without_clearing_ready(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    db.set_states({"pics_guard_state": "COOLDOWN", "pics_cooldown_until": "9999999999"})
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "cooldown"
    assert db.readiness() == (True, "ready")


def test_continuous_incremental_changes_wait_until_all_bootstrap_batches_finish(empty_catalog, monkeypatch):
    entries = [(app_id, f"Store {app_id}") for app_id in range(1, 101)]
    catalog.bootstrap_base_catalog(lambda: entries)
    db.set_state("change_number", "100")
    db.set_state("catalog_updated_at", str(10**12))
    db.set_state("reconcile_completed_at", str(10**12))
    changes_calls = []

    def fake_changes(change_number, client=None):
        changes_calls.append(change_number)
        target = int(change_number) + 1
        return {
            "apps": [(int(change_number) % 100) + 1],
            "current_change_number": target,
            "force_full_update": False,
        }

    monkeypatch.setattr(steam_pics, "get_changes_since", fake_changes)

    def loader(ids, _client):
        return {
            "requested": len(ids),
            "apps": {app_id: {"name": f"PICS {app_id}", "names": {}} for app_id in ids},
            "classifications": {app_id: "valid" for app_id in ids},
            "diagnostics": {
                "requested": len(ids),
                "returned": len(ids),
                "valid_names": len(ids),
                "valid_ratio": 1.0,
                "samples": [],
            },
        }

    now = [1000.0]
    guard = PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))

    first = scheduler.run_once(client=object(), product_loader=loader, guard=guard, now=now[0])
    assert first["task"] == "pics_bootstrap"
    assert first["processed"] == 50
    assert first["remaining"] == 50
    assert changes_calls == []
    assert db.get_state("change_number") == "100"

    second = scheduler.run_once(client=object(), product_loader=loader, guard=guard, now=now[0])
    assert second["task"] == "pics_bootstrap"
    assert second["processed"] == 50
    assert second["remaining"] == 0
    assert changes_calls == []
    assert db.get_pics_counts()["complete"] == 100
    assert db.get_pics_counts()["pending"] == 0

    # Only now are the continuously generated incremental windows caught up.
    third = scheduler.run_once(client=object(), product_loader=loader, guard=guard, now=now[0])
    assert third["task"] == "idle"
    assert changes_calls == [100]
    assert db.get_state("change_number") == "101"

    fourth = scheduler.run_once(client=object(), product_loader=loader, guard=guard, now=now[0])
    assert fourth["task"] == "idle"
    assert changes_calls == [100, 101]
    assert db.get_state("change_number") == "102"
