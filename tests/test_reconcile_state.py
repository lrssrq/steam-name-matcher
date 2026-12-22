"""Offline tests for schema-4 upgrades and interrupted task transitions."""
from unittest.mock import patch

import config
import db
import pytest
import scheduler


@pytest.fixture(autouse=True)
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", str(tmp_path / "upgrade.db"))
    monkeypatch.setattr(config, "PENDING_PRODUCT_PARK_AFTER", 3)
    db.init_db()
    db.ensure_fts()
    db.insert_app(400, "Old", {})
    db.insert_app(620, "Old", {})
    db.set_state("change_number", 100)
    for _ in range(3):
        db.record_pending_products([620], change_number=100)


def missing(ids, client):
    return {i: dict(name="New", names={}) for i in ids if i != 620}


def force(loader=missing):
    return scheduler.check_changelist(
        client=object(), retries=0, product_loader=loader,
        app_list_loader=lambda: [400, 620],
        changes_loader=lambda *a: dict(current_change_number=101,
                                       apps=[], force_full_app_update=True))


def expect_blocked():
    try:
        force()
    except scheduler.SteamRequestError:
        pass
    print({k:db.get_state(k) for k in ("change_number","reconcile_last_task_key",
                                       "reconcile_last_task_mode","reconcile_task_mode")})
    assert db.get_state("change_number") == "100"
    assert db.get_pending_product_ids() == [620]


def test_legacy_completed_key_without_mode_requires_recheck():
    # Old code could complete force:101 via routine reconciliation before cursor commit.
    db.set_state("reconcile_last_task_key", "force:101")
    db.set_state("reconcile_last_completed_at", "1700000000")
    db.set_state("reconcile_running", "0")
    expect_blocked()


def test_crash_before_force_mode_commit():
    scheduler.reconcile_catalog(client=object(), retries=0, product_loader=missing)
    original = db.set_state

    class PowerCut(BaseException):
        pass

    def interrupt(key, value):
        if key == "reconcile_task_mode" and value == "force":
            raise PowerCut()
        original(key,value)

    with patch.object(db,"set_state",interrupt):
        try:
            force()
        except (PowerCut,scheduler.SteamRequestError):
            pass
    # Worker resumes the outstanding task before check_changelist.
    try:
        scheduler.reconcile_catalog(client=object(), retries=0, product_loader=missing)
    except scheduler.SteamRequestError:
        pass
    expect_blocked()


def test_legacy_running_force_without_mode_stays_strict():
    db.set_state("reconcile_task_key", "force:101")
    db.set_state("reconcile_running", "1")
    db.set_state("reconcile_cursor", "400")
    with pytest.raises(scheduler.SteamRequestError):
        scheduler.reconcile_catalog(client=object(), retries=0, product_loader=missing)
    expect_blocked()
    force(lambda ids,c: {i:dict(name="New",names={}) for i in ids})
    assert db.get_state("change_number") == "101"
    assert db.get_pending_product_ids() == []
