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


def get_app_list():
    """通过 IStoreService API 分页获取全量 App ID 列表"""
    all_apps = []
    last_appid = 0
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
            data = resp.json()["response"]
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise SteamRequestError("Steam app-list request failed") from exc

        apps = data.get("apps", [])
        all_apps.extend(app["appid"] for app in apps)

        if not data.get("have_more_results"):
            break
        last_appid = data.get("last_appid", 0)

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
    except Exception as exc:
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
    }


def get_product_info(app_ids, client=None):
    """批量获取 App 产品信息，提取 name 和 name_localized"""
    own_client = client is None
    if own_client:
        client = _create_client()

    try:
        info = client.get_product_info(apps=app_ids, timeout=config.STEAM_TIMEOUT)
        result = {}
        if not info or "apps" not in info:
            raise SteamRequestError(
                f"PICS product info returned no apps payload for {len(app_ids)} ids"
            )

        for app_id_str, data in info["apps"].items():
            app_id = int(app_id_str)
            common = data.get("common", {})
            if not common:
                continue
            name = common.get("name", "") or ""
            names = common.get("name_localized", {}) or {}
            if name or names:
                result[app_id] = {"name": name, "names": names}
        return result
    finally:
        if own_client:
            client.disconnect()
