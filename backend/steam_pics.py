"""Steam PICS change queries and product-info parsing with raw diagnostics."""
from __future__ import annotations

import logging
import time

import config

logger = logging.getLogger(__name__)


class SteamRequestError(RuntimeError):
    """A Steam API/PICS request did not return usable data."""


def _pics_get_changes_since(change_number, want_apps, want_packages, client=None):
    own_client = client is None
    if own_client:
        from steam_client import create_client

        client = create_client()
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
    body = _pics_get_changes_since(0, False, False, client=client)
    return int(getattr(body, "current_change_number", 0))


def get_changes_since(change_number, client=None):
    body = _pics_get_changes_since(change_number, True, True, client=client)
    return {
        "apps": [int(c.appid) for c in getattr(body, "app_changes", [])],
        "packages": [int(c.packageid) for c in getattr(body, "package_changes", [])],
        "current_change_number": int(
            getattr(body, "current_change_number", change_number)
        ),
        "force_full_update": bool(getattr(body, "force_full_update", False)),
        "force_full_app_update": bool(getattr(body, "force_full_app_update", False)),
    }


def _decode_buffer(buffer: bytes):
    import vdf

    decoded = vdf.loads(buffer[:-1].decode("utf-8", "replace"))
    data = decoded.get("appinfo", {}) if isinstance(decoded, dict) else {}
    return data if isinstance(data, dict) else {}


def _extract_name_fields(data: dict) -> tuple[str, dict[str, str]]:
    if not isinstance(data, dict):
        return "", {}
    common = data.get("common")
    if isinstance(common, dict):
        name = common.get("name", "")
        names = common.get("name_localized", {})
    else:
        name = data.get("name", "")
        names = data.get("names", {})
    clean_name = str(name or "").strip()
    clean_names = {
        str(lang): str(value).strip()
        for lang, value in (names or {}).items()
        if str(value or "").strip()
    }
    return clean_name, clean_names


def _empty_batch(requested, records, classifications, diagnostics):
    return {
        "requested": len(requested),
        "apps": records,
        "classifications": classifications,
        "diagnostics": diagnostics,
    }


def _high_level_batch(client, requested, timeout):
    info = client.get_product_info(apps=list(requested), timeout=timeout)
    if not isinstance(info, dict):
        raise SteamRequestError("PICS product info returned no payload")
    apps_by_id = {}
    for raw_id, data in (info.get("apps") or {}).items():
        try:
            apps_by_id[int(raw_id)] = data
        except (TypeError, ValueError):
            continue
    unknown = {int(x) for x in (info.get("unknown_appids") or [])}
    records: dict[int, dict] = {}
    classifications: dict[int, str] = {}
    for app_id in requested:
        if app_id in unknown:
            classifications[app_id] = "unknown_appid"
            continue
        if app_id not in apps_by_id:
            classifications[app_id] = "omitted"
            continue
        name, names = _extract_name_fields(apps_by_id[app_id])
        if name or names:
            classifications[app_id] = "valid"
            records[app_id] = {"name": name, "names": names}
        else:
            classifications[app_id] = "no_name"
    valid = len(records)
    diag = {
        "requested": len(requested),
        "returned": len(apps_by_id),
        "unknown_appids": len(unknown),
        "omitted_appids": sum(1 for v in classifications.values() if v == "omitted"),
        "response_chunks": 1,
        "valid_names": valid,
        "valid_ratio": valid / len(requested) if requested else 0.0,
        "localized_apps": sum(1 for v in records.values() if v.get("names")),
        "localized_names": sum(len(v.get("names") or {}) for v in records.values()),
        "no_name": sum(1 for v in classifications.values() if v == "no_name"),
    }
    return _empty_batch(requested, records, classifications, diag)


