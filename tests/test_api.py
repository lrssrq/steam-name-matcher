from __future__ import annotations

import sqlite3

import pytest

import app as app_module
import config
import db
import matching


def test_health_is_liveness_and_ready_is_503_until_worker_finishes(client, auth_headers):
    db.set_state("service_ready", "0")

    health = client.get("/health")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}

    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.get_json()["error"]["code"] == "not_ready"
    assert ready.get_json()["error"]["reason"] == "initializing"

    blocked = client.get(
        "/search", query_string={"q": "Portal 2"}, headers=auth_headers
    )
    assert blocked.status_code == 503
    assert blocked.get_json()["error"]["code"] == "not_ready"

    db.set_state("service_ready", "1")
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.get_json()["status"] == "ready"


def test_ready_is_503_when_catalog_is_empty_even_if_the_flag_is_set(empty_catalog):
    db.set_state("service_ready", "1")
    flask_app = app_module.create_app()
    flask_app.config.update(TESTING=True)

    with flask_app.test_client() as empty_client:
        response = empty_client.get("/ready")

    assert response.status_code == 503
    body = response.get_json()
    assert body["error"]["code"] == "not_ready"
    assert body["error"]["reason"] == "catalog_empty"


def test_internal_token_is_required(client, auth_headers, monkeypatch):
    missing = client.get("/search", query_string={"q": "Portal 2"})
    assert missing.status_code == 401
    assert missing.get_json()["error"]["code"] == "unauthorized"
    assert missing.headers["WWW-Authenticate"] == "Bearer"

    wrong = client.get(
        "/search",
        query_string={"q": "Portal 2"},
        headers={"Authorization": "Bearer wrong"},
    )
    assert wrong.status_code == 401

    assert client.get("/app/620").status_code == 401
    assert client.post("/search/batch", json={"items": []}).status_code == 401

    monkeypatch.setattr(config, "INTERNAL_API_TOKEN", "")
    unconfigured = client.get(
        "/search", query_string={"q": "Portal 2"}, headers=auth_headers
    )
    assert unconfigured.status_code == 503
    assert unconfigured.get_json()["error"]["code"] == "not_configured"
    assert client.get("/health").status_code == 200


def test_single_search_preserves_legacy_aliases_and_adds_match_metadata(
    client, auth_headers
):
    response = client.get(
        "/search",
        query_string={"q": "Portal 2 15r", "strip_prices": "true", "limit": 3},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["count"] == 1
    assert body["results"] == body["candidates"]
    assert body["original_query"] == "Portal 2 15r"
    assert body["query_used"] == "Portal 2"
    assert body["price"] == "15r"
    assert body["match_type"] == "exact"
    assert body["match_basis"] == "exact_name"
    assert body["review_required"] is False
    assert body["results"][0]["app_id"] == 620
    assert body["results"][0]["localized"]["schinese"] == "传送门2"


def test_single_search_validation_errors(client, auth_headers):
    assert client.get(
        "/search", query_string={"q": "   "}, headers=auth_headers
    ).status_code == 400
    assert client.get(
        "/search",
        query_string={"q": "Portal", "strip_prices": "maybe"},
        headers=auth_headers,
    ).status_code == 400
    assert client.get(
        "/search",
        query_string={"q": "Portal", "limit": 999},
        headers=auth_headers,
    ).status_code == 400
    too_long = client.get(
        "/search",
        query_string={"q": "x" * (config.MAX_QUERY_LENGTH + 1)},
        headers=auth_headers,
    )
    assert too_long.status_code == 400
    assert too_long.get_json()["error"]["code"] == "invalid_request"


def test_database_error_is_503_and_never_reported_as_empty(
    client, auth_headers, monkeypatch
):
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(matching, "search_game", fail)

    single = client.get(
        "/search",
        query_string={"q": "Portal 2 15r", "strip_prices": "true"},
        headers=auth_headers,
    )
    assert single.status_code == 503
    assert single.get_json()["error"]["code"] == "database_error"
    assert single.get_json()["error"]["retryable"] is True

    batch = client.post(
        "/search/batch",
        json={"items": [{"id": "a", "query": "Portal 2 15r", "stripPrices": True}]},
        headers=auth_headers,
    )
    assert batch.status_code == 503
    assert batch.get_json()["error"]["code"] == "database_error"


def test_batch_deduplicates_identical_conditions_and_restores_every_id(
    client, auth_headers, monkeypatch
):
    calls = []
    real_search_game = matching.search_game

    def counting_search_game(*args, **kwargs):
        calls.append((args, kwargs))
        return real_search_game(*args, **kwargs)

    monkeypatch.setattr(matching, "search_game", counting_search_game)
    items = [
        {"id": "same-a", "query": "Portal 2 15r", "stripPrices": True},
        {"id": "same-b", "query": "  Portal   2 15r ", "stripPrices": True},
        {"id": "ambiguous", "query": "Hades", "stripPrices": True},
        {"id": "closed", "query": "Portal 2 15r", "stripPrices": False},
    ]

    response = client.post(
        "/search/batch", json={"items": items}, headers=auth_headers
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["unique_queries"] == 3
    assert len(calls) == 3
    assert [result["id"] for result in body["results"]] == [
        "same-a",
        "same-b",
        "ambiguous",
        "closed",
    ]
    by_id = {result["id"]: result for result in body["results"]}
    assert by_id["same-a"]["ok"] is True
    assert by_id["same-a"]["candidates"][0]["app_id"] == 620
    assert by_id["same-b"]["candidates"][0]["app_id"] == 620
    assert by_id["same-a"]["query_used"] == "Portal 2"
    assert by_id["ambiguous"]["match_type"] == "exact_ambiguous"
    assert by_id["closed"]["query_used"] == "Portal 2 15r"
    assert by_id["closed"]["price"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"items": []},
        {"items": "not-a-list"},
        {"items": [{"id": "a", "query": "Portal", "stripPrices": "yes"}]},
        {"items": [{"id": "a", "query": "   ", "stripPrices": True}]},
        {"items": [{"id": "", "query": "Portal", "stripPrices": True}]},
        {
            "items": [
                {"id": "a", "query": "Portal", "stripPrices": True},
                {"id": "a", "query": "Portal 2", "stripPrices": True},
            ]
        },
        {
            "items": [
                {"id": "a", "query": "x" * (config.MAX_QUERY_LENGTH + 1), "stripPrices": True}
            ]
        },
    ],
)
def test_batch_validation_rejects_bad_requests(client, auth_headers, payload):
    response = client.post("/search/batch", json=payload, headers=auth_headers)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_request"


def test_batch_item_count_is_limited(client, auth_headers, monkeypatch):
    monkeypatch.setattr(config, "MAX_BATCH_ITEMS", 2)
    payload = {
        "items": [
            {"id": str(index), "query": f"Game {index}", "stripPrices": False}
            for index in range(3)
        ]
    }
    response = client.post("/search/batch", json=payload, headers=auth_headers)
    assert response.status_code == 400


def test_app_detail_requires_internal_token_and_returns_localized_names(
    client, auth_headers
):
    ok = client.get("/app/620", headers=auth_headers)
    assert ok.status_code == 200
    assert ok.get_json()["name"] == "Portal 2"
    assert ok.get_json()["localized"]["schinese"] == "传送门2"

    missing = client.get("/app/999999", headers=auth_headers)
    assert missing.status_code == 404
    assert missing.get_json()["error"]["code"] == "not_found"
