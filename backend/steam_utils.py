import os
import requests
from urllib.parse import urlparse
from steam.client import SteamClient
import config
import logging

logger = logging.getLogger(__name__)

_proxy_dict = None
_socks_available = False


class SteamRequestError(RuntimeError):
    """A Steam list, PICS or product request did not return usable data."""


def _setup_socks():
    global _socks_available
    if not config.USE_PROXY:
        print("[proxy] disabled")
        return
    proxy = config.HTTP_PROXY
    if not proxy:
        return
    try:
        p = urlparse(proxy)
        host = p.hostname
        port = p.port or 10808

        try:
            import socks
            import socket
            socks.set_default_proxy(socks.SOCKS5, host, port)
            socket.socket = socks.socksocket
            os.environ.setdefault("SOCKS_PROXY", f"socks5://{host}:{port}")
            _socks_available = True
            print(f"[proxy] SOCKS5 {host}:{port}")
        except ImportError:
            print("[proxy] PySocks not installed, Steam TCP direct")
    except Exception as e:
        print(f"[proxy] config failed: {e}")


_setup_socks()


def _get_proxy():
    global _proxy_dict
    if _proxy_dict is None:
        if config.USE_PROXY and config.HTTP_PROXY:
            _proxy_dict = {"http": config.HTTP_PROXY, "https": config.HTTP_PROXY}
        else:
            _proxy_dict = {}
    return _proxy_dict


def _create_client():
    if config.USE_PROXY and config.HTTP_PROXY:
        os.environ.setdefault("HTTP_PROXY", config.HTTP_PROXY)
        os.environ.setdefault("HTTPS_PROXY", config.HTTP_PROXY)
    client = SteamClient()
    client.anonymous_login()
    client.verbose_debug = False
    return client


def _parse_app_list_page(payload, current_cursor, seen_cursors, seen_pages):
    """Validate one IStoreService GetAppList page and return its IDs/cursor."""
    if not isinstance(payload, dict):
        raise SteamRequestError("Steam app-list response was not a JSON object")
    data = payload.get("response")
    if not isinstance(data, dict):
        raise SteamRequestError("Steam app-list response is missing the response object")
    if "apps" not in data or not isinstance(data["apps"], list):
        raise SteamRequestError("Steam app-list response is missing the apps list")
    have_more = data.get("have_more_results")
    if not isinstance(have_more, bool):
        raise SteamRequestError(
            "Steam app-list response is missing a boolean have_more_results"
        )

    page_ids = []
    for index, app in enumerate(data["apps"]):
        if not isinstance(app, dict):
            raise SteamRequestError(
                f"Steam app-list response has a non-object app at index {index}"
            )
        app_id = app.get("appid")
        if isinstance(app_id, bool) or not isinstance(app_id, int) or app_id < 0:
            raise SteamRequestError(
                f"Steam app-list response has an invalid appid at index {index}"
            )
        page_ids.append(app_id)

    page_signature = tuple(page_ids)
    if page_signature in seen_pages:
        raise SteamRequestError("Steam app-list pagination returned a repeated page")

    next_cursor = current_cursor
    if have_more:
        if not page_ids:
            raise SteamRequestError(
                "Steam app-list page reported more results but returned no apps"
            )
        next_cursor = data.get("last_appid")
        if (
            isinstance(next_cursor, bool)
            or not isinstance(next_cursor, int)
            or next_cursor <= current_cursor
        ):
            raise SteamRequestError(
                "Steam app-list pagination cursor did not advance: "
                f"{current_cursor} -> {next_cursor!r}"
            )
        if next_cursor in seen_cursors:
            raise SteamRequestError(
                f"Steam app-list pagination repeated cursor {next_cursor}"
            )
    seen_pages.add(page_signature)

    return page_ids, have_more, next_cursor


def get_app_list():
    """通过 IStoreService API 分页获取全量 App ID 列表。

    Pagination is validated strictly so a malformed/empty page cannot be
    mistaken for the complete list and a repeated page/cursor cannot spin
    forever.  Errors become SteamRequestError and are retried by the scheduler.
    """
    all_apps = []
    last_appid = 0
    seen_cursors = {0}
    seen_pages = set()
    url = "https://api.steampowered.com/IStoreService/GetAppList/v1/"

    while True:
        params = {
            "max_results": 50000,
            "last_appid": last_appid,
            "include_games": "true",
            "include_dlc": "true",
            "include_software": "true",
            "include_videos": "true",
            "include_hardware": "true",
        }
        if config.STEAM_API_KEY:
            params["key"] = config.STEAM_API_KEY

        try:
            resp = requests.get(url, params=params, timeout=30, proxies=_get_proxy())
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise SteamRequestError("Steam app-list request failed") from exc
        try:
            payload = resp.json()
        except ValueError as exc:
            raise SteamRequestError("Steam app-list response was not valid JSON") from exc

        page_ids, have_more, next_cursor = _parse_app_list_page(
            payload, last_appid, seen_cursors, seen_pages
        )
        all_apps.extend(page_ids)

        if not have_more:
            break
        last_appid = next_cursor
        seen_cursors.add(next_cursor)

    return all_apps


