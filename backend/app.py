"""Internal Flask search API.

This process never initializes the catalog, migrates SQLite, or runs a sync
scheduler.  It is reachable only on the internal Compose network and requires
the shared INTERNAL_API_TOKEN for every catalog endpoint.
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import sqlite3

from flask import Flask, jsonify, request

import config
import db
import matching

logger = logging.getLogger(__name__)
_LANG = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _error_response(
    code: str,
    message: str,
    status: int,
    *,
    retryable: bool = False,
    reason: str | None = None,
) -> tuple:
    error: dict = {"code": code, "message": message, "retryable": retryable}
    if reason is not None:
        error["reason"] = reason
    return jsonify({"error": error}), status


def _check_internal_auth():
    expected = config.INTERNAL_API_TOKEN
    if not expected:
        return _error_response(
            "not_configured",
            "Search API is unavailable: INTERNAL_API_TOKEN is not configured.",
            503,
            retryable=True,
        )
    provided = request.headers.get("Authorization", "")
    expected_header = f"Bearer {expected}"
    if not hmac.compare_digest(provided.encode("utf-8"), expected_header.encode("utf-8")):
        response = _error_response("unauthorized", "Invalid internal API credentials.", 401)
        response[0].headers["WWW-Authenticate"] = "Bearer"
        return response
    return None


def _check_ready():
    ready, reason = db.readiness()
    if ready:
        return None
    return _error_response(
        "not_ready",
        "The search catalog is still initializing or unavailable. Please retry shortly.",
        503,
        retryable=True,
        reason=reason,
    )


def _parse_bool(value, *, field: str, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    raise ValueError(f"{field} must be a boolean")


def _parse_limit(value, *, field: str, default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if not 1 <= parsed <= config.MAX_CANDIDATES:
        raise ValueError(f"{field} must be between 1 and {config.MAX_CANDIDATES}")
    return parsed


def _validate_query(value, *, field: str = "q") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise ValueError(f"{field} is required")
    if len(cleaned) > config.MAX_QUERY_LENGTH:
        raise ValueError(
            f"{field} must be at most {config.MAX_QUERY_LENGTH} characters"
        )
    return cleaned


def _validate_lang(value) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _LANG.fullmatch(value.strip()):
        raise ValueError("lang must be a short language code such as english or schinese")
    return value.strip()


def _search_payload(outcome: dict) -> dict:
    payload = dict(outcome)
    # Keep the legacy `results`/`count` aliases while exposing the unified
    # match metadata and candidate scores alongside them.
    payload["results"] = outcome["candidates"]
    payload["count"] = len(outcome["candidates"])
    return payload


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    app.json.ensure_ascii = False

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.get("/ready")
    def ready():
        is_ready, reason = db.readiness()
        if not is_ready:
            return _error_response(
                "not_ready",
                "The search catalog is not ready.",
                503,
                retryable=True,
                reason=reason,
            )
        return jsonify(
            {
                "status": "ready",
                "last_sync_success_at": db.get_state("last_sync_success_at"),
                "last_sync_result": db.get_state("last_sync_result"),
            }
        )

    @app.get("/search")
    def search_api():
        auth_error = _check_internal_auth()
        if auth_error is not None:
            return auth_error
        ready_error = _check_ready()
        if ready_error is not None:
            return ready_error
        try:
            query = _validate_query(request.args.get("q", ""))
            strip_prices = _parse_bool(
                request.args.get("strip_prices"),
                field="strip_prices",
                default=False,
            )
            limit = _parse_limit(
                request.args.get("limit"),
                field="limit",
                default=config.DEFAULT_CANDIDATE_LIMIT,
            )
            lang = _validate_lang(request.args.get("lang"))
        except ValueError as exc:
            return _error_response("invalid_request", str(exc), 400)

        try:
            outcome = matching.search_game(
                query, strip_prices=strip_prices, limit=limit, lang=lang
            )
        except sqlite3.Error:
            logger.exception("Catalog lookup failed for single search")
            return _error_response(
                "database_error",
                "The catalog database could not be queried. Please retry.",
                503,
                retryable=True,
            )
        return jsonify(_search_payload(outcome))

    @app.post("/search/batch")
    def search_batch_api():
        auth_error = _check_internal_auth()
        if auth_error is not None:
            return auth_error
        ready_error = _check_ready()
        if ready_error is not None:
            return ready_error
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            return _error_response(
                "invalid_request", "Body must be JSON with an items array.", 400
            )
        raw_items = body["items"]
        if not 1 <= len(raw_items) <= config.MAX_BATCH_ITEMS:
            return _error_response(
                "invalid_request",
                f"items must contain between 1 and {config.MAX_BATCH_ITEMS} entries.",
                400,
            )

        validated: list[dict] = []
        seen_ids: set[str] = set()
        try:
            for index, item in enumerate(raw_items):
                if not isinstance(item, dict):
                    raise ValueError(f"items[{index}] must be an object")
                item_id = item.get("id")
                if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 128:
                    raise ValueError(f"items[{index}].id must be a non-empty string up to 128 chars")
                if item_id in seen_ids:
                    raise ValueError(f"duplicate item id {item_id!r}")
                seen_ids.add(item_id)
                strip_raw = (
                    item["stripPrices"]
                    if "stripPrices" in item
                    else item.get("strip_prices", False)
                )
                if not isinstance(strip_raw, bool):
                    raise ValueError(
                        f"items[{index}].stripPrices must be a boolean"
                    )
                validated.append(
                    {
                        "id": item_id,
                        "query": _validate_query(
                            item.get("query"), field=f"items[{index}].query"
                        ),
                        "strip_prices": strip_raw,
                        "limit": _parse_limit(
                            item.get("limit"),
                            field=f"items[{index}].limit",
                            default=config.DEFAULT_CANDIDATE_LIMIT,
                        ),
                        "lang": _validate_lang(item.get("lang")),
                    }
                )
        except ValueError as exc:
            return _error_response("invalid_request", str(exc), 400)

        # Same query under the same conditions is a single catalog lookup, even
        # if callers bypass the web proxy's deduplication.
        cache: dict[tuple, dict] = {}
        try:
            for item in validated:
                key = (
                    item["query"],
                    item["strip_prices"],
                    item["limit"],
                    item["lang"],
                )
                if key not in cache:
                    cache[key] = matching.search_game(
                        item["query"],
                        strip_prices=item["strip_prices"],
                        limit=item["limit"],
                        lang=item["lang"],
                    )
        except sqlite3.Error:
            logger.exception("Catalog lookup failed for batch search")
            return _error_response(
                "database_error",
                "The catalog database could not be queried. Please retry.",
                503,
                retryable=True,
            )

        results = []
        for item in validated:
            key = (
                item["query"],
                item["strip_prices"],
                item["limit"],
                item["lang"],
            )
            results.append({"id": item["id"], "ok": True, **cache[key]})
        return jsonify({"results": results, "unique_queries": len(cache)})

    @app.get("/app/<int:app_id>")
    def app_detail(app_id: int):
        auth_error = _check_internal_auth()
        if auth_error is not None:
            return auth_error
        ready_error = _check_ready()
        if ready_error is not None:
            return ready_error
        try:
            data = db.get_app_by_id(app_id)
        except sqlite3.Error:
            logger.exception("Catalog lookup failed for app %s", app_id)
            return _error_response(
                "database_error",
                "The catalog database could not be queried. Please retry.",
                503,
                retryable=True,
            )
        if not data:
            return _error_response("not_found", "App not found.", 404)
        return jsonify(data)

    @app.errorhandler(404)
    def not_found(_error):
        return _error_response("not_found", "Endpoint not found.", 404)

    @app.errorhandler(405)
    def method_not_allowed(_error):
        return _error_response("method_not_allowed", "Method not allowed.", 405)

    @app.errorhandler(413)
    def too_large(_error):
        return _error_response("payload_too_large", "Request body is too large.", 413)

    @app.errorhandler(sqlite3.Error)
    def sqlite_error(_error):
        logger.exception("Unhandled catalog database error")
        return _error_response(
            "database_error",
            "The catalog database could not be queried. Please retry.",
            503,
            retryable=True,
        )

    @app.errorhandler(Exception)
    def unhandled_error(_error):
        logger.exception("Unhandled API error")
        return _error_response("internal_error", "Internal server error.", 500)

    return app


app = create_app()


if __name__ == "__main__":
    # Local development convenience only. Production uses gunicorn via
    # start.sh and still never runs migrations or a sync scheduler here.
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
