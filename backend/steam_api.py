"""Steam Store Web API access for the complete app directory."""
from __future__ import annotations

import logging

import requests

import config
from steam_client import SteamConnectionError, http_get
from steam_pics import SteamRequestError

logger = logging.getLogger(__name__)


class AppList(list):
    """List-compatible app IDs plus ``entries`` preserving GetAppList names."""

    def __init__(self, entries):
        self.entries = list(entries)
        super().__init__(app_id for app_id, _name in self.entries)


def _parse_app_list_page(payload, current_cursor, seen_cursors, seen_pages):
    """Validate one IStoreService GetAppList page and return its entries."""
    if not isinstance(payload, dict):
        raise SteamRequestError("Steam app-list response was not a JSON object")
    data = payload.get("response")
    if not isinstance(data, dict):
        raise SteamRequestError("Steam app-list response is missing the response object")
    if "apps" not in data or not isinstance(data["apps"], list):
        raise SteamRequestError("Steam app-list response is missing the apps list")
    have_more = data.get("have_more_results")
    if have_more is None:
        have_more = False
    elif not isinstance(have_more, bool):
        raise SteamRequestError(
            "Steam app-list response has a non-boolean have_more_results"
        )

    page_ids = []
    page_entries = []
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
        name = app.get("name", "")
        if name is None:
            name = ""
        elif not isinstance(name, str):
            raise SteamRequestError(
                f"Steam app-list response has a non-string name at index {index}"
            )
        page_ids.append(app_id)
        page_entries.append((app_id, name.strip()))

    page_signature = tuple(page_ids)
    if page_signature in seen_pages:
        raise SteamRequestError("Steam app-list pagination returned a repeated page")
    if current_cursor and not page_ids:
        raise SteamRequestError("Steam app-list continuation returned no apps")
    if page_ids and (
        page_ids[0] <= current_cursor
        or any(a >= b for a, b in zip(page_ids, page_ids[1:]))
    ):
        raise SteamRequestError("Steam app-list AppIDs did not advance in order")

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
        if next_cursor != page_ids[-1]:
            raise SteamRequestError(
                "Steam app-list cursor does not match the last AppID: "
                f"{next_cursor} != {page_ids[-1]}"
            )
    seen_pages.add(page_signature)
    return AppList(page_entries), have_more, next_cursor


def get_app_list():
    """Return the complete validated GetAppList as an ``AppList``.

    Each entry retains the API's store name alongside the AppID.  Pagination
    failures leave this function with an exception rather than a partial list.
    """
    all_entries = []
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
            resp = http_get(url, params=params, timeout=30)
            resp.raise_for_status()
        except (requests.RequestException, SteamConnectionError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"HTTP {status}" if status is not None else type(exc).__name__
            raise SteamRequestError(
                f"Steam app-list request failed ({detail})"
            ) from None
        try:
            payload = resp.json()
        except ValueError as exc:
            raise SteamRequestError("Steam app-list response was not valid JSON") from exc
        page_entries, have_more, next_cursor = _parse_app_list_page(
            payload, last_appid, seen_cursors, seen_pages
        )
        all_entries.extend(page_entries.entries)
        if not have_more:
            break
        last_appid = next_cursor
        seen_cursors.add(next_cursor)
    return AppList(all_entries)