def _pics_get_changes_since(change_number, want_apps, want_packages, client=None):
    """PICS GetChangesSince 通用请求"""
    own_client = client is None
    if own_client:
        client = _create_client()
    try:
        from steam.core.msg import MsgProto
        from steam.enums.emsg import EMsg

        msg = MsgProto(EMsg.ClientPICSChangesSinceRequest)
        msg.body.since_change_number = int(change_number)
        msg.body.send_app_info_changes = want_apps
        msg.body.send_package_info_changes = want_packages

        resp = client.send_job_and_wait(msg, timeout=config.STEAM_TIMEOUT)
        if resp is None:
            raise SteamRequestError(
                f"PICS request returned no response for change_number={change_number}"
            )
        return resp
    except SteamRequestError:
        raise
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise SteamRequestError(
            f"PICS request failed for change_number={change_number}"
        ) from exc
    finally:
        if own_client:
            client.disconnect()


def get_change_number(client=None):
    """获取当前最新的 change number"""
    body = _pics_get_changes_since(0, False, False, client=client)
    return int(getattr(body, "current_change_number", 0))


def get_changes_since(change_number, client=None):
    """获取自某 change number 以来变化的 app_id 列表"""
    body = _pics_get_changes_since(change_number, True, True, client=client)

    apps = [c.appid for c in getattr(body, 'app_changes', [])]
    packages = [c.packageid for c in getattr(body, 'package_changes', [])]
    return {
        "apps": apps,
        "packages": packages,
        "current_change_number": int(
            getattr(body, "current_change_number", change_number)
        ),
        "force_full_update": bool(getattr(body, "force_full_update", False)),
        "force_full_app_update": bool(
            getattr(body, "force_full_app_update", False)
        ),
    }


def _uses_raw_pics_product_info(client) -> bool:
    """Use a raw PICS request only for the real steam SDK implementation.

    The high-level ``client.get_product_info`` drops ``unknown_appids``.  Test
    doubles or callers with a custom product-info method keep using that
    method so they can still be injected deterministically.
    """
    if not all(
        hasattr(client, name) for name in ("send_job", "wait_event", "get_access_tokens")
    ):
        return False
    if "get_product_info" in getattr(client, "__dict__", {}):
        # An instance-level test double/override must win over the SDK method.
        return False
    try:
        from steam.client.builtins.apps import Apps

        return getattr(type(client), "get_product_info", None) is Apps.get_product_info
    except Exception:
        return False


def _get_product_info_batch(client, app_ids):
    """Return one batch's raw app payload plus unknown_appids diagnostics."""
    if not _uses_raw_pics_product_info(client):
        info = client.get_product_info(apps=list(app_ids), timeout=config.STEAM_TIMEOUT)
        return info if isinstance(info, dict) else {}

    from steam.core.msg import MsgProto
    from steam.enums.emsg import EMsg
    import vdf

    message = MsgProto(EMsg.ClientPICSProductInfoRequest)
    tokens = client.get_access_tokens(app_ids=list(app_ids)) or {}
    app_tokens = tokens.get("apps", {}) if isinstance(tokens, dict) else {}
    for app_id in app_ids:
        entry = message.body.apps.add()
        entry.appid = int(app_id)
        entry.access_token = int(app_tokens.get(int(app_id), 0) or 0)
    message.body.meta_data_only = False
    message.body.num_prev_failed = 0
    message.body.supports_package_tokens = 1

    job_id = client.send_job(message)
    if job_id is None:
        raise SteamRequestError("PICS product request did not return a job id")

    apps = {}
    unknown_appids = set()
    malformed_appids = set()
    while True:
        chunks = client.wait_event(
            job_id, timeout=config.STEAM_TIMEOUT, raises=True
        )
        if not chunks:
            raise SteamRequestError("PICS product request returned no response chunk")
        body = chunks[0].body
        for app in getattr(body, "apps", []):
            app_id = int(app.appid)
            data = {}
            if getattr(app, "buffer", None):
                try:
                    decoded = vdf.loads(app.buffer[:-1].decode("utf-8", "replace"))
                    data = decoded.get("appinfo", {}) if isinstance(decoded, dict) else {}
                except Exception:
                    logger.warning(
                        "Could not decode PICS app info for %s; treating it as missing "
                        "so the scheduler retries/queues it",
                        app_id,
                        exc_info=True,
                    )
                    malformed_appids.add(app_id)
                    continue
            if not isinstance(data, dict):
                data = {}
            data["_missing_token"] = bool(getattr(app, "missing_token", False))
            apps[app_id] = data
        for app_id in getattr(body, "unknown_appids", []):
            unknown_appids.add(int(app_id))
        if not getattr(body, "response_pending", False):
            break

    return {
        "apps": apps,
        "unknown_appids": unknown_appids,
        "malformed_appids": malformed_appids,
    }


