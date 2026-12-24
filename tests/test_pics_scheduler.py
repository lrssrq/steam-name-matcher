from __future__ import annotations

import catalog
import db
import scheduler
from pics_guard import PicsGuard


def _prepare(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(1, "One")])
    db.set_state("change_number", "100")
    db.set_state("catalog_updated_at", str(10**12))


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


def test_incremental_comes_before_compensation_and_enrichment(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    calls = []
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: calls.append("sync") or {"status": "updated", "processed": 5})
    monkeypatch.setattr(catalog, "retry_pending_step", lambda *a, **k: calls.append("retry") or {"status": "updated"})
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: calls.append("bootstrap") or {"status": "updated"})
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "incremental"
    assert calls == ["sync"]


def test_one_idle_sync_tick_can_run_one_enrichment_batch(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    calls = []
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: calls.append("sync") or {"status": "up_to_date"})
    monkeypatch.setattr(catalog, "retry_pending_step", lambda *a, **k: calls.append("retry") or {"status": "idle"})
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: calls.append("bootstrap") or {"status": "updated"})
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "pics_bootstrap"
    assert calls == ["sync", "retry", "bootstrap"]


def test_cooldown_stops_product_tasks_without_clearing_ready(empty_catalog, monkeypatch):
    _prepare(empty_catalog)
    db.set_states({"pics_guard_state": "COOLDOWN", "pics_cooldown_until": "9999999999"})
    monkeypatch.setattr(catalog, "sync_changes_step", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(catalog, "enrich_pics_batch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    result = scheduler.run_once(client=object(), guard=guard, now=1000.0)
    assert result["task"] == "cooldown"
    assert db.readiness() == (True, "ready")
