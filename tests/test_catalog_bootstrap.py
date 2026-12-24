from __future__ import annotations

import pytest

import catalog
import db
from steam_api import AppList
from steam_pics import SteamRequestError


def test_bootstrap_publishes_complete_named_base_catalog_without_pics(empty_catalog):
    entries = AppList(
        [
            (10, "Counter-Strike"),
            (20, "Team Fortress Classic"),
            (30, ""),
            (40, "Portal 2"),
        ]
    )
    result = catalog.bootstrap_base_catalog(lambda: entries)

    assert result["status"] == "ready"
    assert result["total"] == 4
    assert db.count_apps() == 4
    assert db.get_pics_counts() == {
        "pending": 4,
        "complete": 0,
        "unavailable": 0,
        "retry": 0,
    }
    assert db.get_app_by_id(10)["name"] == "Counter-Strike"
    assert db.get_app_by_id(30)["name"] == ""
    assert db.get_app_by_id(40)["name"] == "Portal 2"
    assert db.find_exact_matches("Portal 2")[0]["app_id"] == 40
    assert db.readiness() == (True, "ready")


def test_bootstrap_does_not_mark_partial_catalog_ready_when_list_fails(empty_catalog):
    calls = {"count": 0}

    def flaky_loader():
        calls["count"] += 1
        if calls["count"] == 1:
            raise SteamRequestError("pagination failed")
        return AppList([(620, "Portal 2")])

    # config.STEAM_RETRIES is 0 in tests: no partial catalog becomes ready.
    with pytest.raises(SteamRequestError):
        catalog.bootstrap_base_catalog(flaky_loader)
    assert db.readiness()[0] is False
    assert db.count_apps() == 0
    assert db.get_state("catalog_status") != "ready"

    result = catalog.bootstrap_base_catalog(flaky_loader)
    assert result["status"] == "ready"
    assert db.count_apps() == 1
    assert db.readiness() == (True, "ready")


def test_app_list_names_and_empty_names_are_preserved(empty_catalog):
    entries = AppList([(1, "  Trimmed Name "), (2, "")])
    assert catalog._normalize_app_list(entries) == [(1, "Trimmed Name"), (2, "")]
