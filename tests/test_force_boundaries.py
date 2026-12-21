"""Offline regression tests. Copy to tests/ and run pytest from repo root."""
import pytest
import config
import db
import scheduler


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", str(tmp_path / "sync.db"))
    monkeypatch.setattr(config, "PENDING_PRODUCT_PARK_AFTER", 3)
    monkeypatch.setattr(config, "CHUNK_SIZE", 200)
    db.init_db()
    db.ensure_fts()
    db.insert_app(400, "Old", {})
    db.set_state("change_number", "100")
    for _ in range(3):
        db.record_pending_products([620], change_number=100)


def available(ids, client):
    return {i: {"name": "New", "names": {}} for i in ids if i == 400}


def forced(loader=available):
    return scheduler.check_changelist(
        client=object(), retries=0,
        app_list_loader=lambda: [400, 620],
        changes_loader=lambda *a: dict(current_change_number=101, apps=[], force_full_app_update=True),
        product_loader=loader,
    )


def try_forced():
    try:
        forced()
    except scheduler.SteamRequestError:
        pass
    print("cursor", db.get_state("change_number"), "last task", db.get_state("reconcile_last_task_key"),
          "pending", db.get_pending_product_ids(), "ids", sorted(db.get_all_app_ids()))


def test_forced_new_id_must_not_be_skipped():
    try_forced()
    assert db.get_state("change_number") == "100"
    assert db.get_pending_product_ids() == [620]


def test_routine_resume_cannot_certify_incomplete_force():
    db.insert_app(620, "Old", {})
    try_forced()
    assert db.get_state("change_number") == "100"
    # Same sequence as worker.main after a failed PICS request.
    try:
        scheduler.reconcile_catalog(client=object(), retries=0, product_loader=available)
    except scheduler.SteamRequestError:
        pass
    try_forced()
    assert db.get_state("change_number") == "100"
    assert db.get_state("reconcile_last_task_key") != "force:101"


def test_forced_recovery_advances_only_after_success():
    db.insert_app(620, "Old", {})
    try_forced()
    assert db.get_state("change_number") == "100"
    forced(lambda ids,c: {i:dict(name="New",names={}) for i in ids})
    assert db.get_state("change_number") == "101"
    assert db.get_pending_product_ids() == []
    assert db.get_app_by_id(620)["name"] == "New"


def test_regular_timeout_must_keep_cursor():
    def offline(ids,client):
        raise TimeoutError("offline")
    with pytest.raises(scheduler.SteamRequestError):
        scheduler.check_changelist(client=object(), retries=0, product_loader=offline,
            changes_loader=lambda *a:dict(current_change_number=101,apps=[400,620]))
    assert db.get_state("change_number") == "100"
    assert db.get_app_by_id(400)["name"] == "Old"


def test_mixed_delta_updates_healthy_and_defers_parked():
    db.insert_app(620, "Old", {})
    result=scheduler.check_changelist(client=object(), retries=0, product_loader=available,
        changes_loader=lambda *a:dict(current_change_number=101,apps=[400,620]))
    assert db.get_state("change_number") == "101"
    assert db.get_app_by_id(400)["name"] == "New"
    assert db.get_app_by_id(620)["name"] == "Old"
    assert result["parked_ids"] == [620]
    assert db.get_pending_product_ids() == [620]
