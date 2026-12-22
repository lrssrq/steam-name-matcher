from __future__ import annotations

import sqlite3

import pytest

import db


def _index_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA index_list({table})").fetchall()}


def test_localized_names_app_id_index_is_created_and_used(catalog):
    conn = db.get_conn(readonly=True)
    try:
        assert "idx_app_localized_names_app_id" in _index_names(conn, "app_localized_names")
        plan = conn.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT lang, name FROM app_localized_names WHERE app_id IN (?, ?)",
            (400, 620),
        ).fetchall()
        detail = " ".join(str(row[-1]) for row in plan)
        assert "idx_app_localized_names_app_id" in detail
    finally:
        conn.close()


def test_first_init_creates_complete_current_format(test_config):
    db.init_db()
    db.init_db()
    conn = db.get_conn(readonly=True)
    try:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == db.DATABASE_APPLICATION_ID
        assert db.get_state("database_format", conn) == db.DATABASE_FORMAT
        assert db.get_state("schema_version", conn) == db.SCHEMA_VERSION == "1"
        assert db.get_state("fts_version", conn) == db.FTS_VERSION == "1"
        apps_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(apps)").fetchall()
        }
        localized_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(app_localized_names)").fetchall()
        }
        pending_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(pending_products)").fetchall()
        }
        assert {"app_id", "name", "name_key", "change_number", "updated_at"} <= apps_columns
        assert {"id", "app_id", "lang", "name", "name_key"} <= localized_columns
        assert "next_attempt_at" in pending_columns
        assert "idx_app_localized_names_app_id" in _index_names(conn, "app_localized_names")
        assert db._database_format_problem(conn) is None
    finally:
        conn.close()
    assert db.ensure_fts() is False


def test_existing_legacy_database_is_rejected_without_modification(test_config):
    conn = sqlite3.connect(test_config.DATABASE)
    conn.executescript(
        """
        CREATE TABLE apps (
            app_id INTEGER PRIMARY KEY,
            name TEXT,
            change_number INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE app_localized_names (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id INTEGER NOT NULL,
            lang TEXT,
            name TEXT,
            FOREIGN KEY (app_id) REFERENCES apps(app_id)
        );
        CREATE VIRTUAL TABLE apps_fts USING fts5(
            name,
            localized_names,
            tokenize='trigram'
        );
        CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT);
        """
    )
    conn.execute(
        "INSERT INTO apps (app_id, name, change_number) VALUES (?, ?, ?)",
        (620, "Portal 2", 12345),
    )
    conn.execute(
        "INSERT INTO app_localized_names (app_id, lang, name) VALUES (?, ?, ?)",
        (620, "schinese", "传送门2"),
    )
    conn.execute(
        "INSERT INTO apps_fts (rowid, name, localized_names) VALUES (?, ?, ?)",
        (620, db._normalize_fts("Portal 2"), db._normalize_fts("传送门2")),
    )
    conn.executemany(
        "INSERT INTO state (key, value) VALUES (?, ?)",
        [
            ("schema_version", "1"),
            ("change_number", "12345"),
            ("init_progress", "77"),
            ("fts_version", db.FTS_VERSION),
        ],
    )
    conn.commit()
    conn.close()

    with pytest.raises(db.DatabaseFormatError, match="application_id"):
        db.init_db()

    conn = db.get_conn(readonly=True)
    try:
        app_columns = {row["name"] for row in conn.execute("PRAGMA table_info(apps)")}
        localized_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(app_localized_names)")
        }
        assert "name_key" not in app_columns
        assert "name_key" not in localized_columns
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 0
        assert db.get_state("database_format", conn) is None
        assert conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM app_localized_names").fetchone()[0] == 1
        assert db.get_state("change_number", conn) == "12345"
        assert db.get_state("init_progress", conn) == "77"
        assert db.get_state("fts_version", conn) == db.FTS_VERSION
    finally:
        conn.close()
    assert db.readiness() == (False, "unsupported_format")


def test_current_schema_version_without_independent_format_marker_is_rejected(
    test_config,
):
    db.init_db()
    db.insert_app(620, "Portal 2", {"schinese": "传送门2"})
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM state WHERE key = 'database_format'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(db.DatabaseFormatError, match="database_format"):
        db.init_db()
    conn = db.get_conn(readonly=True)
    try:
        assert db.get_state("database_format", conn) is None
        assert db.get_state("schema_version", conn) == db.SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 1
    finally:
        conn.close()
    assert db.readiness() == (False, "unsupported_format")


