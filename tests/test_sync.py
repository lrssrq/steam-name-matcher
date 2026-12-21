from __future__ import annotations

import pytest

import db
import scheduler
from steam_utils import SteamRequestError


class FakeClient:
    connected = True

    def disconnect(self):
        self.connected = False


def _products(app_ids, label="Game"):
    return {
        app_id: {
            "name": f"{label} {app_id}",
            "names": {
                "english": f"{label} {app_id}",
                "schinese": f"{label}中文{app_id}",
            },
        }
        for app_id in app_ids
    }


def test_initialize_resumes_from_saved_progress_without_prompt(empty_catalog):
    failed_once = {"value": False}

    def flaky_loader(app_ids, client):
        if 3 in app_ids and not failed_once["value"]:
            failed_once["value"] = True
            raise RuntimeError("simulated mid-initialization chunk failure")
        return _products(app_ids)

    with pytest.raises(SteamRequestError):
        scheduler.initialize_catalog(
            client=FakeClient(),
            app_list_loader=lambda: [1, 2, 3, 4, 5],
            product_loader=flaky_loader,
            retries=0,
        )

    assert db.get_state("init_progress") == "2"
    assert db.get_state("init_status") == "failed"
    assert "Steam product chunk failed" in (db.get_state("last_init_error") or "")
    assert db.get_all_app_ids() == {1, 2}
    assert db.get_app_by_id(1)["name"] == "Game 1"

    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: [1, 2, 3, 4, 5],
        product_loader=_products,
        retries=0,
    )

    assert result == {"status": "complete", "total": 5, "inserted": 3}
    assert db.get_state("init_progress") == "5"
    assert db.get_state("init_status") == "complete"
    assert db.get_state("last_init_error") == ""
    assert db.get_all_app_ids() == {1, 2, 3, 4, 5}
    conn = db.get_conn(readonly=True)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM app_localized_names WHERE app_id = 3"
        ).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM apps_fts").fetchone()[0] == 5
    finally:
        conn.close()


def test_initialize_backfills_ids_missing_before_imported_checkpoint(empty_catalog):
    db.upsert_apps([(3, "Existing 3", {"english": "Existing 3"})])
    db.set_state("init_progress", "4")
    fetched: list[list[int]] = []

    def loader(app_ids, client):
        fetched.append(list(app_ids))
        return _products(app_ids)

    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: [1, 2, 3, 4, 5],
        product_loader=loader,
        retries=0,
    )

    assert result["status"] == "complete"
    assert db.get_all_app_ids() == {1, 2, 3, 4, 5}
    # IDs 1, 2 and 4 were before/at the saved index except 5, which the resumed
    # main loop fetched.  The gap pass discovers 1, 2, 4 without relying only
    # on the saved index.
    flat = [app_id for chunk in fetched for app_id in chunk]
    assert sorted(flat) == [1, 2, 4, 5]
    assert db.get_state("init_progress") == "5"


def test_changelist_partial_failure_does_not_advance_and_retry_is_idempotent(
    empty_catalog,
):
    db.upsert_apps(
        [
            (1, "Old 1", {"english": "Old 1"}),
            (2, "Old 2", {"english": "Old 2"}),
            (3, "Old 3", {"english": "Old 3"}),
        ],
        change_number=100,
    )
    db.set_state("change_number", "100")
    fail_third = {"enabled": True}
    changes_calls: list[int] = []

    def changes_loader(change_number, client):
        changes_calls.append(change_number)
        return {
            "apps": [1, 2, 3],
            "packages": [],
            "current_change_number": 200,
        }

    def product_loader(app_ids, client):
        if fail_third["enabled"] and 3 in app_ids:
            raise RuntimeError("simulated failure in the final change chunk")
        return _products(app_ids, label="New")

    with pytest.raises(SteamRequestError):
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=changes_loader,
            product_loader=product_loader,
            retries=0,
        )

    # Chunk one was written, but no progress was claimed for the failed window.
    assert db.get_state("change_number") == "100"
    assert db.get_app_by_id(1)["name"] == "New 1"
    assert db.get_app_by_id(2)["name"] == "New 2"
    assert db.get_app_by_id(3)["name"] == "Old 3"
    assert db.get_state("last_sync_success_at") is None
    assert "Steam product chunk failed" in (db.get_state("last_sync_error") or "")
    assert db.get_state("last_sync_attempt_at") is not None

    fail_third["enabled"] = False
    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=product_loader,
        retries=0,
    )

    assert changes_calls == [100, 100]
    assert result["status"] == "updated"
    assert result["previous"] == 100
    assert result["advanced_to"] == 200
    assert db.get_state("change_number") == "200"
    assert db.get_app_by_id(3)["name"] == "New 3"
    assert db.get_state("last_sync_result") == "updated"
    assert db.get_state("last_sync_error") == ""
    assert db.get_state("last_sync_success_at") is not None
    conn = db.get_conn(readonly=True)
    try:
        for app_id in (1, 2, 3):
            assert conn.execute(
                "SELECT COUNT(*) FROM app_localized_names WHERE app_id = ?",
                (app_id,),
            ).fetchone()[0] == 2
            assert conn.execute(
                "SELECT COUNT(*) FROM apps_fts WHERE rowid = ?", (app_id,)
            ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT change_number FROM apps WHERE app_id = 1"
        ).fetchone()[0] == 200
    finally:
        conn.close()


