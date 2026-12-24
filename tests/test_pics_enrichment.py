from __future__ import annotations

import catalog
import db
import steam_pics
from pics_guard import PicsGuard


def _guard():
    now = [1000.0]
    return PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))


def _valid(ids):
    return {
        "requested": len(ids),
        "apps": {
            app_id: {"name": f"PICS {app_id}", "names": {"schinese": f"中文{app_id}"}}
            for app_id in ids
        },
        "classifications": {app_id: "valid" for app_id in ids},
        "diagnostics": {
            "requested": len(ids),
            "returned": len(ids),
            "valid_names": len(ids),
            "valid_ratio": 1.0,
            "samples": [],
        },
    }


def test_pics_enrichment_uses_base_names_until_pics_completes(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(1, "Store One"), (2, "Store Two")])
    db.set_state("change_number", "100")
    guard = _guard()
    result = catalog.enrich_pics_batch(object(), lambda ids, _client: _valid(ids), guard)
    assert result["status"] == "updated"
    assert result["remaining"] == 0
    assert db.get_app_by_id(1)["name"] == "PICS 1"
    assert db.get_app_by_id(1)["localized"] == {"schinese": "中文1"}
    assert db.get_state("pics_status") == "complete"


def test_default_product_loader_receives_client_first(empty_catalog, monkeypatch):
    catalog.bootstrap_base_catalog(lambda: [(1, "Store One")])
    db.set_state("change_number", "100")
    guard = _guard()
    fake_client = object()
    calls = []

    def default_loader(client, ids):
        calls.append((client, list(ids)))
        return _valid(ids)

    monkeypatch.setattr(steam_pics, "get_product_batch", default_loader)
    result = catalog.enrich_pics_batch(fake_client, None, guard)
    assert result["status"] == "updated"
    assert calls == [(fake_client, [1])]
    assert db.get_app_by_id(1)["name"] == "PICS 1"


def test_pics_failure_statuses_do_not_replace_existing_store_names(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(1, "Store One"), (2, "Store Two"), (3, "Store Three")])
    db.set_state("change_number", "100")
    guard = _guard()

    def loader(ids, _client):
        classes = {"1": "unknown_appid", "2": "no_name", "3": "malformed_vdf"}
        return {
            "requested": len(ids),
            "apps": {},
            "classifications": {int(k): v for k, v in classes.items()},
            "diagnostics": {
                "requested": len(ids),
                "returned": len(ids),
                "valid_names": 0,
                "valid_ratio": 0.0,
                "samples": [],
            },
        }

    result = catalog.enrich_pics_batch(object(), loader, guard)
    assert result["status"] == "updated"
    assert db.get_app_by_id(1)["pics_status"] == "unavailable"
    assert db.get_app_by_id(2)["pics_status"] == "unavailable"
    assert db.get_app_by_id(3)["pics_status"] == "retry"
    assert db.get_app_by_id(1)["name"] == "Store One"
    assert db.get_app_by_id(2)["name"] == "Store Two"
    assert db.count_pending_products() == 1
    assert db.get_pics_counts()["pending"] == 0


def test_pics_enrichment_resumes_from_database_status_not_numeric_progress(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(i, f"Store {i}") for i in range(1, 5)])
    db.set_state("change_number", "100")
    guard = _guard()
    catalog.enrich_pics_batch(object(), lambda ids, _client: _valid(ids), guard)
    db.set_state("pics_cursor", "999")
    db.commit_pics_results([{"app_id": 1, "status": "pending"}])
    result = catalog.enrich_pics_batch(object(), lambda ids, _client: _valid(ids), guard)
    assert result["status"] == "updated"
    assert [row["app_id"] for row in [db.get_app_by_id(i) for i in (1, 2, 3, 4)]] == [1, 2, 3, 4]
    assert db.get_app_by_id(1)["pics_status"] == "complete"
