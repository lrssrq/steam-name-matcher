from __future__ import annotations

import traceback
from types import SimpleNamespace

import pytest
import requests
from steam.client import SteamClient

import config
import steam_utils


class FakeSteamClient:
    connected = True

    def __init__(self):
        self.calls: list[tuple[list[int], float]] = []
        self.disconnected = False

    def get_product_info(self, apps, timeout):
        self.calls.append((list(apps), timeout))
        return {
            "apps": {
                str(app_id): {
                    "common": {
                        "name": f"Game {app_id}",
                        "name_localized": {"schinese": f"游戏 {app_id}"},
                    }
                }
                for app_id in apps
            }
        }

    def disconnect(self):
        self.disconnected = True


def test_product_info_splits_large_requests_into_bounded_pics_batches(monkeypatch):
    monkeypatch.setattr(config, "PRODUCT_INFO_BATCH_SIZE", 2)
    monkeypatch.setattr(config, "STEAM_TIMEOUT", 7.5)
    client = FakeSteamClient()

    result = steam_utils.get_product_info([1, 2, 3, 4, 5], client=client)

    assert [apps for apps, _timeout in client.calls] == [[1, 2], [3, 4], [5]]
    assert all(timeout == 7.5 for _apps, timeout in client.calls)
    assert list(result) == [1, 2, 3, 4, 5]
    assert result[5] == {
        "name": "Game 5",
        "names": {"schinese": "游戏 5"},
    }
    # An externally owned persistent client must not be disconnected here.
    assert client.disconnected is False


def test_product_info_empty_input_makes_no_request():
    class NeverCalledClient:
        def get_product_info(self, apps, timeout):
            raise AssertionError("empty product request must not hit Steam")

    assert steam_utils.get_product_info([], client=NeverCalledClient()) == {}


def test_product_info_distinguishes_explicitly_unavailable_from_omitted_ids():
    class PartialClient:
        def get_product_info(self, apps, timeout):
            # 400 is present but has no usable common block; 620 is omitted
            # entirely from the raw PICS response.
            return {"apps": {"400": {"common": {}}}}

    result = steam_utils.get_product_info([400, 620], client=PartialClient())

    assert 400 in result
    assert result[400]["unavailable"] is True
    assert result[400]["reason"] == "no_name"
    assert result[400]["name"] == ""
    assert result[400]["names"] == {}
    assert 620 not in result


class FakeListResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _app_page(page):
    return {"response": page}


def test_app_list_paginates_with_strict_forward_cursor(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}, {"appid": 20}],
                "have_more_results": True,
                "last_appid": 20,
            }
        ),
        _app_page({"apps": [{"appid": 30}], "have_more_results": False}),
    ]
    cursors = []

    def fake_get(url, *, params, timeout):
        cursors.append(params["last_appid"])
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    assert steam_utils.get_app_list() == [10, 20, 30]
    assert cursors == [0, 20]


def test_app_list_accepts_omitted_final_have_more_results(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}, {"appid": 20}],
                "have_more_results": True,
                "last_appid": 20,
            }
        ),
        _app_page({"apps": [{"appid": 30}]}),
    ]
    cursors = []

    def fake_get(url, *, params, timeout):
        cursors.append(params["last_appid"])
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    assert steam_utils.get_app_list() == [10, 20, 30]
    assert cursors == [0, 20]
    assert pages == []


def test_app_list_entries_preserve_names_from_getapplist(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [
                    {"appid": 10, "name": "  Game Ten  "},
                    {"appid": 20, "name": "Game Twenty"},
                ],
                "have_more_results": False,
            }
        )
    ]

    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(pages.pop(0)),
    )

    result = steam_utils.get_app_list()

    assert result == [10, 20]
    assert result.entries == [(10, "Game Ten"), (20, "Game Twenty")]