def get_product_info(app_ids, client=None):
    """批量获取 App 产品信息，提取 name 和 name_localized。

    One PICS product-info request for 1000 apps can exceed the network timeout
    on a fresh VPS, leaving gevent greenlets and an empty catalog.  The outer
    scheduler chunk is therefore sent as smaller PICS batches; the scheduler
    still records progress/commit points using the outer chunk.
    """
    ids = [int(app_id) for app_id in app_ids]
    if not ids:
        return {}
    own_client = client is None
    if own_client:
        client = _create_client()

    try:
        result = {}
        batch_size = config.PRODUCT_INFO_BATCH_SIZE
        for offset in range(0, len(ids), batch_size):
            batch = ids[offset : offset + batch_size]
            info = _get_product_info_batch(client, batch)
            if not isinstance(info, dict) or (
                "apps" not in info
                and "unknown_appids" not in info
                and "malformed_appids" not in info
            ):
                raise SteamRequestError(
                    "PICS product info returned no apps payload for "
                    f"batch at offset {offset} ({len(batch)} ids)"
                )

            apps_by_id = {}
            for app_id_raw, data in (info.get("apps") or {}).items():
                try:
                    apps_by_id[int(app_id_raw)] = data
                except (TypeError, ValueError):
                    logger.warning("Ignoring PICS app entry with invalid id %r", app_id_raw)
            unknown_ids = set()
            for app_id_raw in info.get("unknown_appids") or []:
                try:
                    unknown_ids.add(int(app_id_raw))
                except (TypeError, ValueError):
                    logger.warning(
                        "Ignoring invalid unknown_appids entry %r", app_id_raw
                    )
            malformed_ids = set()
            for app_id_raw in info.get("malformed_appids") or []:
                try:
                    malformed_ids.add(int(app_id_raw))
                except (TypeError, ValueError):
                    logger.warning(
                        "Ignoring invalid malformed_appids entry %r", app_id_raw
                    )

            for app_id in batch:
                if app_id in malformed_ids:
                    # Bad VDF is retryable/missing data, never "unavailable":
                    # leave it out so it is retried and queued for compensation.
                    continue
                if app_id in unknown_ids:
                    # Steam explicitly reported this requested ID as unknown.
                    # It is an explained unavailability, not a missing page
                    # entry that should block the sync cursor forever.
                    result[app_id] = {
                        "name": "",
                        "names": {},
                        "unavailable": True,
                        "reason": "unknown_appid",
                    }
                    continue
                if app_id not in apps_by_id:
                    # Unexplained omission: leave it out so the scheduler can
                    # retry it / keep it in the durable compensation queue.
                    continue
                data = apps_by_id[app_id]
                if not isinstance(data, dict):
                    data = {}
                common = data.get("common", {}) or {}
                name = common.get("name", "") or ""
                names = common.get("name_localized", {}) or {}
                if name or names:
                    result[app_id] = {"name": name, "names": names}
                else:
                    # The app was explicitly present in Steam's response, but
                    # it has no usable name (delisted/restricted/no common
                    # block).  Record it so the scheduler can distinguish an
                    # explained "unavailable" from an unexplained missing ID.
                    result[app_id] = {
                        "name": "",
                        "names": {},
                        "unavailable": True,
                        "reason": "missing_token"
                        if data.get("_missing_token")
                        else "no_name",
                        "missing_token": bool(data.get("_missing_token")),
                    }
        return result
    finally:
        if own_client:
            client.disconnect()
