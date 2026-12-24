from __future__ import annotations

import sqlite3

import pytest

import db


def test_first_init_creates_schema_5_tables_and_indexes(test_config):
    db.init_db()
    conn = db.get_conn(readonly=True)
    try:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == db.DATABASE_APPLICATION_ID
        assert db.get_state("database_format", conn) == "steam-name-matcher-catalog-v2"
        assert db.get_state("schema_version", conn) == "5"
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"apps", "app_localized_names", "apps_fts", "state", "pending_products"} <= tables
        app_columns = {row["name"] for row in conn.execute("PRAGMA table_info(apps)")}
        assert {
            "app_id", "store_name", "pics_name", "name", "name_key",
            "pics_status", "change_number", "pics_checked_at", "updated_at",
        } <= app_columns
        indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"idx_apps_name_key", "idx_apps_pics_status", "idx_localized_name_key"} <= indexes
    finally:
        conn.close()


def test_old_database_is_rejected_without_modification(test_config):
    db_path = test_config.DATABASE
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE apps (app_id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO apps VALUES (620, 'Old Portal');
            INSERT INTO state VALUES ('database_format', 'steam-name-matcher-catalog-v1');
            INSERT INTO state VALUES ('schema_version', '1');
            """
        )
        conn.commit()
    finally:
        conn.close()
    before = open(db_path, "rb").read()
    with pytest.raises(db.DatabaseFormatError):
        db.init_db()
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT name FROM apps WHERE app_id=620").fetchone()[0] == "Old Portal"
        assert conn.execute("SELECT COUNT(*) FROM state").fetchone()[0] == 2
    finally:
        conn.close()
    assert open(db_path, "rb").read() == before


def test_catalog_names_publish_search_and_respect_pics_priority(catalog):
    assert db.get_app_by_id(620)["name"] == "Portal 2"
    assert db.find_exact_matches("传送门2")[0]["app_id"] == 620
    db.apply_catalog_entries([(620, "Portal 2 Store Renamed")])
    assert db.get_app_by_id(620)["store_name"] == "Portal 2 Store Renamed"
    assert db.get_app_by_id(620)["name"] == "Portal 2"
    db.commit_pics_results(
        [
            {
                "app_id": 9102,
                "status": "complete",
                "pics_name": "",
                "names": {},
            }
        ]
    )
    assert db.get_app_by_id(9102) is not None


def test_base_name_fallback_waits_for_pics_then_uses_pics_name(empty_catalog):
    db.apply_catalog_entries([(10, "Store Name"), (20, "Second Store")])
    db.rebuild_fts()
    db.set_states({"catalog_status": "ready", "service_ready": "1"})
    assert db.readiness() == (True, "ready")
    assert db.get_app_by_id(10)["name"] == "Store Name"
    assert db.get_app_by_id(10)["pics_status"] == "pending"
    db.commit_pics_results(
        [
            {
                "app_id": 10,
                "status": "complete",
                "pics_name": "PICS Name",
                "names": {"schinese": "中文名"},
            }
        ]
    )
    assert db.get_app_by_id(10)["name"] == "PICS Name"
    assert db.get_app_by_id(10)["localized"] == {"schinese": "中文名"}
    assert db.find_exact_matches("Store Name") == []
    assert db.find_exact_matches("中文名")[0]["app_id"] == 10


def test_fts_rebuild_recovers_count_mismatch(catalog):
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts WHERE rowid = 620")
        conn.commit()
    finally:
        conn.close()
    assert db.ensure_fts() is True
    assert db.validate_fts()


def test_readiness_checks_catalog_state_and_fts(empty_catalog):
    assert db.readiness() == (False, "catalog_not_ready")
    db.apply_catalog_entries([(10, "Game"), (20, "Other")])
    db.rebuild_fts()
    assert db.readiness() == (False, "catalog_not_ready")
    db.set_states({"catalog_status": "ready", "service_ready": "1"})
    assert db.readiness() == (True, "ready")
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts")
        conn.commit()
    finally:
        conn.close()
    assert db.readiness() == (False, "fts_incomplete")


def test_pending_queue_backoff_and_status_transition(empty_catalog):
    db.apply_catalog_entries([(31, "One"), (32, "Two")])
    attempts = db.queue_pending_products([31, 32], error="omitted", now=1000)
    assert attempts == {31: 1, 32: 1}
    assert db.get_app_by_id(31)["pics_status"] == "retry"
    assert db.get_due_pending_product_ids(now=1059) == []
    assert db.get_due_pending_product_ids(now=1060) == [31, 32]
    db.commit_pics_results([{"app_id": 31, "status": "complete", "pics_name": "One", "names": {}}])
    assert db.count_pending_products() == 1
    assert db.get_app_by_id(31)["pics_status"] == "complete"


def test_set_states_rolls_back_on_error(empty_catalog, monkeypatch):
    original = db._set_state_in_conn
    calls = {"count": 0}

    def flaky(conn, key, value):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("boom")
        return original(conn, key, value)

    monkeypatch.setattr(db, "_set_state_in_conn", flaky)
    with pytest.raises(RuntimeError):
        db.set_states({"first": "1", "second": "2"})
    assert db.get_state("first") is None
    assert db.get_state("second") is None