def test_set_states_rolls_back_every_key_on_failure(test_config, monkeypatch):
    db.init_db()
    db.set_states({"probe_a": "old", "probe_b": "old"})
    original = db._set_state_in_conn

    def fail_on_b(conn, key, value):
        original(conn, key, value)
        if key == "probe_b":
            raise RuntimeError("simulated power cut inside state transaction")

    monkeypatch.setattr(db, "_set_state_in_conn", fail_on_b)
    with pytest.raises(RuntimeError, match="power cut"):
        db.set_states({"probe_a": "new", "probe_b": "new", "probe_c": "new"})
    assert db.get_state("probe_a") == "old"
    assert db.get_state("probe_b") == "old"
    assert db.get_state("probe_c") is None


def test_repeated_init_does_not_duplicate_rows_or_state(catalog):
    before = db.count_apps()
    readonly = db.get_conn(readonly=True)
    try:
        localized_before = readonly.execute(
            "SELECT COUNT(*) FROM app_localized_names WHERE app_id = 620"
        ).fetchone()[0]
    finally:
        readonly.close()
    db.init_db()
    db.init_db()

    assert db.count_apps() == before
    conn = db.get_conn(readonly=True)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM app_localized_names WHERE app_id = 620"
        ).fetchone()[0] == localized_before
        assert conn.execute("SELECT COUNT(*) FROM apps_fts").fetchone()[0] == before
        assert db._state_in_conn(conn, "schema_version") == db.SCHEMA_VERSION
    finally:
        conn.close()


def test_candidate_localized_names_are_fetched_in_batch_not_per_candidate(catalog):
    conn = db.get_conn(readonly=True)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        results = db.search_fuzzy("Port", limit=10, conn=conn)
    finally:
        conn.set_trace_callback(None)
        conn.close()

    assert [candidate["app_id"] for candidate in results[:2]] == [400, 620]
    assert results[0]["localized"]["schinese"] == "传送门"
    assert results[1]["localized"]["schinese"] == "传送门2"
    # FTS5 itself reads its apps_fts_config shadow table on the first MATCH;
    # exclude that tokenizer-internal statement when counting our catalog SQL.
    select_statements = [
        sql
        for sql in statements
        if sql.lstrip().upper().startswith("SELECT")
        and "apps_fts_config" not in sql
    ]
    assert len(select_statements) == 3, select_statements
    assert any("IN (" in sql for sql in select_statements)
    assert not any("WHERE app_id = ?" in sql for sql in select_statements)


def test_ensure_fts_rebuilds_when_integrity_count_mismatches(catalog):
    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts WHERE rowid = 620")
        conn.commit()
    finally:
        conn.close()

    assert db.validate_fts() is False
    assert db.ensure_fts() is True
    assert db.validate_fts() is True
    assert db.ensure_fts() is False


def test_insert_app_is_idempotent_and_updates_localized_rows(catalog):
    first = db.insert_app(9001, "Old Name", {"schinese": "旧名"}, change_number=1)
    second = db.insert_app(9001, "New Name", {"schinese": "新名"}, change_number=2)

    assert first is True
    assert second is True
    data = db.get_app_by_id(9001)
    assert data is not None
    assert data["name"] == "New Name"
    assert data["localized"] == {"schinese": "新名"}
    conn = db.get_conn(readonly=True)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM app_localized_names WHERE app_id = 9001"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM apps_fts WHERE rowid = 9001"
        ).fetchone()[0] == 1
    finally:
        conn.close()
    assert db.insert_app(9001, "New Name", {"schinese": "新名"}, 2, only_if_changed=True) is False


def test_readiness_requires_a_nonempty_catalog_and_fts(empty_catalog):
    assert db.readiness() == (False, "catalog_empty")

    db.upsert_apps([(620, "Portal 2", {"english": "Portal 2"})])
    assert db.readiness() == (True, "ready")

    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM apps_fts WHERE rowid = 620")
        conn.commit()
    finally:
        conn.close()
    assert db.readiness() == (False, "fts_empty")
