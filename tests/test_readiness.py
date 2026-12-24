from __future__ import annotations

import app as app_module
import catalog
import db
import pics_status


def _ready(empty_catalog):
    catalog.bootstrap_base_catalog(lambda: [(10, "Game Ten"), (20, "Game Twenty")])


def test_ready_remains_true_during_pics_pending_and_cooldown(empty_catalog):
    _ready(empty_catalog)
    assert db.readiness() == (True, "ready")
    db.set_states(
        {
            "pics_status": "running",
            "pics_guard_state": "COOLDOWN",
            "pics_cooldown_until": "9999999999",
        }
    )
    assert db.readiness() == (True, "ready")
    flask_app = app_module.create_app()
    flask_app.config.update(TESTING=True)
    with flask_app.test_client() as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ready"


def test_ready_is_false_until_getapplist_base_is_published(empty_catalog):
    assert db.readiness() == (False, "catalog_not_ready")
    assert db.get_state("service_ready") != "1"
    _ready(empty_catalog)
    assert db.readiness() == (True, "ready")


def test_ready_is_false_for_empty_or_incomplete_fts(empty_catalog):
    _ready(empty_catalog)
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts")
        conn.commit()
    finally:
        conn.close()
    assert db.readiness() == (False, "fts_incomplete")


def test_ready_exposes_safe_pics_progress_for_the_frontend_hint(empty_catalog):
    catalog.bootstrap_base_catalog(
        lambda: [(1, "One"), (2, "Two"), (3, "Three"), (4, "Four")]
    )
    db.commit_pics_results(
        [
            {"app_id": 1, "status": "complete", "pics_name": "PICS One", "names": {}},
            {"app_id": 2, "status": "unavailable"},
        ]
    )
    flask_app = app_module.create_app()
    flask_app.config.update(TESTING=True)
    with flask_app.test_client() as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.get_json()["pics"] == {
        "pending": 2,
        "complete": 1,
        "unavailable": 1,
        "retry": 0,
        "total": 4,
        "enrichment_complete": False,
    }


def test_status_command_shows_partial_pics_progress_and_cooldown(empty_catalog, capsys):
    catalog.bootstrap_base_catalog(lambda: [(1, "One"), (2, "Two"), (3, "Three"), (4, "Four")])
    db.commit_pics_results(
        [
            {"app_id": 1, "status": "complete", "pics_name": "PICS One", "names": {}},
            {"app_id": 2, "status": "unavailable"},
        ]
    )
    db.set_states(
        {
            "pics_guard_state": "COOLDOWN",
            "pics_cooldown_count": "1",
            "pics_cooldown_until": "9999999999",
            "pics_last_valid_ratio": "0.002",
        }
    )
    assert pics_status.main([]) == 0
    output = capsys.readouterr().out
    assert "Catalog status       READY" in output
    assert "Search ready         YES" in output
    assert "Complete             1" in output
    assert "Unavailable          1" in output
    assert "Pending              2" in output
    assert "State                COOLDOWN" in output
    assert "Progress             50.00%" in output
