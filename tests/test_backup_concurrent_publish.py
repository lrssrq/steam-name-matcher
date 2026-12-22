"""Regression for a destination published by another writer during backup."""
import sqlite3

import backup_sqlite
import config


def test_concurrent_publication_never_overwrites(catalog, tmp_path, monkeypatch):
    output = tmp_path / "same-name.db"
    other = b"already published by another writer"
    connect = sqlite3.connect

    def connect_and_publish(*args, **kwargs):
        conn = connect(*args, **kwargs)
        if not output.exists():
            output.write_bytes(other)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect_and_publish)
    try:
        backup_sqlite.backup_database(config.DATABASE, output)
    except FileExistsError:
        assert output.read_bytes() == other
    else:
        raise AssertionError("Backup reported success despite a concurrent publication")
