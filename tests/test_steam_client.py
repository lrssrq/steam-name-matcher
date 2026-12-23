from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from steam.enums import EResult
from wsproto import events as wsevents
from wsproto.connection import ConnectionState

import config
import scheduler
import steam_client


class FakeWS:
    def __init__(self, events=None, state=ConnectionState.OPEN):
        self._events = list(events or [])
        self.state = state
        self.sent = []

    def events(self):
        return iter(self._events)

    def send(self, event):
        self.sent.append(event)
        return b"wire-frame"

    def receive_data(self, data):
        return None


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.shutdown_calls = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(data)

    def shutdown(self, how):
        self.shutdown_calls.append(how)

    def close(self):
        self.closed = True


def _connection(**kwargs):
    connection = steam_client.SteamWebSocketConnection(**kwargs)
    connection._closed = False
    connection.socket = FakeSocket()
    return connection


def test_fragmented_binary_frames_are_reassembled_before_delivery():
    connection = _connection()
    connection.ws = FakeWS(
        [
            wsevents.BytesMessage(data=b"first-", message_finished=False),
            wsevents.BytesMessage(data=b"second", message_finished=False),
            wsevents.BytesMessage(data=b"-last", message_finished=True),
            wsevents.BytesMessage(data=b"next", message_finished=True),
        ]
    )

    assert connection._handle_events() is True
    assert connection.recv_queue.get_nowait() == b"first-second-last"
    assert connection.recv_queue.get_nowait() == b"next"
    assert connection._fragment_buffer == bytearray()


def test_fragment_buffer_limit_ends_connection_and_clears_buffer():
    connection = _connection(max_message_bytes=5)
    connection.ws = FakeWS(
        [
            wsevents.BytesMessage(data=b"1234", message_finished=False),
            wsevents.BytesMessage(data=b"5", message_finished=False),
            wsevents.BytesMessage(data=b"6", message_finished=True),
        ]
    )

    assert connection._handle_events() is False
    assert connection._fragment_buffer == bytearray()
    assert connection.recv_queue.empty()


def test_ping_is_answered_with_pong_and_pong_updates_heartbeat_state():
    connection = _connection()
    connection.ws = FakeWS([wsevents.Ping(payload=b"probe")])

    assert connection._handle_events() is True
    assert isinstance(connection.ws.sent[0], wsevents.Pong)
    assert connection.ws.sent[0].payload == b"probe"
    assert connection.socket.sent == [b"wire-frame"]
    assert connection.last_pong_at is None

    connection.ws = FakeWS([wsevents.Pong(payload=b"probe")])
    assert connection._handle_events() is True
    assert connection.last_pong_at is not None


def test_disconnect_is_bounded_when_peer_does_not_answer_close():
    connection = _connection(disconnect_timeout=0.05)
    connection._fragment_buffer.extend(b"pending fragment")
    started = time.monotonic()

    connection.disconnect()

    assert time.monotonic() - started < 0.5
    assert connection._closed is True
    assert connection.socket is None
    assert connection._fragment_buffer == bytearray()
    assert connection.server_addr is None


def test_node_directory_prefers_low_load_and_cools_failed_nodes(monkeypatch):
    monkeypatch.setattr(config, "STEAM_MAX_CM_NODES_PER_ROUND", 2)
    monkeypatch.setattr(config, "STEAM_CM_CACHE_SECONDS", 1800)
    monkeypatch.setattr(config, "STEAM_CM_FAILURE_COOLDOWN_SECONDS", 600)
    now = [0.0]
    nodes = [
        steam_client.CMNode("high.example", 443, load=90, wtd_load=9.0),
        steam_client.CMNode("low.example", 443, load=50, wtd_load=1.0),
        steam_client.CMNode("mid.example", 443, load=80, wtd_load=5.0),
    ]
    fetches = {"count": 0}

    def fetcher():
        fetches["count"] += 1
        return list(reversed(nodes))

    directory = steam_client.CMNodeDirectory(fetcher=fetcher, clock=lambda: now[0])

    first = directory.candidates()
    assert [node.endpoint for node in first] == ["low.example:443", "mid.example:443"]
    directory.mark_failure(first[0])
    assert [node.endpoint for node in directory.candidates()] == [
        "mid.example:443",
        "high.example:443",
    ]
    directory.mark_success(first[1])

    now[0] = 599.0
    assert "low.example:443" not in [
        node.endpoint for node in directory.candidates()
    ]
    assert fetches["count"] == 1
    now[0] = 601.0
    directory.mark_success(first[0])
    assert "low.example:443" in [node.endpoint for node in directory.candidates()]
    assert fetches["count"] == 1


