"""WebSocket-only Steam Connection Manager transport.

steam-rv 1.5.3 provides the Steam protocol and protobuf definitions, but its
WebSocket connection class has several reliability gaps: it treats a timed-out
handshake as connected, delivers WebSocket fragments separately to the protocol
parser, does not answer Ping frames, and can wait forever for a closing
handshake.  This module supplies a project-owned connection subclass and a
small node directory/session factory around the pinned upstream client.

Only WebSocket CM transport is used.  API-key REST calls and the CM list request
go through the same configured proxy as the WebSocket transport.
"""
from __future__ import annotations

import base64
import logging
import math
import os
import ssl
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import unquote, urlparse

import gevent
import requests
from gevent import event, socket as gsocket
from gevent.lock import Semaphore
from gevent.select import select as gselect
from greenlet import GreenletExit
from steam.client import SteamClient
from steam.core.connection import WebSocketConnection
from steam.enums import EResult
from wsproto import WSConnection, events as wsevents
from wsproto.connection import ConnectionState, ConnectionType

import config

logger = logging.getLogger(__name__)

CM_LIST_URL = "https://api.steampowered.com/ISteamDirectory/GetCMListForConnect/v1/"


class SteamConnectionError(RuntimeError):
    """A Steam CM WebSocket connection or anonymous login did not succeed."""