def test_app_list_rejects_non_string_name(monkeypatch):
    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(
            _app_page(
                {
                    "apps": [{"appid": 10, "name": 123}],
                    "have_more_results": False,
                }
            )
        ),
    )

    with pytest.raises(steam_utils.SteamRequestError, match="non-string name"):
        steam_utils.get_app_list()


def test_app_list_accepts_null_final_have_more_results(monkeypatch):
    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(
            _app_page({"apps": [{"appid": 30}], "have_more_results": None})
        ),
    )

    assert steam_utils.get_app_list() == [30]


def test_app_list_rejects_non_boolean_have_more_results(monkeypatch):
    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(
            _app_page({"apps": [{"appid": 30}], "have_more_results": "false"})
        ),
    )

    with pytest.raises(steam_utils.SteamRequestError, match="non-boolean"):
        steam_utils.get_app_list()


def test_app_list_continuation_empty_page_is_rejected(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}, {"appid": 20}],
                "have_more_results": True,
                "last_appid": 20,
            }
        ),
        _app_page({"apps": []}),
    ]
    calls = []

    def fake_get(url, *, params, timeout):
        calls.append(params["last_appid"])
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(
        steam_utils.SteamRequestError, match="continuation returned no apps"
    ):
        steam_utils.get_app_list()
    assert calls == [0, 20]


@pytest.mark.parametrize(
    "second_page",
    [
        [10, 15],
        [5, 12],
        [30, 25],
        [30, 30],
    ],
)
def test_app_list_rejects_non_advancing_appids(monkeypatch, second_page):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}, {"appid": 20}],
                "have_more_results": True,
                "last_appid": 20,
            }
        ),
        _app_page(
            {
                "apps": [{"appid": app_id} for app_id in second_page],
                "have_more_results": False,
            }
        ),
    ]

    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(pages.pop(0)),
    )

    with pytest.raises(
        steam_utils.SteamRequestError, match="AppIDs did not advance in order"
    ):
        steam_utils.get_app_list()


def test_app_list_http_error_hides_api_key_in_message_and_traceback(monkeypatch):
    secret = "fake-app-list-api-key-for-test"
    monkeypatch.setattr(config, "STEAM_API_KEY", secret)
    response = requests.Response()
    response.status_code = 403
    response.url = (
        "https://api.steampowered.com/IStoreService/GetAppList/v1/"
        f"?key={secret}&last_appid=0"
    )
    original = requests.HTTPError(
        f"403 Client Error: Forbidden for url: {response.url}",
        response=response,
    )

    def fake_get(url, *, params, timeout):
        raise original

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(steam_utils.SteamRequestError) as raised:
        steam_utils.get_app_list()

    error = raised.value
    assert str(error) == "Steam app-list request failed (HTTP 403)"
    assert error.__cause__ is None
    assert error.__suppress_context__ is True
    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    assert secret not in rendered
    assert "HTTP 403" in rendered


def test_app_list_network_error_hides_api_key_and_uses_exception_type(monkeypatch):
    secret = "fake-app-list-network-key-for-test"
    original = requests.ConnectionError(
        f"Max retries exceeded with url: /IStoreService/GetAppList/v1/?key={secret}"
    )

    def fake_get(url, *, params, timeout):
        raise original

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(steam_utils.SteamRequestError) as raised:
        steam_utils.get_app_list()

    error = raised.value
    assert str(error) == "Steam app-list request failed (ConnectionError)"
    assert error.__cause__ is None
    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    assert secret not in rendered


def test_app_list_rejects_non_advancing_or_repeated_cursor(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}],
                "have_more_results": True,
                "last_appid": 10,
            }
        ),
        _app_page(
            {
                "apps": [{"appid": 20}],
                "have_more_results": True,
                "last_appid": 10,
            }
        ),
    ]
    calls = {"count": 0}

    def fake_get(url, *, params, timeout):
        calls["count"] += 1
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(steam_utils.SteamRequestError, match="cursor did not advance"):
        steam_utils.get_app_list()
    assert calls["count"] == 2


