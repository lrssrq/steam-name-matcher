"""Current-format reconciliation state, cursor recovery, and crash-consistency tests."""
import config
import db
import pytest
import scheduler


@pytest.fixture(autouse=True)
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", str(tmp_path / "state.db"))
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
        client=object(),
        retries=0,
        product_loader=loader,
        app_list_loader=lambda: [400, 620],
        changes_loader=lambda *a: dict(
            current_change_number=101,
            apps=[],
            force_full_app_update=True,
        ),
    )


def test_invalid_running_task_state_is_discarded_and_restarted_strictly():
    db.set_state("reconcile_running", "1")
    db.set_state("reconcile_task_key", "force:101")
    db.set_state("reconcile_task_mode", "routine")
    db.set_state("reconcile_cursor", "620")

    with pytest.raises(scheduler.SteamRequestError):
        scheduler.reconcile_catalog(
            client=object(),
            retries=0,
            product_loader=missing,
            mode=scheduler.ReconcileMode.FORCE,
            task_key="force:101",
        )

    assert db.get_state("reconcile_running") == "1"
    assert db.get_state("reconcile_task_key") == "force:101"
    assert db.get_state("reconcile_task_mode") == "force"
    # The corrupt cursor was discarded, so the strict pass rechecks both rows.
    assert db.get_state("reconcile_cursor") == "0"
    assert db.get_state("reconcile_last_task_key") is None
    assert db.get_state("change_number") == "100"


def test_task_creation_state_transaction_failure_leaves_no_partial_state(
    monkeypatch,
):
    original = db.set_states

    def fail_task_creation(values):
        if "reconcile_running" in values:
            raise RuntimeError("simulated power cut before task commit")
        return original(values)

    monkeypatch.setattr(db, "set_states", fail_task_creation)
    with pytest.raises(RuntimeError, match="power cut"):
        scheduler.reconcile_catalog(
            client=object(),
            retries=0,
            product_loader=missing,
        )
    assert db.get_state("reconcile_running") is None
    assert db.get_state("reconcile_task_key") is None
    assert db.get_state("reconcile_task_mode") is None
    assert db.get_state("reconcile_cursor") is None
    assert db.get_state("change_number") == "100"


def test_failed_completion_keeps_force_task_resumable(monkeypatch):
    original = db.set_states

    def fail_completion(values):
        if "reconcile_last_task_key" in values:
            raise RuntimeError("simulated power cut before completion commit")
        return original(values)

    def available(ids, client):
        return {i: dict(name="New", names={}) for i in ids}

    with monkeypatch.context() as patch:
        patch.setattr(db, "set_states", fail_completion)
        with pytest.raises(RuntimeError, match="power cut"):
            force(available)

    # Completion was not committed, so the strict task is still running and
    # the change number is untouched.
    assert db.get_state("reconcile_running") == "1"
    assert db.get_state("reconcile_task_key") == "force:101"
    assert db.get_state("reconcile_task_mode") == "force"
    assert db.get_state("reconcile_last_task_key") is None
    assert db.get_state("change_number") == "100"

    # Retrying the same force task resumes and can now commit completion.
    result = force(available)
    assert result["status"] == "updated"
    assert db.get_state("reconcile_running") == "0"
    assert db.get_state("reconcile_last_task_key") == "force:101"
    assert db.get_state("reconcile_last_task_mode") == "force"
    assert db.get_state("change_number") == "101"
    assert db.get_pending_product_ids() == []