def test_changelist_request_failure_leaves_state_and_reports_error(empty_catalog):
    db.upsert_apps([(1, "Game 1", {"english": "Game 1"})], change_number=100)
    db.set_state("change_number", "100")

    def failing_changes(change_number, client):
        raise RuntimeError("PICS request timed out")

    with pytest.raises(SteamRequestError):
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=failing_changes,
            product_loader=lambda ids, client: (_ for _ in ()).throw(
                AssertionError("product info must not run without a change list")
            ),
            retries=0,
        )

    assert db.get_state("change_number") == "100"
    assert db.get_state("last_sync_success_at") is None
    assert "PICS changes request" in (db.get_state("last_sync_error") or "")
    assert db.get_app_by_id(1)["name"] == "Game 1"


def test_changelist_success_without_changes_advances_to_reported_target(empty_catalog):
    db.set_state("change_number", "300")

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=lambda change, client: {
            "apps": [],
            "packages": [],
            "current_change_number": 350,
        },
        product_loader=lambda ids, client: (_ for _ in ()).throw(
            AssertionError("no product fetch expected")
        ),
        retries=0,
    )

    assert result["status"] == "no_changes"
    assert result["previous"] == 300
    assert result["advanced_to"] == 350
    assert db.get_state("change_number") == "350"
    assert db.get_state("last_sync_result") == "no_changes"
    assert db.get_state("last_sync_success_at") is not None


def test_changelist_baseline_when_no_change_number_is_saved(empty_catalog, monkeypatch):
    monkeypatch.setattr(scheduler, "get_change_number", lambda client: 250)

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=lambda change, client: (_ for _ in ()).throw(
            AssertionError("baseline must not ask for changes since 0")
        ),
        product_loader=lambda ids, client: (_ for _ in ()).throw(
            AssertionError("no product fetch expected")
        ),
        retries=0,
    )

    assert result["status"] == "baseline"
    assert result["advanced_to"] == 250
    assert db.get_state("change_number") == "250"


def test_reconcile_repairs_stale_names_and_resumes_after_chunk_failure(empty_catalog):
    empty_catalog.CHUNK_SIZE = 1
    db.upsert_apps(
        [
            (10, "Old 10", {"english": "Old 10"}),
            (20, "Old 20", {"english": "Old 20"}),
            (30, "Old 30", {"english": "Old 30"}),
        ],
        change_number=777,
    )
    db.set_state("change_number", "777")
    db.set_state("reconcile_required", "1")
    db.set_state("reconcile_last_completed_at", "0")
    fail_twenty = {"enabled": True}
    first_run_calls: list[int] = []

    def flaky_loader(app_ids, client):
        first_run_calls.extend(app_ids)
        if fail_twenty["enabled"] and 20 in app_ids:
            raise RuntimeError("simulated reconciliation failure")
        return _products(app_ids, label="Fresh")

    with pytest.raises(SteamRequestError):
        scheduler.reconcile_catalog(
            client=FakeClient(),
            product_loader=flaky_loader,
            retries=0,
        )

    assert db.get_state("reconcile_running") == "1"
    assert db.get_state("reconcile_cursor") == "10"
    assert db.get_app_by_id(10)["name"] == "Fresh 10"
    assert db.get_app_by_id(20)["name"] == "Old 20"
    assert db.get_app_by_id(30)["name"] == "Old 30"
    assert db.get_state("change_number") == "777"

    fail_twenty["enabled"] = False
    second_run_calls: list[int] = []

    def succeeding_loader(app_ids, client):
        second_run_calls.extend(app_ids)
        return _products(app_ids, label="Fresh")

    result = scheduler.reconcile_catalog(
        client=FakeClient(),
        product_loader=succeeding_loader,
        retries=0,
    )

    assert first_run_calls == [10, 20]
    assert second_run_calls == [20, 30]
    assert result == {"status": "complete", "checked": 2, "changed": 2}
    assert db.get_app_by_id(20)["name"] == "Fresh 20"
    assert db.get_app_by_id(30)["name"] == "Fresh 30"
    assert db.get_state("reconcile_running") == "0"
    assert db.get_state("reconcile_cursor") == "30"
    assert db.get_state("reconcile_required") == "0"
    assert db.get_state("last_reconcile_error") == ""
    assert db.get_state("change_number") == "777"
    conn = db.get_conn(readonly=True)
    try:
        for app_id in (10, 20, 30):
            assert conn.execute(
                "SELECT COUNT(*) FROM app_localized_names WHERE app_id = ?",
                (app_id,),
            ).fetchone()[0] == 2
    finally:
        conn.close()

    skipped = scheduler.reconcile_catalog(
        client=FakeClient(),
        product_loader=lambda ids, client: (_ for _ in ()).throw(
            AssertionError("fresh reconciliation should be skipped")
        ),
        retries=0,
    )
    assert skipped == {"status": "skipped", "checked": 0, "changed": 0}