def test_node_directory_diversifies_hosts_and_includes_a_443_node(monkeypatch):
    monkeypatch.setattr(config, "STEAM_MAX_CM_NODES_PER_ROUND", 3)
    nodes = [
        steam_client.CMNode("a.example", 27020, load=1, wtd_load=1),
        steam_client.CMNode("a.example", 27019, load=2, wtd_load=2),
        steam_client.CMNode("b.example", 27020, load=3, wtd_load=3),
        steam_client.CMNode("d.example", 443, load=4, wtd_load=4),
        steam_client.CMNode("e.example", 443, load=5, wtd_load=5),
    ]
    directory = steam_client.CMNodeDirectory(
        fetcher=lambda: nodes, clock=time.monotonic
    )

    selected = directory.candidates()

    assert len(selected) == 3
    assert len({node.host for node in selected}) == 3
    assert {node.endpoint for node in selected} == {
        "a.example:27020",
        "b.example:27020",
        "d.example:443",
    }


def test_disabled_proxy_explicitly_overrides_ambient_environment(monkeypatch):
    monkeypatch.setattr(config, "USE_PROXY", False)
    monkeypatch.setattr(config, "HTTP_PROXY", "http://proxy.example:3128")

    assert steam_client.requests_proxies() == {
        "http": None,
        "https": None,
        "all": None,
    }


def test_fetch_cm_nodes_sorts_lowest_weighted_load_and_passes_proxy_settings(monkeypatch):
    calls = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "response": {
                    "success": True,
                    "serverlist": [
                        {"endpoint": "slow.example:443", "type": "websockets", "load": 80, "wtd_load": 8.0},
                        {"endpoint": "fast.example:443", "type": "websockets", "load": 50, "wtd_load": 0.5},
                    ],
                }
            }

    def fake_get(url, *, params, timeout):
        calls.update(url=url, params=params, timeout=timeout)
        return Response()

    monkeypatch.setattr(steam_client, "http_get", fake_get)
    monkeypatch.setattr(config, "USE_PROXY", True)
    monkeypatch.setattr(config, "HTTP_PROXY", "socks5h://proxy.example:1080")

    nodes = steam_client.fetch_cm_nodes(timeout=7)

    assert [node.endpoint for node in nodes] == [
        "fast.example:443",
        "slow.example:443",
    ]
    assert calls["params"]["cmtype"] == "websockets"
    assert calls["timeout"] == 7


def test_http_session_ignores_ambient_all_proxy(monkeypatch):
    monkeypatch.setattr(config, "USE_PROXY", False)
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:3128")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    session = steam_client.create_http_session()
    try:
        assert session.trust_env is False
        assert session.proxies == {}
    finally:
        session.close()


def test_http_session_uses_configured_proxy_and_preserves_custom_ca(monkeypatch):
    monkeypatch.setattr(config, "USE_PROXY", True)
    monkeypatch.setattr(config, "HTTP_PROXY", "socks5h://proxy.example:1080")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "C:/custom-ca/ca.pem")
    session = steam_client.create_http_session()
    try:
        assert session.trust_env is False
        assert session.proxies == {
            "http": "socks5h://proxy.example:1080",
            "https": "socks5h://proxy.example:1080",
        }
        assert session.verify == "C:/custom-ca/ca.pem"
    finally:
        session.close()


def test_https_proxy_url_is_explicitly_rejected(monkeypatch):
    monkeypatch.setattr(config, "USE_PROXY", True)
    monkeypatch.setattr(config, "HTTP_PROXY", "https://proxy.example:443")

    with pytest.raises(steam_client.SteamConnectionError, match="HTTPS proxy URLs"):
        steam_client._configured_proxy()
    with pytest.raises(steam_client.SteamConnectionError, match="HTTPS proxy URLs"):
        steam_client.create_http_session()


