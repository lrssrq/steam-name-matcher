"""Offline RC checks. Copy next to tests/test_sync_restart.py and run from repo root."""
import sqlite3

import pytest
import config
import db
import scheduler
from test_sync_restart import run_worker


def test_first_boot_does_not_immediately_repeat_full_fetch(tmp_path):
    run_worker(tmp_path, """
config.CHUNK_SIZE = 2
scheduler.get_app_list=lambda:[400,620,730]
calls=[]
def load(ids,client=None):
    calls.append(list(ids))
    return {i:dict(name=str(i),names={}) for i in ids}
scheduler.get_product_info=load
result=worker.bootstrap()
print(calls,result["reconcile"])
assert db.readiness()[0]
assert sorted(i for batch in calls for i in batch)==[400,620,730]
""")


def test_foreign_header_with_no_tables_is_not_overwritten(tmp_path,monkeypatch):
    path=tmp_path/"foreign.db"
    monkeypatch.setattr(config,"DATABASE",str(path))
    conn=sqlite3.connect(path)
    conn.execute("PRAGMA application_id=123456")
    conn.execute("PRAGMA user_version=7")
    conn.close()
    before=path.read_bytes()
    try:
        db.init_db()
    except db.DatabaseFormatError:
        assert path.read_bytes()==before
    else:
        conn=sqlite3.connect(path)
        header=conn.execute("PRAGMA application_id").fetchone()[0]
        conn.close()
        pytest.fail(f"Foreign application_id overwritten: 123456 -> {header}")


def test_invalid_running_cursor_recovers_or_fails_explicitly(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"DATABASE",str(tmp_path/"catalog.db"))
    db.init_db()
    db.insert_app(400,"Old",{})
    db.set_states(dict(reconcile_running=1,reconcile_task_key="standard",
                       reconcile_task_mode="routine",reconcile_cursor="bad"))
    scheduler.reconcile_catalog(client=object(), retries=0,
        product_loader=lambda ids,c:{i:dict(name="New",names={}) for i in ids})
    assert db.get_app_by_id(400)["name"]=="New"


def test_empty_file_supported_and_reopening_preserves_data(tmp_path,monkeypatch):
    path=tmp_path/"new.db"
    path.touch()
    monkeypatch.setattr(config,"DATABASE",str(path))
    db.init_db()
    db.insert_app(400,"Portal",{})
    db.init_db()
    assert db.get_app_by_id(400)["name"]=="Portal"
