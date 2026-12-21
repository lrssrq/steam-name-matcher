"""Offline worker and SQLite boundary tests. Run from the repository root."""
from pathlib import Path
import subprocess
import sys
import os
import sqlite3
import pytest
import config,db

PRELUDE="""
import worker, scheduler, db, config
config.STEAM_RETRIES=0
config.PENDING_PRODUCT_PARK_AFTER=3
scheduler._get_persistent_client=lambda:object()
scheduler.get_change_number=lambda client=None:100
scheduler.get_app_list=lambda:[400]
scheduler.get_product_info=lambda ids,client=None:{i:dict(name=str(i),names={}) for i in ids if i==400}
scheduler.get_changes_since=lambda n,client=None:dict(current_change_number=n,apps=[])
"""

def run_worker(tmp_path,script):
    env=dict(os.environ,DATABASE=str(tmp_path/'worker.db'),PYTHONPATH=str(Path('backend').resolve()))
    proc=subprocess.run([sys.executable,'-B','-c',PRELUDE+script],env=env,text=True,capture_output=True,timeout=30)
    print(proc.stdout)
    if proc.returncode:
        pytest.fail(proc.stdout+proc.stderr[:1300])

def test_parked_id_does_not_block_restart(tmp_path):
    run_worker(tmp_path,"""
worker.bootstrap()
scheduler.get_changes_since=lambda n,client=None:dict(current_change_number=101,apps=[620])
for _ in range(3):
    try: scheduler.check_changelist()
    except scheduler.IncompleteProductResponse: pass
print('before restart',db.readiness(),db.get_pending_product_ids(),db.get_state('change_number'))
assert db.get_state('change_number')=='101' and db.get_pending_product_ids()==[620]
""")
    run_worker(tmp_path,"""
scheduler.get_app_list=lambda:[400,620]
for _ in range(3):
    try:
        worker.bootstrap()
        break
    except scheduler.IncompleteProductResponse as exc:
        print(str(exc),db.readiness(),db.get_pending_product_ids())
assert db.readiness()[0] and db.get_pending_product_ids()==[620]
""")

def test_interrupted_baseline_preserved(tmp_path):
    run_worker(tmp_path,"""
scheduler.get_app_list=lambda:[400,620]
try: worker.bootstrap()
except scheduler.IncompleteProductResponse: pass
assert db.get_state('change_number')=='100' and not db.readiness()[0]
""")
    run_worker(tmp_path,"""
scheduler.get_change_number=lambda client=None:102
scheduler.get_product_info=lambda ids,client=None:{i:dict(name=str(i),names={}) for i in ids}
scheduler.get_changes_since=lambda n,client=None:dict(current_change_number=102,apps=[620] if n==100 else [])
worker.bootstrap()
assert db.readiness()[0] and db.get_all_app_ids()=={400,620}
assert db.get_state('change_number')=='102'
""")

def test_pending_delete_error_rolls_back_app(tmp_path,monkeypatch):
    monkeypatch.setattr(config,'DATABASE',str(tmp_path/'rollback.db'))
    db.init_db()
    db.ensure_fts()
    db.insert_app(400,'Old',{})
    db.record_pending_products([400])
    conn=db.get_conn()
    try:
        conn.execute("CREATE TRIGGER stop_delete BEFORE DELETE ON pending_products BEGIN SELECT RAISE(ABORT,'blocked'); END")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(sqlite3.Error):
        db.upsert_apps([(400,'New',{})],clear_pending_ids=[400])
    assert db.get_app_by_id(400)['name']=='Old'
    assert db.get_pending_product_ids()==[400]

def test_bootstrap_recovered_item_leaves_queue(tmp_path):
    run_worker(tmp_path,"""
worker.bootstrap()
scheduler.get_changes_since=lambda n,client=None:dict(current_change_number=101,apps=[620])
for _ in range(3):
    try: scheduler.check_changelist()
    except scheduler.IncompleteProductResponse: pass
assert db.get_pending_product_ids()==[620]
""")
    run_worker(tmp_path,"""
scheduler.get_app_list=lambda:[400,620]
scheduler.get_product_info=lambda ids,client=None:{i:dict(name=str(i),names={}) for i in ids}
worker.bootstrap()
print('recovered:',db.get_all_app_ids(),db.get_pending_product_ids(),db.readiness())
assert db.get_app_by_id(620) and not db.get_pending_product_ids()
""")
