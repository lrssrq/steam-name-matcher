from __future__ import annotations

import pytest
from gevent.timeout import Timeout

import db
import scheduler
from steam_utils import AppList, SteamRequestError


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


def test_initialize_uses_get_applist_names_when_pics_has_no_name(empty_catalog):
    entries = [
        (1, "AppList Name One"),
        (2, "AppList Name Two"),
        (3, "PICS Name Three"),
    ]

    def loader(app_ids, client):
        result = {}
        for app_id in app_ids:
            if app_id == 3:
                result[app_id] = {
                    "name": "PICS Name Three",
                    "names": {"schinese": "PICS 中文三"},
                }
            elif app_id == 1:
                result[app_id] = {
                    "name": "",
                    "names": {},
                    "unavailable": True,
                    "reason": "no_name",
                }
            else:
                result[app_id] = {
                    "name": "",
                    "names": {},
                    "unavailable": True,
                    "reason": "unknown_appid",
                }
        return result

    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: AppList(entries),
        product_loader=loader,
        retries=0,
    )

    assert result == {"status": "complete", "total": 3, "inserted": 3}
    assert db.get_app_by_id(1)["name"] == "AppList Name One"
    assert db.get_app_by_id(2)["name"] == "AppList Name Two"
    assert db.get_app_by_id(3)["name"] == "PICS Name Three"
    assert db.get_app_by_id(3)["localized"] == {"schinese": "PICS 中文三"}
    assert db.get_all_app_ids() == {1, 2, 3}


def test_load_app_list_carries_names_but_accepts_plain_id_loaders():
    assert scheduler._load_app_list(
        lambda: AppList([(1, " One "), (2, "")])
    ) == [(1, "One"), (2, "")]
    assert scheduler._load_app_list(lambda: [3, 3, 4]) == [(3, ""), (4, "")]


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


def test_initialize_retries_gevent_timeout_instead_of_crashing(empty_catalog):
    empty_catalog.STEAM_RETRIES = 1
    empty_catalog.STEAM_RETRY_BACKOFF_SECONDS = 0
    attempts = {"count": 0}

    def timeout_then_succeed(app_ids, client):
        attempts["count"] += 1
        if attempts["count"] == 1:
            # gevent.timeout.Timeout inherits BaseException, not Exception.
            raise Timeout(15)
        return _products(app_ids, label="Recovered")

    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: [1, 2],
        product_loader=timeout_then_succeed,
        retries=1,
    )

    assert attempts["count"] == 2
    assert result["status"] == "complete"
    assert db.get_app_by_id(1)["name"] == "Recovered 1"
    assert db.get_app_by_id(2)["name"] == "Recovered 2"


def test_fetch_chunk_retries_timeout_during_client_creation(monkeypatch):
    calls = {"clients": 0, "products": 0}

    def flaky_get_client():
        calls["clients"] += 1
        if calls["clients"] == 1:
            raise Timeout(15)
        return FakeClient()

    def product_loader(app_ids, client):
        calls["products"] += 1
        return _products(app_ids)

    monkeypatch.setattr(scheduler, "_get_persistent_client", flaky_get_client)
    monkeypatch.setattr(scheduler, "_reset_client", lambda: None)

    result = scheduler._fetch_chunk(
        [1, 2], product_loader=product_loader, retries=1
    )

    assert calls == {"clients": 2, "products": 1}
    assert result[1]["name"] == "Game 1"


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


def test_initialize_empty_product_responses_fail_readiness_and_resume_after_recovery(
    empty_catalog,
):
    def empty_loader(app_ids, client):
        return {}

    with pytest.raises(scheduler.IncompleteProductResponse) as excinfo:
        scheduler.initialize_catalog(
            client=FakeClient(),
            app_list_loader=lambda: [400, 620],
            product_loader=empty_loader,
            retries=0,
        )

    assert excinfo.value.missing_ids == [400, 620]
    assert db.get_state("init_status") == "failed"
    assert db.count_apps() == 0
    assert db.readiness() == (False, "catalog_empty")

    # The same generated app list with a working Steam response resumes and
    # produces a usable catalog.
    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: [400, 620],
        product_loader=_products,
        retries=0,
    )

    assert result == {"status": "complete", "total": 2, "inserted": 2}
    assert db.get_state("init_status") == "complete"
    assert db.get_all_app_ids() == {400, 620}
    assert db.readiness() == (True, "ready")


