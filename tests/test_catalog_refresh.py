from __future__ import annotations

import pytest

import catalog
import db
from steam_api import AppList


def _ready(empty_catalog):
    catalog.bootstrap_base_catalog(
        lambda: AppList([(10, "Store Ten"), (20, "Store Twenty")])
    )
    db.commit_pics_results(
        [
            {
                "app_id": 10,
                "status": "complete",
                "pics_name": "PICS Ten",
                "names": {"schinese": "中文十"},
            }
        ]
    )


def test_refresh_adds_new_pending_apps_and_preserves_pics_names(empty_catalog):
    _ready(empty_catalog)
    result = catalog.refresh_base_catalog(
        lambda: AppList(
            [
                (10, "Store Ten Updated"),
                (20, "Store Twenty Updated"),
                (30, "New Thirty"),
            ]
        )
    )
    assert result["added"] == 1
    ten = db.get_app_by_id(10)
    assert ten["store_name"] == "Store Ten Updated"
    assert ten["name"] == "PICS Ten"
    assert ten["localized"] == {"schinese": "中文十"}
    twenty = db.get_app_by_id(20)
    assert twenty["name"] == "Store Twenty Updated"
    assert twenty["pics_status"] == "pending"
    assert db.get_app_by_id(30)["pics_status"] == "pending"
    assert db.find_exact_matches("New Thirty")[0]["app_id"] == 30


def test_refresh_never_deletes_existing_apps_or_regresses_on_failure(empty_catalog):
    _ready(empty_catalog)
    result = catalog.refresh_base_catalog(
        lambda: AppList([(10, "Store Ten Updated"), (40, "Forty")])
    )
    assert result["added"] == 1
    assert db.get_app_by_id(20)["name"] == "Store Twenty"
    assert db.count_apps() == 3

    with pytest.raises(Exception):
        catalog.refresh_base_catalog(
            lambda: (_ for _ in ()).throw(RuntimeError("GetAppList failed"))
        )
    assert db.count_apps() == 3
    assert db.get_app_by_id(20)["name"] == "Store Twenty"
    assert db.readiness() == (True, "ready")