def test_app_list_rejects_cursor_that_does_not_match_last_appid(monkeypatch):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}, {"appid": 20}],
                "have_more_results": True,
                "last_appid": 30,
            }
        ),
        _app_page({"apps": [{"appid": 40}], "have_more_results": False}),
    ]
    calls = {"count": 0}

    def fake_get(url, *, params, timeout):
        calls["count"] += 1
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(
        steam_utils.SteamRequestError,
        match="cursor does not match the last AppID: 30 != 20",
    ):
        steam_utils.get_app_list()
    assert calls["count"] == 1
    assert pages == [
        _app_page({"apps": [{"appid": 40}], "have_more_results": False})
    ]


def test_app_list_rejects_empty_response_page_instead_of_returning_partial_list(
    monkeypatch,
):
    pages = [
        _app_page(
            {
                "apps": [{"appid": 10}],
                "have_more_results": True,
                "last_appid": 10,
            }
        ),
        _app_page({}),
    ]

    monkeypatch.setattr(
        steam_utils,
        "http_get",
        lambda url, *, params, timeout: FakeListResponse(pages.pop(0)),
    )

    with pytest.raises(steam_utils.SteamRequestError, match="missing the apps list"):
        steam_utils.get_app_list()


def test_app_list_rejects_repeated_page_even_if_cursor_increases(monkeypatch):
    repeated_apps = [{"appid": 10}, {"appid": 20}]
    pages = [
        _app_page(
            {
                "apps": repeated_apps,
                "have_more_results": True,
                "last_appid": 20,
            }
        ),
        _app_page(
            {
                "apps": repeated_apps,
                "have_more_results": True,
                "last_appid": 30,
            }
        ),
    ]
    calls = {"count": 0}

    def fake_get(url, *, params, timeout):
        calls["count"] += 1
        return FakeListResponse(pages.pop(0))

    monkeypatch.setattr(steam_utils, "http_get", fake_get)

    with pytest.raises(steam_utils.SteamRequestError, match="repeated page"):
        steam_utils.get_app_list()
    assert calls["count"] == 2


def test_get_changes_since_preserves_force_full_update_flags(monkeypatch):
    body = SimpleNamespace(
        current_change_number=101,
        app_changes=[SimpleNamespace(appid=400)],
        package_changes=[],
        force_full_update=True,
        force_full_app_update=True,
    )
    monkeypatch.setattr(
        steam_utils, "_pics_get_changes_since", lambda *a, **k: body
    )

    result = steam_utils.get_changes_since(100, client=object())

    assert result["force_full_update"] is True
    assert result["force_full_app_update"] is True
    assert result["current_change_number"] == 101


def test_raw_pics_product_info_preserves_unknown_appids():
    class RawUnknownClient(SteamClient):
        def get_access_tokens(self, app_ids=[], package_ids=[]):
            return None

        def send_job(self, message):
            return 7

        def wait_event(self, job_id, timeout=None, raises=False):
            body = SimpleNamespace(
                apps=[
                    SimpleNamespace(
                        appid=400,
                        buffer=(
                            b'"appinfo"\n{\n\t"common"\n\t{\n'
                            b'\t\t"name"\t"Portal 2"\n\t}\n}\n\x00'
                        ),
                        missing_token=False,
                    )
                ],
                unknown_appids=[620],
                response_pending=False,
            )
            return [SimpleNamespace(body=body)]

    result = steam_utils.get_product_info([400, 620], client=RawUnknownClient())

    assert result[400]["name"] == "Portal 2"
    assert result[620]["unavailable"] is True
    assert result[620]["reason"] == "unknown_appid"


def test_high_level_unknown_appids_are_also_treated_as_explicitly_unavailable():
    class UnknownClient:
        def get_product_info(self, apps, timeout):
            return {"apps": {}, "unknown_appids": [620]}

    result = steam_utils.get_product_info([620], client=UnknownClient())

    assert result[620]["unavailable"] is True
    assert result[620]["reason"] == "unknown_appid"