class CMNode:
    """One WebSocket-capable Steam Connection Manager endpoint."""

    __slots__ = ("host", "port", "load", "wtd_load")

    def __init__(
        self, host: str, port: int, load: float = math.inf, wtd_load: float = math.inf
    ):
        self.host = host
        self.port = int(port)
        self.load = float(load)
        self.wtd_load = float(wtd_load)

    @property
    def endpoint(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def address(self) -> tuple[str, int]:
        return self.host, self.port

    def sort_key(self) -> tuple[float, float, str, int]:
        return (self.wtd_load, self.load, self.host, self.port)

    def __repr__(self) -> str:
        return (
            f"CMNode(host={self.host!r}, port={self.port}, "
            f"load={self.load}, wtd_load={self.wtd_load})"
        )


@dataclass(frozen=True)
class _Proxy:
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None


SUPPORTED_PROXY_SCHEMES = {"http", "socks5", "socks5h", "socks4", "socks4a"}


def _proxy_url() -> str | None:
    if not (config.USE_PROXY and config.HTTP_PROXY):
        return None
    raw = config.HTTP_PROXY.strip()
    if "://" not in raw:
        raw = "http://" + raw
    scheme = raw.split("://", 1)[0].lower()
    if scheme == "https":
        raise SteamConnectionError(
            "HTTPS proxy URLs are not supported for Steam transport; "
            "use an http:// CONNECT proxy or socks5(h)://"
        )
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise SteamConnectionError(f"Unsupported Steam proxy scheme: {scheme!r}")
    return raw


def _configured_proxy() -> _Proxy | None:
    raw = _proxy_url()
    if raw is None:
        return None
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if not parsed.hostname:
        raise SteamConnectionError("Steam proxy URL has no hostname")
    return _Proxy(
        scheme=scheme,
        host=parsed.hostname,
        port=parsed.port or (1080 if scheme.startswith("socks") else 80),
        username=unquote(parsed.username) if parsed.username is not None else None,
        password=unquote(parsed.password) if parsed.password is not None else None,
    )


def requests_proxies() -> dict[str, str | None]:
    """Proxy mapping suitable for merging into a requests.Session.

    The explicit ``all`` key blocks ambient ALL_PROXY inheritance for callers
    that still merge environment settings; production requests use
    ``create_http_session()`` with ``trust_env = False``.
    """
    proxy = _proxy_url()
    return {"http": proxy, "https": proxy, "all": proxy}


def create_http_session() -> requests.Session:
    """Create a requests session that ignores all ambient proxy variables."""
    proxy = _proxy_url()
    session = requests.Session()
    session.trust_env = False
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get(
        "CURL_CA_BUNDLE"
    )
    if ca_bundle:
        session.verify = ca_bundle
    return session


def http_get(url: str, *, params=None, timeout=None):
    """GET through a fresh trust_env=False session and close it afterwards."""
    with create_http_session() as session:
        return session.get(url, params=params, timeout=timeout)


def _number(value: object) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return math.inf
    if not math.isfinite(parsed) or parsed < 0:
        return math.inf
    return parsed


def fetch_cm_nodes(timeout: float | None = None) -> list[CMNode]:
    """Fetch WebSocket CM endpoints via ``GetCMListForConnect``."""
    timeout = config.STEAM_NODE_CONNECT_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        response = http_get(
            CM_LIST_URL,
            params={"cmtype": "websockets", "cellid": 0, "format": "json"},
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise SteamConnectionError(f"GetCMListForConnect failed: {exc}") from exc
    data = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not data.get("success"):
        raise SteamConnectionError("GetCMListForConnect returned an unsuccessful response")
    serverlist = data.get("serverlist")
    if not isinstance(serverlist, list) or not serverlist:
        raise SteamConnectionError("GetCMListForConnect returned no WebSocket nodes")

    nodes: dict[tuple[str, int], CMNode] = {}
    for item in serverlist:
        if not isinstance(item, dict):
            continue
        endpoint = str(item.get("endpoint") or "").strip()
        if ":" not in endpoint:
            continue
        host, port_text = endpoint.rsplit(":", 1)
        if not host:
            continue
        try:
            port = int(port_text)
        except ValueError:
            continue
        if not 0 < port < 65536:
            continue
        node_type = str(item.get("type") or "websockets").lower()
        if node_type != "websockets":
            continue
        nodes[(host, port)] = CMNode(
            host,
            port,
            load=_number(item.get("load")),
            wtd_load=_number(item.get("wtd_load")),
        )
    if not nodes:
        raise SteamConnectionError("GetCMListForConnect returned no usable WebSocket nodes")
    return sorted(nodes.values(), key=CMNode.sort_key)


class CMNodeDirectory:
    """Lowest-load-first node cache with failed-node cooldown."""

    def __init__(
        self,
        fetcher: Callable[[], list[CMNode]] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self._fetcher = fetcher or fetch_cm_nodes
        self._clock = clock or time.monotonic
        self._nodes: list[CMNode] = []
        self._fetched_at: float | None = None
        self._failures: dict[str, float] = {}

    def reset(self) -> None:
        self._nodes = []
        self._fetched_at = None
        self._failures.clear()

    def _refresh(self, now: float) -> list[CMNode]:
        fresh = list(self._fetcher())
        if not fresh:
            raise SteamConnectionError("CM node discovery returned no nodes")
        self._nodes = sorted(fresh, key=CMNode.sort_key)
        self._fetched_at = now
        return self._nodes

    @staticmethod
    def _diversify(eligible: list[CMNode], max_nodes: int) -> list[CMNode]:
        selected = list(eligible[:max_nodes])
        if not selected:
            return selected
        selected_endpoints = {node.endpoint for node in selected}
        used_hosts = {selected[0].host}
        # Replace same-host duplicates when another unused host is available.
        for index in range(1, len(selected)):
            node = selected[index]
            if node.host in used_hosts:
                replacement = next(
                    (
                        candidate
                        for candidate in eligible
                        if candidate.endpoint not in selected_endpoints
                        and candidate.host not in used_hosts
                    ),
                    None,
                )
                if replacement is not None:
                    selected_endpoints.remove(node.endpoint)
                    selected[index] = replacement
                    selected_endpoints.add(replacement.endpoint)
                    used_hosts.add(replacement.host)
                    continue
            used_hosts.add(node.host)
        # A working 443 endpoint is often reachable when alternate CM ports
        # are filtered.  Keep load ordering, but make room for one when present.
        if max_nodes >= 3 and not any(node.port == 443 for node in selected):
            alternatives = [
                candidate
                for candidate in eligible
                if candidate.endpoint not in selected_endpoints
                and candidate.port == 443
            ]
            if alternatives:
                reserved_hosts = {node.host for node in selected[:-1]}
                replacement = next(
                    (
                        candidate
                        for candidate in alternatives
                        if candidate.host not in reserved_hosts
                    ),
                    alternatives[0],
                )
                selected[-1] = replacement
        return sorted(selected, key=CMNode.sort_key)

    def candidates(
        self, limit: int | None = None, *, force_refresh: bool = False
    ) -> list[CMNode]:
        now = self._clock()
        stale = (
            force_refresh
            or self._fetched_at is None
            or not self._nodes
            or now - self._fetched_at >= config.STEAM_CM_CACHE_SECONDS
        )
        if stale:
            try:
                self._refresh(now)
            except Exception as exc:
                if not self._nodes:
                    if isinstance(exc, SteamConnectionError):
                        raise
                    raise SteamConnectionError(f"CM node discovery failed: {exc}") from exc
                logger.warning(
                    "CM node refresh failed; using cached nodes: %s", exc
                )
        self._failures = {
            endpoint: until
            for endpoint, until in self._failures.items()
            if until > now
        }
        eligible = [node for node in self._nodes if node.endpoint not in self._failures]
        max_nodes = (
            config.STEAM_MAX_CM_NODES_PER_ROUND if limit is None else int(limit)
        )
        return self._diversify(eligible, max(0, max_nodes))

    def mark_failure(self, node: CMNode) -> None:
        self._failures[node.endpoint] = (
            self._clock() + config.STEAM_CM_FAILURE_COOLDOWN_SECONDS
        )

    def mark_success(self, node: CMNode) -> None:
        self._failures.pop(node.endpoint, None)


node_directory = CMNodeDirectory()


def _read_connect_response(sock) -> None:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("HTTP proxy closed the connection during CONNECT")
        data += chunk
        if len(data) > 65536:
            raise OSError("HTTP proxy CONNECT response was too large")
    header, _, extra = data.partition(b"\r\n\r\n")
    if extra:
        raise OSError("HTTP proxy sent unexpected data after CONNECT response")
    status = header.split(b"\r\n", 1)[0].split()
    if len(status) < 2 or not status[1].startswith(b"2"):
        raise OSError(
            "HTTP proxy CONNECT failed: "
            + header.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        )


def _open_proxy_socket(proxy: _Proxy, host: str, port: int, timeout: float):
    if proxy.scheme.startswith("socks"):
        import socks  # PySocks

        proxy_type = (
            socks.SOCKS5 if proxy.scheme in {"socks5", "socks5h"} else socks.SOCKS4
        )
        remote_dns = proxy.scheme in {"socks5h", "socks4a"}
        return socks.create_connection(
            (host, port),
            timeout=timeout,
            proxy_type=proxy_type,
            proxy_addr=proxy.host,
            proxy_port=proxy.port,
            proxy_username=proxy.username,
            proxy_password=proxy.password,
            proxy_rdns=remote_dns,
        )

    raw = gsocket.create_connection((proxy.host, proxy.port), timeout=timeout)
    try:
        authority = f"{host}:{port}"
        lines = [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}"]
        if proxy.username is not None:
            token = base64.b64encode(
                f"{proxy.username}:{proxy.password or ''}".encode("utf-8")
            ).decode("ascii")
            lines.append(f"Proxy-Authorization: Basic {token}")
        raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        _read_connect_response(raw)
        return raw
    except BaseException:
        try:
            raw.close()
        except OSError:
            pass
        raise


def _open_target_socket(host: str, port: int, timeout: float):
    proxy = _configured_proxy()
    if proxy is None:
        return gsocket.create_connection((host, port), timeout=timeout)
    return _open_proxy_socket(proxy, host, port, timeout)


class SteamWebSocketConnection(WebSocketConnection):
    """steam-rv WebSocket connection with bounded, protocol-correct handling."""

    def __init__(
        self,
        *,
        connect_timeout: float | None = None,
        disconnect_timeout: float | None = None,
        max_message_bytes: int | None = None,
    ):
        super().__init__()
        ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get(
            "CURL_CA_BUNDLE"
        )
        if ca_bundle:
            self.ssl_ctx = ssl.create_default_context(cafile=ca_bundle)
        self.connect_timeout = (
            config.STEAM_NODE_CONNECT_TIMEOUT_SECONDS
            if connect_timeout is None
            else float(connect_timeout)
        )
        self.disconnect_timeout = (
            config.STEAM_DISCONNECT_TIMEOUT_SECONDS
            if disconnect_timeout is None
            else float(disconnect_timeout)
        )
        self.max_message_bytes = (
            config.STEAM_MAX_WS_MESSAGE_BYTES
            if max_message_bytes is None
            else int(max_message_bytes)
        )
        self._send_lock = Semaphore(1)
        self._fragment_buffer = bytearray()
        self._connect_event = event.Event()
        self._handshake_ok = False
        self._closed = True
        self._closing = False
        self.last_pong_at: float | None = None
        self.last_ping_at: float | None = None

    def connect(self, server_addr) -> bool:
        host, port = server_addr
        self._force_close()
        self._closed = False
        self._closing = False
        self.ws = WSConnection(ConnectionType.CLIENT)
        self._connect_event = event.Event()
        self._handshake_ok = False
        self._fragment_buffer.clear()
        self._readbuf = b""
        self.recv_queue.queue.clear()
        self.send_queue.queue.clear()
        self.event_connected.clear()
        self.event_wsdisconnected.clear()
        self.server_addr = (host, int(port))
        try:
            self._open_transport(host, int(port))
        except BaseException as exc:
            if isinstance(
                exc, (KeyboardInterrupt, SystemExit, GreenletExit, gevent.Timeout)
            ):
                self._force_close()
                raise
            logger.warning(
                "Steam WebSocket connection to %s:%s failed before handshake: %s",
                host,
                port,
                exc,
            )
            self._force_close()
            return False

        self._reader = gevent.spawn(self._reader_loop)
        self._writer = gevent.spawn(self._writer_loop)
        try:
            self._connect_event.wait(timeout=self.connect_timeout)
            if not self._handshake_ok:
                logger.warning(
                    "Steam WebSocket handshake with %s:%s failed or timed out",
                    host,
                    port,
                )
                self._force_close()
                return False
        except BaseException:
            self._force_close()
            raise
        return True

    def _open_transport(self, host: str, port: int) -> None:
        raw = _open_target_socket(host, port, self.connect_timeout)
        raw.settimeout(self.connect_timeout)
        try:
            tls = self.ssl_ctx.wrap_socket(raw, server_hostname=host)
        except BaseException:
            try:
                raw.close()
            except OSError:
                pass
            raise
        self.raw_socket = raw
        self.socket = tls
        request = self.ws.send(
            wsevents.Request(host=f"{host}:{port}", target="/cmsocket/")
        )
        tls.sendall(request)
        tls.settimeout(None)

    def _force_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._handshake_ok = False
        self.event_connected.clear()
        self.event_wsdisconnected.set()
        self._connect_event.set()
        current = gevent.getcurrent()
        for greenlet in (self._reader, self._writer):
            if greenlet is not None and greenlet is not current:
                greenlet.kill(block=False)
        self._reader = None
        self._writer = None
        for name in ("socket", "raw_socket"):
            sock = getattr(self, name, None)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            setattr(self, name, None)
        self.server_addr = None
        self._fragment_buffer.clear()
        self._readbuf = b""
        self.send_queue.queue.clear()
        self.recv_queue.queue.clear()
        self.recv_queue.put(StopIteration)

    def disconnect(self) -> None:
        if self._closed:
            return
        self._closing = True
        self._handshake_ok = False
        timer = gevent.Timeout(self.disconnect_timeout)
        try:
            # One deadline covers lock acquisition, sending the close frame,
            # shutdown, and waiting for the peer's close response.
            with timer:
                if self.ws.state == ConnectionState.OPEN and self.socket is not None:
                    self.event_wsdisconnected.clear()
                    try:
                        with self._send_lock:
                            sock = self.socket
                            if sock is None:
                                raise OSError("Steam WebSocket socket is closed")
                            sock.sendall(
                                self.ws.send(
                                    wsevents.CloseConnection(code=1000, reason="")
                                )
                            )
                        try:
                            self.socket.shutdown(gsocket.SHUT_WR)
                        except OSError:
                            pass
                    except Exception:
                        logger.debug(
                            "Steam WebSocket close frame failed", exc_info=True
                        )
                    self.event_wsdisconnected.wait()
        except gevent.Timeout as exc:
            if exc is not timer:
                raise
            logger.debug(
                "Steam WebSocket close exceeded %.3fs",
                self.disconnect_timeout,
            )
        except Exception:
            logger.debug("Steam WebSocket close failed", exc_info=True)
        finally:
            self._force_close()

    def _send_ws_event(self, event_obj) -> None:
        with self._send_lock:
            if self.socket is None:
                raise OSError("Steam WebSocket socket is closed")
            payload = self.ws.send(event_obj)
            if payload:
                self.socket.sendall(payload)

    def send_ping(self, payload: bytes = b"") -> bool:
        if self._closed or self.socket is None:
            return False
        try:
            self._send_ws_event(wsevents.Ping(payload=payload))
            self.last_ping_at = time.monotonic()
            return True
        except Exception:
            logger.debug("Steam WebSocket ping failed", exc_info=True)
            return False

    def _writer_loop(self) -> None:
        try:
            while not self._closed:
                message = self.send_queue.get()
                try:
                    self._send_ws_event(wsevents.Message(data=message))
                except Exception:
                    logger.debug("Steam WebSocket write failed", exc_info=True)
                    break
        finally:
            if not self._closed:
                self._force_close()

    def _reader_loop(self) -> None:
        try:
            while not self._closed:
                rlist, _, _ = gselect([self.socket], [], [])
                if not rlist:
                    continue
                try:
                    data = self.socket.recv(16384)
                except (OSError, ssl.SSLError):
                    data = b""
                if not data:
                    logger.debug("Steam WebSocket connection closed by peer")
                    break
                logger.debug("Received %d WebSocket bytes", len(data))
                self.ws.receive_data(data)
                if not self._handle_events():
                    break
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit, GreenletExit)):
                raise
            if self._closed or self._closing:
                return
            logger.warning("Steam WebSocket reader failed: %s", exc)
        finally:
            if not self._closed:
                self._handshake_ok = False
                self._connect_event.set()
                self._force_close()

    def _handle_events(self) -> bool:
        """Consume wsproto events; return False when the transport ended."""
        for ws_event in self.ws.events():
            if isinstance(ws_event, wsevents.AcceptConnection):
                logger.debug("Steam WebSocket negotiation complete")
                self._handshake_ok = True
                self.event_connected.set()
                self._connect_event.set()
            elif isinstance(ws_event, wsevents.RejectConnection):
                logger.warning(
                    "Steam WebSocket handshake rejected with HTTP %s",
                    getattr(ws_event, "status_code", "unknown"),
                )
                self._handshake_ok = False
                self._connect_event.set()
                return False
            elif isinstance(ws_event, wsevents.BytesMessage):
                chunk = bytes(ws_event.data)
                if len(self._fragment_buffer) + len(chunk) > self.max_message_bytes:
                    logger.error(
                        "Steam WebSocket message exceeded %d bytes; closing connection",
                        self.max_message_bytes,
                    )
                    self._fragment_buffer.clear()
                    return False
                self._fragment_buffer.extend(chunk)
                if getattr(ws_event, "message_finished", True):
                    message = bytes(self._fragment_buffer)
                    self._fragment_buffer.clear()
                    if message:
                        self.recv_queue.put(message)
            elif isinstance(ws_event, wsevents.Ping):
                logger.debug("Received Steam WebSocket ping (%d bytes)", len(ws_event.payload))
                self._send_ws_event(wsevents.Pong(payload=ws_event.payload))
            elif isinstance(ws_event, wsevents.Pong):
                self.last_pong_at = time.monotonic()
                logger.debug("Received Steam WebSocket pong")
            elif isinstance(ws_event, wsevents.CloseConnection):
                try:
                    if self.ws.state == ConnectionState.REMOTE_CLOSING and self.socket:
                        self._send_ws_event(
                            wsevents.CloseConnection(code=ws_event.code)
                        )
                except Exception:
                    logger.debug("Steam WebSocket close reply failed", exc_info=True)
                self.event_wsdisconnected.set()
                return False
            elif isinstance(ws_event, wsevents.TextMessage):
                logger.warning("Ignoring unexpected Steam WebSocket text message")
            else:
                logger.debug("Ignoring WebSocket event %s", type(ws_event).__name__)
        return True


def client_is_ready(client) -> bool:
    return bool(
        client is not None
        and getattr(client, "connected", False)
        and getattr(client, "logged_on", False)
    )


class SteamWebSocketClient(SteamClient):
    """SteamClient pinned to the project-owned WebSocket connection."""

    def __init__(self, *, connect_timeout: float | None = None, disconnect_timeout: float | None = None):
        super().__init__(protocol=SteamClient.PROTOCOL_WEBSOCKET)
        self.auto_discovery = False
        self.connection = SteamWebSocketConnection(
            connect_timeout=connect_timeout,
            disconnect_timeout=disconnect_timeout,
        )

    def connect_node(self, node: CMNode) -> bool:
        if not self.connection.connect(node.address):
            return False
        self.current_server_addr = node.address
        self.connected = True
        self.emit(self.EVENT_CONNECTED)
        self.channel_secured = True
        self.emit(self.EVENT_CHANNEL_SECURED)
        self._recv_loop = gevent.spawn(self._recv_messages)
        self._connecting = False
        return True

    def disconnect(self, *args, **kwargs) -> None:
        """Force-close even when connect_node failed before ``connected`` was set."""
        self.logged_on = False
        current = gevent.getcurrent()
        for name in ("_recv_loop", "_heartbeat_loop"):
            greenlet = getattr(self, name, None)
            if greenlet is not None and greenlet is not current:
                try:
                    greenlet.kill(block=False)
                except BaseException as exc:
                    if isinstance(
                        exc,
                        (KeyboardInterrupt, SystemExit, GreenletExit, gevent.Timeout),
                    ):
                        raise
        try:
            self.connection.disconnect()
        finally:
            self.connected = False
            self._reset_attributes()
            self.emit(self.EVENT_DISCONNECTED)


def _close_client_with_budget(client, deadline: float) -> None:
    if client is None:
        return
    remaining = min(
        config.STEAM_DISCONNECT_TIMEOUT_SECONDS,
        max(0.05, deadline - time.monotonic()),
    )
    connection = getattr(client, "connection", None)
    if connection is not None and hasattr(connection, "disconnect_timeout"):
        try:
            connection.disconnect_timeout = min(
                float(connection.disconnect_timeout), remaining
            )
        except (TypeError, ValueError):
            pass
    timer = gevent.Timeout(remaining)
    try:
        with timer:
            client.disconnect()
    except gevent.Timeout as exc:
        if exc is not timer:
            raise
        logger.debug("Timed out closing rejected Steam CM client")
    except BaseException as exc:
        if isinstance(
            exc, (KeyboardInterrupt, SystemExit, GreenletExit)
        ):
            raise
        logger.debug("Failed to close rejected Steam CM client", exc_info=True)


def _connect_round(
    candidates: list[CMNode],
    *,
    deadline: float | None = None,
    client_factory: Callable[[], SteamClient] | None = None,
    directory: CMNodeDirectory | None = None,
) -> SteamClient:
    directory = directory or node_directory
    factory = client_factory or SteamWebSocketClient
    if deadline is None:
        deadline = time.monotonic() + config.STEAM_CONNECT_ROUND_TIMEOUT_SECONDS
    tried = 0
    for node in candidates[: config.STEAM_MAX_CM_NODES_PER_ROUND]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        tried += 1
        client = None
        try:
            client = factory()
            connect_timer = gevent.Timeout(
                min(config.STEAM_NODE_CONNECT_TIMEOUT_SECONDS, remaining)
            )
            try:
                with connect_timer:
                    connected = client.connect_node(node)
            except gevent.Timeout as exc:
                if exc is not connect_timer:
                    raise
                raise SteamConnectionError("WebSocket handshake timed out") from exc
            if not connected:
                raise SteamConnectionError("WebSocket handshake failed")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SteamConnectionError("connection round timeout exceeded")
            login_timer = gevent.Timeout(
                min(config.STEAM_LOGIN_TIMEOUT_SECONDS, remaining)
            )
            try:
                with login_timer:
                    result = client.anonymous_login()
            except gevent.Timeout as exc:
                if exc is not login_timer:
                    raise
                raise SteamConnectionError("anonymous login timed out") from exc
            if result != EResult.OK or not client_is_ready(client):
                raise SteamConnectionError(
                    "anonymous login failed: "
                    f"{getattr(result, 'name', result)}"
                )
            directory.mark_success(node)
            logger.info("Connected to Steam CM %s via WebSocket", node.endpoint)
            return client
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit, GreenletExit)):
                raise
            caller_timeout = isinstance(exc, gevent.Timeout)
            if not caller_timeout:
                directory.mark_failure(node)
                logger.warning("Steam CM node %s failed: %s", node.endpoint, exc)
            try:
                _close_client_with_budget(client, deadline)
            except gevent.Timeout:
                if not caller_timeout:
                    raise
                logger.debug(
                    "Timed out closing rejected Steam CM client", exc_info=True
                )
            if caller_timeout:
                raise

    raise SteamConnectionError(
        f"Unable to establish an authenticated Steam WebSocket connection "
        f"after {tried} node attempt(s)"
    )


