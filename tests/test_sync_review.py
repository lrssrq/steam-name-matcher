"""Copy into tests/ and run from the repo root: python -m pytest tests/test_sync_review.py -q -s. Offline only."""
import pytest
import config, db, scheduler
from steam.client.builtins.apps import Apps
from steam.core.msg import MsgProto
from steam.enums.emsg import EMsg

@pytest.fixture(autouse=True)
def isolated(tmp_path,monkeypatch):
    monkeypatch.setattr(config,'DATABASE',str(tmp_path/'test.db'))
    monkeypatch.setattr(config,'CHUNK_SIZE',2)
    db.init_db()
    db.ensure_fts()
    db.set_state('change_number','100')

def product(name):
    return dict(name=name,names={})

def test_force_does_not_skip_earlier_ids_after_interrupt():
    for i in (1,2,3):
        db.insert_app(i,'Old',{})
    def interrupted(ids,client):
        if 3 in ids:
            return {}
        return {i:product('Old') for i in ids}
    with pytest.raises(scheduler.IncompleteProductResponse):
        scheduler.reconcile_catalog(client=object(),product_loader=interrupted,
            mode=scheduler.ReconcileMode.FORCE,retries=0)
    assert db.get_state('reconcile_cursor')=='2'
    outcome=scheduler.check_changelist(client=object(),retries=0,
        app_list_loader=lambda:[1,2,3],
        changes_loader=lambda *a:dict(current_change_number=101,apps=[],force_full_app_update=True),
        product_loader=lambda ids,c:{i:product('New') for i in ids})
    names=[db.get_app_by_id(i)['name'] for i in (1,2,3)]
    print('force:',outcome['advanced_to'],names)
    assert names==['New']*3

def test_pending_tail_eventually_served():
    db.record_pending_products([1,2,3],change_number=100)
    calls=[]
    def get(ids,c):
        calls.append(list(ids))
        return {3:product('Available')} if 3 in ids else {}
    for _ in range(5):
        scheduler.retry_pending_products(client=object(),retries=0,product_loader=get)
    print('pending:',calls,db.get_pending_product_ids())
    assert db.get_app_by_id(3) is not None

class Raw(Apps):
    def __init__(self): pass
    def get_access_tokens(self,**kwargs): return {}
    def send_job(self,msg):return 1
    def wait_event(self,*args,**kwargs):
        msg=MsgProto(EMsg.ClientPICSProductInfoResponse)
        item=msg.body.apps.add()
        item.appid=400
        item.buffer=b'"appinfo" { "common" {\x00'
        return [msg]

def test_malformed_vdf_not_silently_discarded():
    db.record_pending_products([400],change_number=100)
    try:
        scheduler.check_changelist(client=Raw(),retries=0,
            changes_loader=lambda *a:dict(current_change_number=101,apps=[400]))
    except scheduler.SteamRequestError:
        pass
    print('malformed:',db.get_state('change_number'),db.get_pending_product_ids(),db.get_state('last_sync_unavailable_ids'))
    assert db.get_state('change_number')=='100' or 400 in db.get_pending_product_ids()

def test_park_threshold_is_per_app(monkeypatch):
    monkeypatch.setattr(config,'PENDING_PRODUCT_PARK_AFTER',3)
    for _ in range(2):
        db.record_pending_products([400],change_number=101)
    try:
        scheduler.check_changelist(client=object(),retries=0,
            changes_loader=lambda *a:dict(current_change_number=102,apps=[400,620]),
            product_loader=lambda ids,c:{})
    except scheduler.SteamRequestError:
        pass
    print('threshold:',db.get_state('change_number'),db.get_state('last_sync_parked_ids'))
    assert db.get_state('change_number')=='100'
