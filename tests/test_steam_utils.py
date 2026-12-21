from __future__ import annotations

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