def create_client() -> SteamClient:
    """Return a connected, anonymously logged-on WebSocket Steam client."""
    deadline = time.monotonic() + config.STEAM_CONNECT_ROUND_TIMEOUT_SECONDS
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SteamConnectionError(
            "connection round timeout exceeded before CM node discovery"
        )
    discovery_timer = gevent.Timeout(remaining)
    candidates: list[CMNode] = []
    try:
        with discovery_timer:
            candidates = node_directory.candidates()
            if not candidates and deadline - time.monotonic() > 0:
                # All cached nodes may be in cooldown.  One forced list refresh
                # is allowed, but a failed node stays excluded until cooldown.
                candidates = node_directory.candidates(force_refresh=True)
    except gevent.Timeout as exc:
        if exc is not discovery_timer:
            raise
        raise SteamConnectionError(
            "Steam CM node discovery exceeded the connection round timeout"
        ) from exc
    if not candidates:
        if deadline - time.monotonic() <= 0:
            raise SteamConnectionError(
                "Steam connection round timed out during CM node discovery"
            )
        raise SteamConnectionError(
            "No eligible Steam CM nodes: all known endpoints are cooling down"
        )
    if deadline - time.monotonic() <= 0:
        raise SteamConnectionError(
            "Steam connection round timed out after CM node discovery"
        )
    return _connect_round(candidates, deadline=deadline)
