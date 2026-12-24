from __future__ import annotations

import config
import db
from pics_guard import PicsGuard


def _guard(now, monkeypatch):
    monkeypatch.setattr(config, "PICS_APPIDS_PER_MINUTE", 3000)
    monkeypatch.setattr(config, "PICS_MIN_REQUEST_INTERVAL_SECONDS", 0.5)
    monkeypatch.setattr(config, "PICS_RECOVERY_RATE_FACTOR", 0.5)

    def sleep(seconds):
        now[0] += seconds

    return PicsGuard(clock=lambda: now[0], sleeper=sleep)


def test_rate_interval_uses_appids_count_and_floor(empty_catalog, monkeypatch):
    now = [100.0]
    guard = _guard(now, monkeypatch)
    assert guard.rate_interval(100) == 2.0
    assert guard.rate_interval(200) == 4.0
    assert guard.rate_interval(500) == 10.0
    assert guard.rate_interval(1000) == 20.0
    assert guard.rate_interval(1) == 0.5
    db.set_state("pics_guard_state", "RECOVERING")
    assert guard.rate_interval(100) == 4.0


def test_reservations_wait_and_survive_restart_without_burst(empty_catalog, monkeypatch):
    now = [1000.0]
    guard = _guard(now, monkeypatch)
    assert guard.reserve(100) == 0.0
    assert now[0] == 1000.0
    assert guard.reserve(100) == 2.0
    assert now[0] == 1002.0
    assert guard.reserve(100) == 2.0
    assert now[0] == 1004.0

    restarted = _guard(now, monkeypatch)
    assert restarted.reserve(200) == 2.0
    assert now[0] == 1006.0
    assert float(db.get_state("pics_next_allowed_at")) == 1010.0
    assert restarted.reserve(200) == 4.0
    assert now[0] == 1010.0


def test_due_retry_uses_same_rate_limiter(empty_catalog, monkeypatch):
    import catalog

    now = [1000.0]
    guard = _guard(now, monkeypatch)
    calls = []
    catalog.bootstrap_base_catalog(lambda: [(1, "One")])
    db.set_state("change_number", "100")
    catalog.enrich_pics_batch(object(), lambda ids, _client: _valid(ids), guard)
    db.apply_catalog_entries([(1, "One")])
    db.commit_pics_results(
        [{"app_id": 1, "status": "retry", "last_error": "x"}], now=int(now[0])
    )
    db.set_state("pics_guard_state", "NORMAL")
    db.set_state("pics_next_allowed_at", "1060.5")
    now[0] = 1060.0

    def loader(ids, _client):
        calls.append(now[0])
        return _valid(ids)

    before = now[0]
    result = catalog.retry_pending_step(object(), loader, guard)
    assert result["status"] == "updated"
    assert calls == [before + 0.5]
    assert now[0] > before
    assert float(db.get_state("pics_next_allowed_at")) == 1061.0


def _valid(ids):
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
