"""Environment-driven backend configuration.

Docker Compose explicitly sets DATABASE=/data/steam_names.db on all Python
services so the API and the single worker share the same persistent volume.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _float_env(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


DATABASE = os.getenv("DATABASE", "steam_names.db")
CHUNK_SIZE = _int_env("CHUNK_SIZE", 200, 1, 5000)
# Outer catalog chunks are written together; PICS product-info requests are
# subdivided further so one large 1000-app request cannot exceed the timeout.
PRODUCT_INFO_BATCH_SIZE = _int_env("PRODUCT_INFO_BATCH_SIZE", 100, 1, 1000)
LOG_LEVEL = os.getenv("LOG_LEVEL", "info").upper()
STEAM_API_KEY = os.getenv("STEAM_API_KEY", "")
HTTP_PROXY = os.getenv("HTTP_PROXY", "")
USE_PROXY = os.getenv("USE_PROXY", "false").lower() not in ("false", "0", "no", "")
STEAM_TIMEOUT = _float_env("STEAM_TIMEOUT_SECONDS", 30.0, 1.0, 120.0)
STEAM_RETRIES = _int_env("STEAM_RETRIES", 2, 0, 10)
STEAM_RETRY_BACKOFF_SECONDS = _float_env("STEAM_RETRY_BACKOFF_SECONDS", 1.0, 0.0, 60.0)
# WebSocket CM connection settings.  Per-node handshake/login timeouts are
# bounded inside one overall round; failed nodes cool down before reuse.
STEAM_NODE_CONNECT_TIMEOUT_SECONDS = _float_env(
    "STEAM_NODE_CONNECT_TIMEOUT_SECONDS", 10.0, 1.0, 120.0
)
STEAM_LOGIN_TIMEOUT_SECONDS = _float_env(
    "STEAM_LOGIN_TIMEOUT_SECONDS", 15.0, 1.0, 120.0
)
STEAM_MAX_CM_NODES_PER_ROUND = _int_env("STEAM_MAX_CM_NODES_PER_ROUND", 3, 1, 20)
STEAM_CONNECT_ROUND_TIMEOUT_SECONDS = _float_env(
    "STEAM_CONNECT_ROUND_TIMEOUT_SECONDS", 60.0, 5.0, 600.0
)
STEAM_DISCONNECT_TIMEOUT_SECONDS = _float_env(
    "STEAM_DISCONNECT_TIMEOUT_SECONDS", 3.0, 0.1, 30.0
)
STEAM_CM_CACHE_SECONDS = _int_env("STEAM_CM_CACHE_SECONDS", 1800, 0, 86400)
STEAM_CM_FAILURE_COOLDOWN_SECONDS = _int_env(
    "STEAM_CM_FAILURE_COOLDOWN_SECONDS", 600, 0, 86400
)
STEAM_MAX_WS_MESSAGE_BYTES = _int_env(
    "STEAM_MAX_WS_MESSAGE_BYTES", 32 * 1024 * 1024, 1024 * 1024, 256 * 1024 * 1024
)
# After this many attempts for the same unexplained missing AppID, keep it in
# the durable pending_products queue and let the sync cursor move; the worker
# retries the queue on subsequent cycles.
PENDING_PRODUCT_PARK_AFTER = _int_env("PENDING_PRODUCT_PARK_AFTER", 3, 1, 100)
# Failed compensation-queue retries back off exponentially from this base.
PENDING_PRODUCT_RETRY_BASE_SECONDS = _int_env(
    "PENDING_PRODUCT_RETRY_BASE_SECONDS", 60, 0, 3600
)
SYNC_INTERVAL_SECONDS = _float_env("SYNC_INTERVAL_SECONDS", 15.0, 1.0, 3600.0)
RECONCILE_INTERVAL_SECONDS = _int_env(
    "RECONCILE_INTERVAL_SECONDS", 7 * 24 * 3600, 3600, 90 * 24 * 3600
)

INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
MAX_BATCH_ITEMS = _int_env("MAX_BATCH_ITEMS", 100, 1, 500)
MAX_QUERY_LENGTH = _int_env("MAX_QUERY_LENGTH", 200, 1, 1000)
MAX_CANDIDATES = _int_env("MAX_CANDIDATES", 20, 1, 100)
DEFAULT_CANDIDATE_LIMIT = _int_env("DEFAULT_CANDIDATE_LIMIT", 10, 1, MAX_CANDIDATES)


def get_db_path() -> str:
    return DATABASE


def database_parent() -> Path:
    return Path(DATABASE).expanduser().resolve().parent