@pytest.mark.parametrize(
    ("scheme", "remote_dns"),
    [
        ("socks4", False),
        ("socks4a", True),
        ("socks5", False),
        ("socks5h", True),
    ],
)
def test_socks_proxy_rdns_policy_matches_scheme(monkeypatch, scheme, remote_dns):
    captured = {}
    sentinel = object()

    def fake_create_connection(*args, **kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(config, "USE_PROXY", True)
    monkeypatch.setattr(config, "HTTP_PROXY", f"{scheme}://127.0.0.1:1080")
    import socks

    monkeypatch.setattr(socks, "create_connection", fake_create_connection)

    assert steam_client._open_target_socket("localhost", 443, 1) is sentinel
    assert captured["proxy_rdns"] is remote_dns


def test_connect_round_switches_nodes_and_requires_logged_on(monkeypatch):
    monkeypatch.setattr(config, "STEAM_MAX_CM_NODES_PER_ROUND", 3)
    monkeypatch.setattr(config, "STEAM_CONNECT_ROUND_TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(config, "STEAM_NODE_CONNECT_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(config, "STEAM_LOGIN_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(config, "STEAM_CM_FAILURE_COOLDOWN_SECONDS", 600)
    nodes = [
        steam_client.CMNode("bad-login.example", 443),
        steam_client.CMNode("good.example", 443),
    ]
    directory = steam_client.CMNodeDirectory(fetcher=lambda: nodes, clock=time.monotonic)
    made = []

    class FakeClient:
        def __init__(self, *, connect_ok, login_result, logged_on):
            self.connect_ok = connect_ok
            self.login_result = login_result
            self.logged_on = logged_on
            self.connected = False
            self.disconnected = False
            made.append(self)

        def connect_node(self, node):
            self.connected = self.connect_ok
            return self.connect_ok

        def anonymous_login(self):
            return self.login_result

        def disconnect(self):
            self.disconnected = True
            self.connected = False
            self.logged_on = False

    results = iter(
        [
            lambda: FakeClient(connect_ok=True, login_result=EResult.OK, logged_on=False),
            lambda: FakeClient(connect_ok=True, login_result=EResult.OK, logged_on=True),
        ]
    )
    client = steam_client._connect_round(
        nodes, client_factory=lambda: next(results)(), directory=directory
    )

    assert len(made) == 2
    assert made[0].disconnected is True
    assert made[1].logged_on is True
    assert client is made[1]
    assert directory.candidates() == [nodes[1]]


def test_connect_round_attempts_no_more_than_configured_nodes(monkeypatch):
    monkeypatch.setattr(config, "STEAM_MAX_CM_NODES_PER_ROUND", 2)
    monkeypatch.setattr(config, "STEAM_CONNECT_ROUND_TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(config, "STEAM_NODE_CONNECT_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(config, "STEAM_LOGIN_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(config, "STEAM_CM_FAILURE_COOLDOWN_SECONDS", 600)
    nodes = [steam_client.CMNode(f"node{i}.example", 443) for i in range(4)]
    directory = steam_client.CMNodeDirectory(fetcher=lambda: nodes, clock=time.monotonic)
    attempts = []

    class FailedClient:
        connected = False
        logged_on = False

        def connect_node(self, node):
            attempts.append(node.endpoint)
            return False

        def anonymous_login(self):
            return EResult.Fail

        def disconnect(self):
            return None

    with pytest.raises(steam_client.SteamConnectionError):
        steam_client._connect_round(
            nodes, client_factory=FailedClient, directory=directory
        )
    assert attempts == ["node0.example:443", "node1.example:443"]


def test_scheduler_recreates_connected_but_logged_off_client(monkeypatch):
    old = SimpleNamespace(
        connected=True,
        logged_on=False,
        disconnect=lambda: None,
    )
    fresh = SimpleNamespace(connected=True, logged_on=True)
    monkeypatch.setattr(scheduler, "_client", old)
    monkeypatch.setattr(scheduler, "_create_client", lambda: fresh)

    assert scheduler._get_persistent_client() is fresh
    assert scheduler._client is fresh
