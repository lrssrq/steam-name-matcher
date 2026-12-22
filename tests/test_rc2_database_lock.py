"""Copy to tests/ and run python -m pytest tests/test_rc2_database_lock.py."""
import sqlite3

import pytest

import config
import db


def test_exclusive_lock_is_not_a_format_error(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", str(tmp_path / "catalog.db"))
    db.init_db()
    db.insert_app(400, "Portal", {})
    lock = db.get_conn()
    original = db.get_conn
    try:
        assert lock.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone()[0] == "exclusive"
        lock.execute("BEGIN EXCLUSIVE")
        with monkeypatch.context() as patch:
            patch.setattr(db, "get_conn", lambda: original(timeout=0.1))
            with pytest.raises(sqlite3.OperationalError) as caught:
                db.init_db()
            assert caught.value.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    finally:
        lock.rollback()
        lock.close()
    db.init_db()
    assert db.get_app_by_id(400)["name"] == "Portal"


def test_foreign_database_remains_untouched(tmp_path, monkeypatch):
    path = tmp_path / "other.db"
    monkeypatch.setattr(config, "DATABASE", str(path))
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    before = path.read_bytes()
    with pytest.raises(db.DatabaseFormatError):
        db.init_db()
    assert path.read_bytes() == before
