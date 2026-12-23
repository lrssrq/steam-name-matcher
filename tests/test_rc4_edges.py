"""RC.4 regression checks. Copy into tests/ and run with pytest."""
import inspect
from types import SimpleNamespace

import gevent
import pytest
import requests
import socks
from wsproto.connection import ConnectionState

import steam_client as sc


@pytest.mark.parametrize("scheme", ["socks5", "socks5h"])
def test_pysocks_real_signature(monkeypatch, scheme):
    signature = inspect.signature(socks.create_connection)
    sentinel = object()

    def checked(*args, **kwargs):
        signature.bind(*args, **kwargs)
        return sentinel

    monkeypatch.setattr(sc.config, "USE_PROXY", True)
    monkeypatch.setattr(sc.config, "HTTP_PROXY", scheme + "://127.0.0.1:1080")
    monkeypatch.setattr(socks, "create_connection", checked)
    assert sc._open_target_socket("localhost", 443, 1) is sentinel


def test_disabled_proxy_ignores_all_proxy(monkeypatch):
    monkeypatch.setattr(sc.config, "USE_PROXY", False)
    for key in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:3128")
    url = sc.CM_LIST_URL
    with requests.Session() as session:
        settings = session.merge_environment_settings(
            url, sc.requests_proxies(), None, None, None
        )
    assert requests.utils.select_proxy(url, settings["proxies"]) is None


@pytest.mark.parametrize("blocked", ["lock", "send"])
def test_disconnect_bounds_entire_close(blocked):
    c = sc.SteamWebSocketConnection(disconnect_timeout=0.05)
    c._closed = False
    c.ws = SimpleNamespace(state=ConnectionState.OPEN, send=lambda event: b"close")
    c.socket = SimpleNamespace(sendall=lambda data: gevent.sleep(5),
                               shutdown=lambda how: None, close=lambda: None)
    if blocked == "lock":
        c._send_lock.acquire()
    try:
        with gevent.Timeout(0.5, False):
            c.disconnect()
        assert c._closed and c.socket is None
    finally:
        c._force_close()

