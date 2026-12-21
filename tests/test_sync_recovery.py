"""Offline checks. Copy to tests/ and run python -m pytest tests/test_sync_recovery.py -q."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
import config
import db
import scheduler


def test_first_sync_covers_changes_during_bootstrap(tmp_path):
    # Import gevent-patched worker in its own interpreter, like test_worker.py.
    code = """
import worker, scheduler, db, config, json
config.STEAM_RETRIES=0
state={'number':100}
scheduler._get_persistent_client=lambda: object()
scheduler.get_change_number=lambda client=None: state['number']
scheduler.get_app_list=lambda: [400] if state['number']==100 else [400,620]
def products(ids,client=None):
    # App 620 was published after GetAppList but before the first incremental poll.
    state['number']=101
    return {i:dict(name=str(i),names={}) for i in ids}
scheduler.get_product_info=products
scheduler.get_changes_since=lambda change_number,client=None:dict(
    current_change_number=101,apps=[620] if change_number<101 else [])
worker.bootstrap()
for _ in range(2):
    print(scheduler.check_changelist())
    scheduler.reconcile_catalog()
    scheduler.retry_pending_products()
print('cursor',db.get_state('change_number'),'apps',sorted(db.get_all_app_ids()))
assert db.get_state('change_number')=='101' and 620 in db.get_all_app_ids()
"""
    env=dict(os.environ,DATABASE=str(tmp_path/'boot.db'),PYTHONPATH=str(Path('backend').resolve()))
    r=subprocess.run([sys.executable,'-B','-c',code],env=env,capture_output=True,text=True,timeout=25)
    print(r.stdout)
    assert r.returncode==0, r.stdout+r.stderr


@pytest.fixture
def queue(tmp_path,monkeypatch):
    monkeypatch.setattr(config,'DATABASE',str(tmp_path/'queue.db'))
    monkeypatch.setattr(config,'CHUNK_SIZE',2)
    monkeypatch.setattr(config,'PENDING_PRODUCT_RETRY_BASE_SECONDS',60)
    db.init_db()
    db.ensure_fts()
    db.set_state('change_number','100')


def test_batch_timeout_does_not_starve_tail(queue):
    db.record_pending_products([1,2,3],change_number=100)
    calls=[]
    def load(ids,client):
        calls.append(list(ids))
        if 1 in ids:
            raise TimeoutError('batch timeout')
        return {i:dict(name=str(i),names={}) for i in ids}
    for _ in range(5):
        try:
            scheduler.retry_pending_products(client=object(),retries=0,product_loader=load)
        except scheduler.SteamRequestError:
            pass
    print('calls',calls)
    assert db.get_app_by_id(3) is not None, calls


def test_failed_upsert_preserves_existing_pending_item(queue):
    db.record_pending_products([400],change_number=99)
    conn=db.get_conn()
    try:
        conn.execute("CREATE TRIGGER reject_insert BEFORE INSERT ON apps BEGIN SELECT RAISE(ABORT,'simulated failure'); END")
        conn.commit()
    finally:
        conn.close()
    try:
        scheduler.check_changelist(client=object(),retries=0,
            changes_loader=lambda *a:dict(current_change_number=101,apps=[400]),
            product_loader=lambda ids,c:{400:dict(name='Portal',names={})})
    except (sqlite3.Error,scheduler.SteamRequestError):
        pass
    print('cursor',db.get_state('change_number'),'pending',db.get_pending_product_ids())
    assert db.get_state('change_number')=='100'
    assert db.get_app_by_id(400) is None
    assert 400 in db.get_pending_product_ids()
