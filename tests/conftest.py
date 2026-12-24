from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
DEPLOY = ROOT / "deploy"
if str(DEPLOY) not in sys.path:
    sys.path.insert(0, str(DEPLOY))

import app as app_module  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import matching  # noqa: E402

TEST_TOKEN = "test-internal-token-0123456789abcdefghijklmnopqrstuvwxyz"

SAMPLE_APPS = [
    (400, "Portal", {"english": "Portal", "schinese": "传送门"}),
    (620, "Portal 2", {"english": "Portal 2", "schinese": "传送门2"}),
    (
        1091500,
        "Cyberpunk 2077",
        {"english": "Cyberpunk 2077", "schinese": "赛博朋克 2077"},
    ),
    (
        730,
        "Counter-Strike 2",
        {"english": "Counter-Strike 2", "schinese": "反恐精英2"},
    ),
    (100, "The 100", {"english": "The 100"}),
    (1100, "Hades", {"english": "Hades", "schinese": "哈迪斯"}),
    (1101, "Hades", {"english": "Hades", "schinese": "哈迪斯"}),
    (200, "Half-Life", {"english": "Half-Life"}),
    (201, "Half-Life 2", {"english": "Half-Life 2"}),
    (300, "A Short Hike", {"english": "A Short Hike"}),
    (301, "AB", {"english": "AB"}),
    (9100, "Such A Game", {"english": "Such A Game"}),
    (500, "HELLDIVERS 2", {"english": "HELLDIVERS 2", "schinese": "绝地潜兵2"}),
]


@pytest.fixture
def test_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE", str(tmp_path / "steam_names.db"))
    monkeypatch.setattr(config, "INTERNAL_API_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(config, "MAX_BATCH_ITEMS", 100)
    monkeypatch.setattr(config, "MAX_QUERY_LENGTH", 200)
    monkeypatch.setattr(config, "MAX_CANDIDATES", 20)
    monkeypatch.setattr(config, "DEFAULT_CANDIDATE_LIMIT", 10)
    monkeypatch.setattr(config, "STEAM_RETRIES", 0)
    monkeypatch.setattr(config, "STEAM_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(config, "CATALOG_WRITE_BATCH_SIZE", 1000)
    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 50)
    monkeypatch.setattr(config, "PICS_DIAGNOSTICS", False)
    monkeypatch.setattr(config, "PICS_QUALITY_MIN_BATCH_SIZE", 50)
    return config


@pytest.fixture
def catalog(test_config):
    db.init_db()
    db.apply_catalog_entries([(app_id, name) for app_id, name, _ in SAMPLE_APPS])
    db.commit_pics_results(
        [
            {
                "app_id": app_id,
                "status": "complete",
                "pics_name": name,
                "names": localized,
            }
            for app_id, name, localized in SAMPLE_APPS
        ]
    )
    db.rebuild_fts()
    db.set_states(
        {
            "catalog_status": "ready",
            "catalog_total": str(len(SAMPLE_APPS)),
            "catalog_updated_at": "1",
            "service_ready": "1",
            "pics_status": "complete",
            "pics_total": str(len(SAMPLE_APPS)),
            "pics_guard_state": "NORMAL",
            "reconcile_completed_at": "1",
        }
    )
    return test_config


@pytest.fixture
def empty_catalog(test_config, monkeypatch):
    monkeypatch.setattr(test_config, "CATALOG_WRITE_BATCH_SIZE", 2)
    db.init_db()
    return test_config


@pytest.fixture
def client(catalog):
    flask_app = app_module.create_app()
    flask_app.config.update(TESTING=True)
    with flask_app.test_client() as flask_client:
        yield flask_client


@pytest.fixture
def auth_headers():
    return {"Authorization": f"Bearer {TEST_TOKEN}"}


@pytest.fixture
def search_game():
    return matching.search_game
