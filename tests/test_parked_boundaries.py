"""Run from repository root alongside tests/test_sync_restart.py."""
from test_sync_restart import run_worker


def test_already_parked_timeout_with_healthy_catalog(tmp_path):
    run_worker(tmp_path, """
worker.bootstrap()
for _ in range(3):
    db.record_pending_products([620],change_number=100)
""")
    run_worker(tmp_path, """
scheduler.get_app_list=lambda:[400,620]
def load(ids,client=None):
    if 620 in ids:
        raise TimeoutError('only parked ID times out')
    return {i:dict(name=str(i),names={}) for i in ids}
scheduler.get_product_info=load
try: worker.bootstrap()
except scheduler.SteamRequestError as exc: print(type(exc).__name__,exc)
print(db.readiness(),db.get_pending_product_ids(),db.get_all_app_ids())
assert db.readiness()[0] and db.get_pending_product_ids()==[620]
""")


def test_parked_existing_row_during_scheduled_reconcile(tmp_path):
    run_worker(tmp_path, """
scheduler.get_app_list=lambda:[400,620]
scheduler.get_product_info=lambda ids,client=None:{i:dict(name='Old',names={}) for i in ids}
worker.bootstrap()
scheduler.get_product_info=lambda ids,client=None:{}
scheduler.get_changes_since=lambda n,client=None:dict(current_change_number=101,apps=[620])
for _ in range(3):
    try: scheduler.check_changelist()
    except scheduler.IncompleteProductResponse: pass
assert db.get_state('change_number')=='101' and db.get_pending_product_ids()==[620]
db.set_state('reconcile_last_completed_at','1')
""")
    run_worker(tmp_path, """
scheduler.get_app_list=lambda:[400,620]
for _ in range(2):
    try:
        worker.bootstrap()
        break
    except scheduler.IncompleteProductResponse as exc: print(exc)
print(db.readiness(),db.get_pending_product_ids(),db.get_app_by_id(400)['name'])
assert db.readiness()[0] and db.get_pending_product_ids()==[620]
assert db.get_app_by_id(400)['name']=='400'
assert db.get_app_by_id(620)['name']=='Old'
""")


def test_empty_catalog_never_ready_with_all_parked(tmp_path):
    run_worker(tmp_path, """
db.init_db()
for _ in range(3): db.record_pending_products([620])
scheduler.get_app_list=lambda:[620]
try: worker.bootstrap()
except (scheduler.SteamRequestError, RuntimeError): pass
assert not db.readiness()[0] and db.get_pending_product_ids()==[620]
""")


def test_below_threshold_is_strict(tmp_path):
    run_worker(tmp_path, """
worker.bootstrap()
db.record_pending_products([620])
scheduler.get_app_list=lambda:[400,620]
try: worker.bootstrap()
except scheduler.IncompleteProductResponse: pass
assert not db.readiness()[0] and db.get_pending_product_ids()==[620]
""")
