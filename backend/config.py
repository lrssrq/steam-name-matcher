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
CATALOG_WRITE_BATCH_SIZE = _int_env("CATALOG_WRITE_BATCH_SIZE", 2000, 1, 50000)
CATALOG_REFRESH_INTERVAL_SECONDS = _int_env(
    "CATALOG_REFRESH_INTERVAL_SECONDS", 86400, 60, 90 * 24 * 3600
)
PRODUCT_INFO_BATCH_SIZE = _int_env("PRODUCT_INFO_BATCH_SIZE", 500, 1, 5000)
LOG_LEVEL = os.getenv("LOG_LEVEL", "info").upper()
STEAM_API_KEY = os.getenv("STEAM_API_KEY", "")
HTTP_PROXY = os.getenv("HTTP_PROXY", "")
HTTPS_PROXY = os.getenv("HTTPS_PROXY", "")
USE_PROXY = os.getenv("USE_PROXY", "false").lower() not in ("false", "0", "no", "")
STEAM_TIMEOUT = _float_env("STEAM_TIMEOUT_SECONDS", 60.0, 1.0, 300.0)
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
PICS_APPIDS_PER_MINUTE = _int_env("PICS_APPIDS_PER_MINUTE", 3000, 1, 1000000)
PICS_MIN_REQUEST_INTERVAL_SECONDS = _float_env(
    "PICS_MIN_REQUEST_INTERVAL_SECONDS", 0.5, 0.0, 600.0
)
PICS_QUALITY_MIN_BATCH_SIZE = _int_env("PICS_QUALITY_MIN_BATCH_SIZE", 50, 1, 5000)
PICS_QUALITY_WARN_RATIO = _float_env("PICS_QUALITY_WARN_RATIO", 0.90, 0.0, 1.0)
PICS_QUALITY_MIN_RATIO = _float_env("PICS_QUALITY_MIN_RATIO", 0.50, 0.0, 1.0)
PICS_QUALITY_CRITICAL_RATIO = _float_env(
    "PICS_QUALITY_CRITICAL_RATIO", 0.10, 0.0, 1.0
)
PICS_COOLDOWN_INITIAL_SECONDS = _int_env(
    "PICS_COOLDOWN_INITIAL_SECONDS", 300, 1, 86400
)
PICS_COOLDOWN_MAX_SECONDS = _int_env("PICS_COOLDOWN_MAX_SECONDS", 1800, 1, 86400)
PICS_RECOVERY_PROBE_SIZE = _int_env("PICS_RECOVERY_PROBE_SIZE", 20, 1, 500)
PICS_RECOVERY_HEALTHY_BATCHES = _int_env(
    "PICS_RECOVERY_HEALTHY_BATCHES", 3, 1, 100
)
PICS_RECOVERY_RATE_FACTOR = _float_env(
    "PICS_RECOVERY_RATE_FACTOR", 0.5, 0.01, 1.0
)
PICS_DIAGNOSTICS = os.getenv("PICS_DIAGNOSTICS", "true").lower() not in (
    "false",
    "0",
    "no",
    "",
)
PICS_DIAGNOSTIC_SAMPLE_SIZE = _int_env("PICS_DIAGNOSTIC_SAMPLE_SIZE", 5, 0, 50)
PICS_LOG_EVERY_BATCHES = _int_env("PICS_LOG_EVERY_BATCHES", 10, 1, 1000)
PICS_LOG_DIR = os.getenv("PICS_LOG_DIR", "/data/logs")
PICS_DIAGNOSTICS_FILE = os.getenv(
    "PICS_DIAGNOSTICS_FILE",
    os.path.join(PICS_LOG_DIR, "pics-diagnostics.jsonl"),
)
SYNC_INTERVAL_SECONDS = _float_env("SYNC_INTERVAL_SECONDS", 15.0, 1.0, 3600.0)
RECONCILE_INTERVAL_SECONDS = _int_env(
    "RECONCILE_INTERVAL_SECONDS", 604800, 3600, 90 * 24 * 3600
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