def test_initialize_explicitly_unavailable_only_does_not_make_an_empty_catalog_ready(
    empty_catalog,
):
    def unavailable_loader(app_ids, client):
        return {
            app_id: {"name": "", "names": {}, "unavailable": True}
            for app_id in app_ids
        }

    with pytest.raises(SteamRequestError, match="no usable Steam apps"):
        scheduler.initialize_catalog(
            client=FakeClient(),
            app_list_loader=lambda: [400, 620],
            product_loader=unavailable_loader,
            retries=0,
        )

    assert db.get_state("init_status") == "failed"
    assert db.count_apps() == 0
    assert db.readiness()[0] is False

    # Recovery works even though init_progress already covered both positions;
    # the gap pass re-fetches missing IDs and fills the catalog.
    result = scheduler.initialize_catalog(
        client=FakeClient(),
        app_list_loader=lambda: [400, 620],
        product_loader=_products,
        retries=0,
    )
    assert result["status"] == "complete"
    assert db.get_all_app_ids() == {400, 620}
    assert db.readiness() == (True, "ready")


def test_changelist_empty_product_response_keeps_old_number_and_replays(empty_catalog):
    db.upsert_apps(
        [(400, "Old 400", {"english": "Old 400"})], change_number=100
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {"apps": [400], "current_change_number": 101}

    with pytest.raises(scheduler.IncompleteProductResponse) as excinfo:
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=changes_loader,
            product_loader=lambda app_ids, client: {},
            retries=0,
        )

    assert excinfo.value.missing_ids == [400]
    assert db.get_state("change_number") == "100"
    assert db.get_app_by_id(400)["name"] == "Old 400"
    assert db.get_state("last_sync_success_at") is None
    assert "omitted" in (db.get_state("last_sync_error") or "")

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=lambda app_ids, client: _products(app_ids, label="Replayed"),
        retries=0,
    )
    assert result["status"] == "updated"
    assert db.get_state("change_number") == "101"
    assert db.get_app_by_id(400)["name"] == "Replayed 400"
    assert db.get_state("last_sync_error") == ""


def test_changelist_partial_product_response_retries_missing_ids_before_advancing(
    empty_catalog,
):
    db.upsert_apps(
        [
            (400, "Old 400", {"english": "Old 400"}),
            (620, "Old 620", {"english": "Old 620"}),
        ],
        change_number=100,
    )
    db.set_state("change_number", "100")
    calls: list[list[int]] = []

    def changes_loader(change_number, client):
        return {"apps": [400, 620], "current_change_number": 101}

    def partial_then_complete(app_ids, client):
        calls.append(list(app_ids))
        if len(calls) == 1:
            return {400: {"name": "Partial 400", "names": {"english": "Partial 400"}}}
        return _products(app_ids, label="Complete")

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=partial_then_complete,
        retries=1,
    )

    assert calls == [[400, 620], [620]]
    assert result["status"] == "updated"
    assert result["written"] == 2
    assert db.get_state("change_number") == "101"
    assert db.get_app_by_id(400)["name"] == "Partial 400"
    assert db.get_app_by_id(620)["name"] == "Complete 620"


def test_changelist_partial_product_still_missing_does_not_advance(empty_catalog):
    db.upsert_apps(
        [
            (400, "Old 400", {"english": "Old 400"}),
            (620, "Old 620", {"english": "Old 620"}),
        ],
        change_number=100,
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {"apps": [400, 620], "current_change_number": 101}

    def only_400(app_ids, client):
        return {400: {"name": "Partial 400", "names": {"english": "Partial 400"}}}

    with pytest.raises(scheduler.IncompleteProductResponse) as excinfo:
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=changes_loader,
            product_loader=only_400,
            retries=0,
        )

    assert excinfo.value.missing_ids == [620]
    assert db.get_state("change_number") == "100"
    # The successful subset is not committed from a failed chunk; replay is
    # safe and writes both apps once the missing ID is returned.
    assert db.get_app_by_id(400)["name"] == "Old 400"
    assert db.get_app_by_id(620)["name"] == "Old 620"
    assert db.get_state("last_sync_success_at") is None

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=lambda app_ids, client: _products(app_ids, label="Replayed"),
        retries=0,
    )
    assert result["status"] == "updated"
    assert db.get_state("change_number") == "101"
    assert db.get_app_by_id(400)["name"] == "Replayed 400"
    assert db.get_app_by_id(620)["name"] == "Replayed 620"


def test_changelist_explicitly_unavailable_apps_advance_with_trace(empty_catalog):
    db.upsert_apps(
        [
            (400, "Old 400", {"english": "Old 400"}),
            (620, "Old 620", {"english": "Old 620"}),
        ],
        change_number=100,
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {"apps": [400, 620], "current_change_number": 101}

    def unavailable_and_usable(app_ids, client):
        return {
            400: {"name": "", "names": {}, "unavailable": True},
            620: {"name": "New 620", "names": {"english": "New 620"}},
        }

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=unavailable_and_usable,
        retries=0,
    )

    assert result["status"] == "updated"
    assert result["advanced_to"] == 101
    assert result["written"] == 1
    assert result["unavailable"] == 1
    assert result["unavailable_ids"] == [400]
    assert db.get_state("change_number") == "101"
    assert db.get_state("last_sync_unavailable_ids") == "400"
    assert db.get_state("last_sync_error") == ""
    # Explicitly unavailable apps are accounted for, not deleted or overwritten
    # with an empty name.
    assert db.get_app_by_id(400)["name"] == "Old 400"
    assert db.get_app_by_id(620)["name"] == "New 620"