def get_product_batch(client, app_ids, *, timeout=None):
    """Fetch one PICS product batch and return raw-diagnostic-rich results."""
    requested = list(dict.fromkeys(int(app_id) for app_id in app_ids))
    timeout = config.STEAM_TIMEOUT if timeout is None else timeout
    if not requested:
        return _empty_batch(requested, {}, {}, {"requested": 0, "valid_names": 0, "valid_ratio": 0.0})
    if not all(hasattr(client, name) for name in ("send_job", "wait_event", "get_access_tokens")):
        return _high_level_batch(client, requested, timeout)

    from steam.core.msg import MsgProto
    from steam.enums.emsg import EMsg

    started = time.monotonic()
    tokens = client.get_access_tokens(app_ids=requested) or {}
    token_duration_ms = int((time.monotonic() - started) * 1000)
    app_tokens = tokens.get("apps", {}) if isinstance(tokens, dict) else {}
    message = MsgProto(EMsg.ClientPICSProductInfoRequest)
    for app_id in requested:
        entry = message.body.apps.add()
        entry.appid = int(app_id)
        entry.access_token = int(app_tokens.get(int(app_id), 0) or 0)
    message.body.meta_data_only = False
    message.body.num_prev_failed = 0
    job_id = client.send_job(message)
    if job_id is None:
        raise SteamRequestError("PICS product request did not return a job id")

    raw_by_id: dict[int, dict] = {}
    unknown: set[int] = set()
    response_chunks = 0
    metadata_only = False
    http_host = ""
    http_min_size = 0
    product_started = time.monotonic()
    while True:
        chunks = client.wait_event(job_id, timeout=timeout, raises=True)
        if not chunks:
            raise SteamRequestError("PICS product request returned no response chunk")
        body = chunks[0].body
        response_chunks += 1
        metadata_only = metadata_only or bool(getattr(body, "meta_data_only", False))
        host_value = getattr(body, "http_host", "") or ""
        if host_value:
            http_host = str(host_value)
            http_min_size = int(getattr(body, "http_min_size", 0) or 0)
        for app in getattr(body, "apps", []):
            app_id = int(app.appid)
            buffer = bytes(getattr(app, "buffer", b"") or b"")
            raw_by_id[app_id] = {
                "buffer": buffer,
                "size": int(getattr(app, "size", 0) or 0),
                "sha": getattr(app, "sha", b"") or b"",
                "missing_token": bool(getattr(app, "missing_token", False)),
                "only_public": bool(getattr(app, "only_public", False)),
            }
        for raw_id in getattr(body, "unknown_appids", []):
            unknown.add(int(raw_id))
        if not getattr(body, "response_pending", False):
            break
    product_duration_ms = int((time.monotonic() - product_started) * 1000)

    records: dict[int, dict] = {}
    classifications: dict[int, str] = {}
    samples: list[dict] = []
    counts = {
        "unknown_appids": len(unknown),
        "omitted_appids": 0,
        "buffer_bytes": 0,
        "declared_bytes": 0,
        "empty_buffer": 0,
        "small_buffer": 0,
        "sha_present": 0,
        "only_public": 0,
        "missing_token": 0,
        "http_eligible": 0,
        "missing_token_no_name": 0,
        "no_common": 0,
        "no_name": 0,
        "malformed_vdf": 0,
        "localized_apps": 0,
        "localized_names": 0,
    }
    for app_id in requested:
        raw = raw_by_id.get(app_id)
        if app_id in unknown and raw is None:
            classifications[app_id] = "unknown_appid"
            continue
        if raw is None:
            classifications[app_id] = "omitted"
            counts["omitted_appids"] += 1
            continue
        buffer = raw["buffer"]
        declared = raw["size"]
        counts["buffer_bytes"] += len(buffer)
        counts["declared_bytes"] += declared
        counts["sha_present"] += int(bool(raw["sha"]))
        counts["only_public"] += int(raw["only_public"])
        if raw["missing_token"]:
            counts["missing_token"] += 1
        if buffer and declared and len(buffer) < declared:
            counts["small_buffer"] += 1
        http_eligible = bool(
            http_host
            and not buffer
            and (declared > 0 or raw["missing_token"] or raw["sha"])
            and (declared >= max(http_min_size, 0))
        )
        counts["http_eligible"] += int(http_eligible)
        sample = {
            "appid": app_id,
            "buffer_len": len(buffer),
            "declared_size": declared,
            "sha_present": bool(raw["sha"]),
            "missing_token": raw["missing_token"],
            "only_public": raw["only_public"],
            "http_eligible": http_eligible,
            "has_common": False,
            "has_name": False,
        }
        if not buffer:
            classification = "metadata_only" if metadata_only else (
                "missing_token" if raw["missing_token"] and not declared and not raw["sha"]
                else "empty_buffer"
            )
            classifications[app_id] = classification
            if classification == "missing_token":
                counts["missing_token_no_name"] += 1
            elif classification == "empty_buffer":
                counts["empty_buffer"] += 1
            samples.append({**sample, "classification": classification})
            continue
        try:
            data = _decode_buffer(buffer)
        except Exception:
            classifications[app_id] = "malformed_vdf"
            counts["malformed_vdf"] += 1
            samples.append({**sample, "classification": "malformed_vdf"})
            continue
        common = data.get("common")
        has_common = isinstance(common, dict)
        name, names = _extract_name_fields(data)
        has_name = bool(name or names)
        sample["has_common"] = has_common
        sample["has_name"] = has_name
        if has_name:
            classifications[app_id] = "valid"
            records[app_id] = {"name": name, "names": names}
            if names:
                counts["localized_apps"] += 1
                counts["localized_names"] += len(names)
        elif raw["missing_token"]:
            classifications[app_id] = "missing_token"
            counts["missing_token_no_name"] += 1
            samples.append({**sample, "classification": "missing_token"})
        elif not has_common:
            classifications[app_id] = "no_common"
            counts["no_common"] += 1
            samples.append({**sample, "classification": "no_common"})
        else:
            classifications[app_id] = "no_name"
            counts["no_name"] += 1
            samples.append({**sample, "classification": "no_name"})

    valid_names = len(records)
    diag = {
        "requested": len(requested),
        "returned": len(raw_by_id),
        "response_chunks": response_chunks,
        "metadata_only": int(metadata_only),
        "http_host_present": int(bool(http_host)),
        "http_min_size": http_min_size,
        "valid_names": valid_names,
        "valid_ratio": valid_names / len(requested) if requested else 0.0,
        "token_request_count": 1,
        "product_request_count": 1,
        "token_duration_ms": token_duration_ms,
        "product_duration_ms": product_duration_ms,
        "samples": samples,
        **counts,
    }
    return _empty_batch(requested, records, classifications, diag)
