from __future__ import annotations

import catalog
import config
import db
from pics_guard import PicsGuard


def _valid_batch(ids, _client):
    return {
        "requested": len(ids),
        "apps": {app_id: {"name": f"PICS {app_id}", "names": {}} for app_id in ids},
        "classifications": {app_id: "valid" for app_id in ids},
        "diagnostics": {
            "requested": len(ids),
            "returned": len(ids),
            "valid_names": len(ids),
            "valid_ratio": 1.0,
            "empty_buffer": 0,
            "samples": [],
        },
    }


def _bad_batch(ids, _client):
    return {
        "requested": len(ids),
        "apps": {},
        "classifications": {app_id: "empty_buffer" for app_id in ids},
        "diagnostics": {
            "requested": len(ids),
            "returned": len(ids),
            "valid_names": 0,
            "valid_ratio": 0.0,
            "empty_buffer": len(ids),
            "samples": [],
        },
    }


def test_280k_base_survives_pics_limit_and_recovers(empty_catalog, monkeypatch):
    total = 280_000
    entries = [(app_id, f"Store Game {app_id}") for app_id in range(1, total + 1)]
    # For speed in this large scenario, size the first PICS batch to 50k.  The
    # production default is PRODUCT_INFO_BATCH_SIZE=500 and is covered by the
    # rate-limiter/enrichment tests; the failure boundary is the key here.
    monkeypatch.setattr(config, "CATALOG_WRITE_BATCH_SIZE", 5000)
    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 50_000)
    monkeypatch.setattr(config, "PICS_QUALITY_MIN_BATCH_SIZE", 50)
    catalog.bootstrap_base_catalog(lambda: entries)
    db.set_state("change_number", "100")
    now = [1000.0]
    guard = PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))

    first = catalog.enrich_pics_batch(object(), _valid_batch, guard)
    assert first["status"] == "updated"
    assert db.get_pics_counts()["complete"] == 50_000
    assert db.readiness() == (True, "ready")

    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 500)
    failed = catalog.enrich_pics_batch(object(), _bad_batch, guard)
    assert failed["status"] == "cooldown"
    counts = db.get_pics_counts()
    assert counts == {"pending": 230_000, "complete": 50_000, "unavailable": 0, "retry": 0}
    assert db.count_pending_products() == 0
    assert db.get_state("pics_status") != "complete"
    assert guard.state() == "COOLDOWN"
    assert db.readiness() == (True, "ready")

    # Restart: a fresh guard reads the persisted deadline and stays cooling.
    restarted = PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))
    assert restarted.is_cooldown_active() is True
    assert catalog.enrich_pics_batch(object(), _valid_batch, restarted)["status"] == "cooldown"

    until = float(db.get_state("pics_cooldown_until"))
    now[0] = until + 1
    assert restarted.needs_probe() is True
    probe = catalog.probe_pics(object(), _valid_batch, restarted)
    assert probe["status"] == "recovering"
    assert restarted.state() == "RECOVERING"

    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 230_000)
    resumed = catalog.enrich_pics_batch(object(), _valid_batch, restarted)
    assert resumed["status"] == "updated"
    assert resumed["processed"] == 230_000
    counts = db.get_pics_counts()
    assert counts["complete"] == total
    assert counts["pending"] == 0
    assert counts["unavailable"] == 0
    assert counts["retry"] == 0
    assert db.get_state("pics_status") == "complete"
    assert db.readiness() == (True, "ready")
    assert db.count_apps() == total
    assert db.validate_fts()

    # Finish the recovery streak with two more healthy (small) evaluations.
    for _ in range(2):
        restarted.evaluate_batch({"requested": 50, "valid_names": 50})
    assert restarted.state() == "NORMAL"