@pytest.mark.parametrize("flag", ["force_full_update", "force_full_app_update"])
def test_changelist_force_full_flags_refresh_catalog_before_advancing(
    empty_catalog, flag
):
    db.upsert_apps(
        [(400, "Old 400", {"english": "Old 400"})], change_number=100
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {"apps": [], "current_change_number": 101, flag: True}

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=lambda app_ids, client: _products(app_ids, label="Forced"),
        app_list_loader=lambda: [400, 620],
        retries=0,
    )

    assert result["status"] == "updated"
    assert result["full_refresh"] is True
    assert result[flag] is True
    assert result["full_refresh_result"]["init"]["status"] == "complete"
    assert result["full_refresh_result"]["reconcile"]["status"] == "complete"
    assert db.get_state("change_number") == "101"
    assert db.get_app_by_id(400)["name"] == "Forced 400"
    assert db.get_app_by_id(620)["name"] == "Forced 620"


def test_changelist_force_full_refresh_failure_does_not_advance(empty_catalog):
    db.upsert_apps(
        [(400, "Old 400", {"english": "Old 400"})], change_number=100
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {
            "apps": [],
            "current_change_number": 101,
            "force_full_update": True,
        }

    with pytest.raises(scheduler.IncompleteProductResponse):
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=changes_loader,
            product_loader=lambda app_ids, client: {},
            retries=0,
        )

    assert db.get_state("change_number") == "100"
    assert db.get_state("last_sync_success_at") is None
    assert "omitted" in (db.get_state("last_sync_error") or "")


def test_changelist_parks_persistent_missing_ids_and_retry_queue_drains_them(
    empty_catalog,
):
    empty_catalog.PENDING_PRODUCT_PARK_AFTER = 2
    # This test drains immediately; production uses the default 60s backoff.
    empty_catalog.PENDING_PRODUCT_RETRY_BASE_SECONDS = 0
    db.upsert_apps(
        [
            (400, "Old 400", {"english": "Old 400"}),
            (620, "Old 620", {"english": "Old 620"}),
        ],
        change_number=100,
    )
    db.set_state("change_number", "100")

    def changes_loader(change_number, client):
        return {"apps": [400, 620], "current_change_number": 101}

    def only_400(app_ids, client):
        return {400: {"name": "Partial 400", "names": {"english": "Partial 400"}}}

    # First unexplained omission: keep the old cursor, but persist the queue.
    with pytest.raises(scheduler.IncompleteProductResponse):
        scheduler.check_changelist(
            client=FakeClient(),
            changes_loader=changes_loader,
            product_loader=only_400,
            retries=0,
        )
    assert db.get_state("change_number") == "100"
    assert db.get_pending_product_ids() == [620]

    # The same omission again reaches the parking threshold: resolved work is
    # written, the missing ID stays durable, and the cursor may move.
    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=changes_loader,
        product_loader=only_400,
        retries=0,
    )
    assert result["status"] == "updated"
    assert result["parked_ids"] == [620]
    assert result["written"] == 1
    assert db.get_state("change_number") == "101"
    assert db.get_state("last_sync_parked_ids") == "620"
    assert db.get_app_by_id(400)["name"] == "Partial 400"
    assert db.get_app_by_id(620)["name"] == "Old 620"
    assert db.get_pending_product_ids() == [620]

    # Subsequent worker cycles drain the queue; once Steam returns the ID it is
    # written and removed from the durable queue.
    retry_result = scheduler.retry_pending_products(
        client=FakeClient(),
        product_loader=lambda app_ids, client: _products(app_ids, label="Recovered"),
        retries=0,
    )
    assert retry_result == {
        "status": "complete",
        "checked": 1,
        "written": 1,
        "remaining": 0,
        "still_missing": 0,
    }
    assert db.get_pending_product_ids() == []
    assert db.get_app_by_id(620)["name"] == "Recovered 620"


def test_successful_sync_clears_a_previous_pending_entry(empty_catalog):
    db.upsert_apps(
        [(400, "Old 400", {"english": "Old 400"})], change_number=100
    )
    db.set_state("change_number", "100")
    db.record_pending_products([400], change_number=99, error="earlier omission")

    result = scheduler.check_changelist(
        client=FakeClient(),
        changes_loader=lambda change_number, client: {
            "apps": [400],
            "current_change_number": 101,
        },
        product_loader=lambda app_ids, client: _products(app_ids, label="Fixed"),
        retries=0,
    )

    assert result["status"] == "updated"
    assert db.get_pending_product_ids() == []
    assert db.get_app_by_id(400)["name"] == "Fixed 400"
