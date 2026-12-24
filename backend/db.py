"""SQLite catalog storage, format validation, FTS, and ranked lookups.

The database is shared by one writer (the worker) and one or more read-only API
processes.  This module intentionally does not swallow SQLite failures: a
catalog lookup error must never be presented as "no match", because callers may
otherwise strip digits from a real title and select the wrong game.

This release defines a single current catalog format.  Older or unknown files
are never migrated or modified in place: ``init_db`` raises
``DatabaseFormatError`` and the operator must start from a fresh volume.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Mapping

import config

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "5"
FTS_VERSION = "1"
DATABASE_FORMAT = "steam-name-matcher-catalog-v2"
DATABASE_APPLICATION_ID = 0x534E4D31

_FTS_SPECIAL = re.compile(r'["*+\-():^]')
_ALPHA_NUM = re.compile(r"(?<=[a-zA-Z])(?=\d)|(?<=\d)(?=[a-zA-Z])")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_STRIP_SYMBOLS = re.compile(r"[^a-zA-Z0-9一-鿿\s]")
_WHITESPACE = re.compile(r"\s+")


class DatabaseUnavailable(RuntimeError):
    """The catalog database is missing, locked, or otherwise unreadable."""


class DatabaseFormatError(RuntimeError):
    """The file is not a database created by this catalog format release."""


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS apps (
        app_id          INTEGER PRIMARY KEY,
        store_name      TEXT NOT NULL DEFAULT '',
        pics_name       TEXT,
        name            TEXT NOT NULL DEFAULT '',
        name_key        TEXT NOT NULL DEFAULT '',
        pics_status     TEXT NOT NULL DEFAULT 'pending'
            CHECK (pics_status IN ('pending','complete','unavailable','retry')),
        change_number   INTEGER NOT NULL DEFAULT 0,
        pics_checked_at INTEGER,
        updated_at      INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_localized_names (
        app_id   INTEGER NOT NULL,
        lang     TEXT NOT NULL,
        name     TEXT NOT NULL,
        name_key TEXT NOT NULL,
        PRIMARY KEY (app_id, lang),
        FOREIGN KEY (app_id) REFERENCES apps(app_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS apps_fts USING fts5(
        name,
        localized_names,
        tokenize='trigram'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS state (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_products (
        app_id        INTEGER PRIMARY KEY,
        attempts      INTEGER NOT NULL DEFAULT 0,
        next_retry_at INTEGER NOT NULL,
        last_error    TEXT,
        updated_at    INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_apps_name_key ON apps(name_key)",
    "CREATE INDEX IF NOT EXISTS idx_apps_pics_status ON apps(pics_status, app_id)",
    "CREATE INDEX IF NOT EXISTS idx_localized_name_key ON app_localized_names(name_key)",
)


def _normalize_fts(text: str) -> str:
    text = _STRIP_SYMBOLS.sub(" ", text or "")
    text = _CAMEL.sub(" ", text)
    text = _ALPHA_NUM.sub(" ", text)
    return text


def comparison_key(text: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in normalized if ch.isalnum())


def spaced_key(text: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    spaced = "".join(ch if ch.isalnum() else " " for ch in normalized)
    return _WHITESPACE.sub(" ", spaced).strip()


def get_conn(readonly: bool = False, timeout: float = 10.0) -> sqlite3.Connection:
    if readonly:
        uri = Path(config.DATABASE).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(config.DATABASE, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    conn.execute("PRAGMA foreign_keys=ON")
    if readonly:
        conn.execute("PRAGMA query_only=ON")
    return conn


def _set_state_in_conn(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        """
        INSERT INTO state (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, str(value)),
    )


def _state_in_conn(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        ).fetchall()
    }


def _required_schema_columns() -> dict[str, set[str]]:
    return {
        "apps": {
            "app_id", "store_name", "pics_name", "name", "name_key",
            "pics_status", "change_number", "pics_checked_at", "updated_at",
        },
        "app_localized_names": {"app_id", "lang", "name", "name_key"},
        "pending_products": {"app_id", "attempts", "next_retry_at", "last_error", "updated_at"},
        "state": {"key", "value"},
    }


def _database_format_problem(conn: sqlite3.Connection) -> str | None:
    application_id = conn.execute("PRAGMA application_id").fetchone()[0]
    if application_id != DATABASE_APPLICATION_ID:
        return f"application_id={application_id}"
    tables = _table_names(conn)
    required_tables = set(_required_schema_columns()) | {"apps_fts"}
    missing = sorted(required_tables - tables)
    if missing:
        return f"missing tables={','.join(missing)}"
    for table, required in _required_schema_columns().items():
        actual = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        missing_columns = sorted(required - actual)
        if missing_columns:
            return f"table {table} missing columns={','.join(missing_columns)}"
    format_id = _state_in_conn(conn, "database_format")
    if format_id != DATABASE_FORMAT:
        return f"database_format={format_id!r}"
    if _state_in_conn(conn, "schema_version") != SCHEMA_VERSION:
        return f"schema_version={_state_in_conn(conn, 'schema_version')!r}"
    return None


def _create_schema(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)


def init_db() -> None:
    """Create schema 5 on an empty file or validate the exact current schema.

    No ALTER TABLE, migration, repair, or compatibility path is supported.
    Existing files with another format are rejected without modification.
    """
    database_path = Path(config.DATABASE)
    existed_before = database_path.exists()
    size_before = database_path.stat().st_size if existed_before else 0
    conn = get_conn()
    try:
        try:
            has_tables = bool(_table_names(conn))
            problem = _database_format_problem(conn) if has_tables else None
            if not has_tables and existed_before and size_before > 0:
                application_id = conn.execute("PRAGMA application_id").fetchone()[0]
                user_version = conn.execute("PRAGMA user_version").fetchone()[0]
                if application_id != 0 or user_version != 0:
                    problem = (
                        "no catalog tables with foreign header "
                        f"application_id={application_id}, user_version={user_version}"
                    )
                    has_tables = True
        except sqlite3.DatabaseError as exc:
            error_code = getattr(exc, "sqlite_errorcode", None)
            primary_code = error_code & 0xFF if isinstance(error_code, int) else None
            if primary_code != sqlite3.SQLITE_NOTADB:
                raise
            raise DatabaseFormatError(
                "Unsupported or unreadable catalog database (not a valid SQLite "
                "catalog); use a new empty volume. The existing file was not modified."
            ) from exc
        if has_tables:
            if problem is not None:
                raise DatabaseFormatError(
                    "Unsupported or incompatible catalog database "
                    f"({problem}); use a new empty volume. The existing file "
                    "was not modified."
                )
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            return
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("BEGIN")
        _create_schema(conn)
        _set_state_in_conn(conn, "database_format", DATABASE_FORMAT)
        _set_state_in_conn(conn, "schema_version", SCHEMA_VERSION)
        _set_state_in_conn(conn, "fts_version", FTS_VERSION)
        _set_state_in_conn(conn, "catalog_status", "empty")
        _set_state_in_conn(conn, "pics_status", "pending")
        _set_state_in_conn(conn, "service_ready", "0")
        conn.execute(f"PRAGMA application_id = {DATABASE_APPLICATION_ID}")
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def reset_catalog_for_rebuild() -> None:
    """Clear catalog data when an interrupted base catalog is being rebuilt."""
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        conn.execute("DELETE FROM apps_fts")
        conn.execute("DELETE FROM app_localized_names")
        conn.execute("DELETE FROM apps")
        conn.execute("DELETE FROM pending_products")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def apply_catalog_entries(entries: Iterable[tuple[int, str]]) -> int:
    """Upsert GetAppList app IDs/store names without touching PICS names.

    PICS names and localized names are preserved for existing rows.  The FTS
    index is rebuilt after the complete validated list has been written.
    """
    conn = get_conn()
    written = 0
    now = int(time.time())
    try:
        conn.execute("BEGIN")
        for raw_app_id, raw_store_name in entries:
            app_id = int(raw_app_id)
            store_name = str(raw_store_name or "").strip()
            existing = conn.execute(
                "SELECT pics_name FROM apps WHERE app_id = ?", (app_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO apps
                        (app_id, store_name, pics_name, name, name_key,
                         pics_status, change_number, updated_at)
                    VALUES (?, ?, NULL, ?, ?, 'pending', 0, ?)
                    """,
                    (app_id, store_name, store_name, comparison_key(store_name), now),
                )
            else:
                pics_name = str(existing["pics_name"] or "").strip()
                if pics_name:
                    conn.execute(
                        "UPDATE apps SET store_name = ?, updated_at = ? WHERE app_id = ?",
                        (store_name, now, app_id),
                    )
                else:
                    conn.execute(
                        "UPDATE apps SET store_name = ?, name = ?, name_key = ?, updated_at = ? "
                        "WHERE app_id = ?",
                        (store_name, store_name, comparison_key(store_name), now, app_id),
                    )
            written += 1
        conn.commit()
        return written
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _localized_rows(conn: sqlite3.Connection, app_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT lang, name FROM app_localized_names WHERE app_id = ? ORDER BY lang",
        (app_id,),
    ).fetchall()


def _clean_localized(names_dict: Mapping[str, str] | None) -> dict[str, str]:
    return {
        str(lang): str(loc_name).strip()
        for lang, loc_name in (names_dict or {}).items()
        if str(loc_name or "").strip()
    }


def _update_fts_row_in_conn(
    conn: sqlite3.Connection, app_id: int, name: str, localized_names: list[str]
) -> None:
    conn.execute("DELETE FROM apps_fts WHERE rowid = ?", (app_id,))
    conn.execute(
        "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)",
        (app_id, _normalize_fts(name), _normalize_fts(" ".join(localized_names))),
    )


def _queue_pending_in_conn(
    conn: sqlite3.Connection, app_id: int, error: str | None, now: int
) -> int:
    row = conn.execute(
        "SELECT attempts FROM pending_products WHERE app_id = ?", (app_id,)
    ).fetchone()
    attempts = int(row["attempts"]) + 1 if row else 1
    delay = min(60 * (2 ** min(attempts - 1, 10)), 6 * 3600)
    conn.execute(
        """
        INSERT INTO pending_products
            (app_id, attempts, next_retry_at, last_error, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(app_id) DO UPDATE SET
            attempts = excluded.attempts,
            next_retry_at = excluded.next_retry_at,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
        """,
        (app_id, attempts, now + delay, error, now),
    )
    return attempts


def commit_pics_results(results: Iterable[dict], now: int | None = None) -> int:
    """Apply one already quality-approved PICS batch atomically.

    Each item has app_id, status (complete/unavailable/retry), optional
    pics_name, names, last_error, checked_at and change_number.
    """
    now = int(time.time() if now is None else now)
    conn = get_conn()
    written = 0
    try:
        conn.execute("BEGIN")
        for item in results:
            app_id = int(item["app_id"])
            status = str(item["status"])
            checked_at = int(item.get("checked_at", now))
            existing = conn.execute(
                "SELECT store_name FROM apps WHERE app_id = ?", (app_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO apps (app_id, store_name, name, name_key, pics_status, updated_at) "
                    "VALUES (?, '', '', '', ?, ?)",
                    (app_id, status, now),
                )
                # Every apps row must have an FTS row, including incremental
                # changes that are currently retry/unavailable with no name.
                _update_fts_row_in_conn(conn, app_id, "", [])
                store_name = ""
            else:
                store_name = str(existing["store_name"] or "").strip()
            if status == "complete":
                pics_name = str(item.get("pics_name") or "").strip()
                clean_names = _clean_localized(item.get("names"))
                effective = pics_name or store_name
                conn.execute(
                    """
                    UPDATE apps SET pics_name = ?, name = ?, name_key = ?, pics_status = 'complete',
                        pics_checked_at = ?, updated_at = ?,
                        change_number = COALESCE(?, change_number)
                    WHERE app_id = ?
                    """,
                    (
                        pics_name or None,
                        effective,
                        comparison_key(effective),
                        checked_at,
                        now,
                        item.get("change_number"),
                        app_id,
                    ),
                )
                conn.execute("DELETE FROM app_localized_names WHERE app_id = ?", (app_id,))
                for lang, loc_name in clean_names.items():
                    conn.execute(
                        "INSERT INTO app_localized_names (app_id, lang, name, name_key) "
                        "VALUES (?, ?, ?, ?)",
                        (app_id, lang, loc_name, comparison_key(loc_name)),
                    )
                _update_fts_row_in_conn(conn, app_id, effective, list(clean_names.values()))
                conn.execute("DELETE FROM pending_products WHERE app_id = ?", (app_id,))
            elif status == "retry":
                conn.execute(
                    "UPDATE apps SET pics_status = 'retry', pics_checked_at = ?, updated_at = ?, "
                    "change_number = COALESCE(?, change_number) WHERE app_id = ?",
                    (checked_at, now, item.get("change_number"), app_id),
                )
                _queue_pending_in_conn(conn, app_id, item.get("last_error") or "retry", now)
            elif status == "unavailable":
                conn.execute(
                    "UPDATE apps SET pics_status = 'unavailable', pics_checked_at = ?, updated_at = ?, "
                    "change_number = COALESCE(?, change_number) WHERE app_id = ?",
                    (checked_at, now, item.get("change_number"), app_id),
                )
                conn.execute("DELETE FROM pending_products WHERE app_id = ?", (app_id,))
            elif status == "pending":
                conn.execute(
                    "UPDATE apps SET pics_status = 'pending', pics_checked_at = ?, updated_at = ?, "
                    "change_number = COALESCE(?, change_number) WHERE app_id = ?",
                    (checked_at, now, item.get("change_number"), app_id),
                )
                conn.execute("DELETE FROM pending_products WHERE app_id = ?", (app_id,))
            else:
                raise ValueError(f"Unsupported PICS status: {status}")
            written += 1
        conn.commit()
        return written
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def queue_pending_products(
    app_ids: Iterable[int], error: str | None = None, now: int | None = None
) -> dict[int, int]:
    ids = sorted({int(app_id) for app_id in app_ids})
    if not ids:
        return {}
    now = int(time.time() if now is None else now)
    conn = get_conn()
    attempts: dict[int, int] = {}
    try:
        conn.execute("BEGIN")
        for app_id in ids:
            attempts[app_id] = _queue_pending_in_conn(conn, app_id, error, now)
            conn.execute(
                "UPDATE apps SET pics_status = 'retry', updated_at = ? WHERE app_id = ?",
                (now, app_id),
            )
        conn.commit()
        return attempts
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def clear_pending_products(app_ids: Iterable[int]) -> None:
    ids = sorted({int(app_id) for app_id in app_ids})
    if not ids:
        return
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM pending_products WHERE app_id IN ({placeholders})", chunk)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_pics_pending_ids(limit: int = 500) -> list[int]:
    conn = get_conn(readonly=True)
    try:
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM apps WHERE pics_status = 'pending' ORDER BY app_id LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        ]
    finally:
        conn.close()


def get_pics_healthy_sample_ids(limit: int = 20) -> list[int]:
    conn = get_conn(readonly=True)
    try:
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM apps WHERE pics_status = 'complete' ORDER BY app_id LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        ]
    finally:
        conn.close()


def get_pics_counts() -> dict[str, int]:
    counts = {"pending": 0, "complete": 0, "unavailable": 0, "retry": 0}
    conn = get_conn(readonly=True)
    try:
        for row in conn.execute(
            "SELECT pics_status, COUNT(*) AS count FROM apps GROUP BY pics_status"
        ).fetchall():
            counts[str(row["pics_status"])] = int(row["count"])
        return counts
    finally:
        conn.close()


def get_due_pending_product_ids(limit: int = 500, now: int | None = None) -> list[int]:
    now = int(time.time() if now is None else now)
    conn = get_conn(readonly=True)
    try:
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM pending_products WHERE next_retry_at <= ? "
                "ORDER BY next_retry_at, app_id LIMIT ?",
                (now, max(1, int(limit))),
            ).fetchall()
        ]
    finally:
        conn.close()


def count_pending_products() -> int:
    conn = get_conn(readonly=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM pending_products").fetchone()[0])
    finally:
        conn.close()


def get_state(key: str, conn: sqlite3.Connection | None = None) -> str | None:
    own = conn is None
    conn = conn or get_conn(readonly=True)
    try:
        return _state_in_conn(conn, key)
    finally:
        if own:
            conn.close()


def set_state(key: str, value: object) -> None:
    conn = get_conn()
    try:
        _set_state_in_conn(conn, key, value)
        conn.commit()
    finally:
        conn.close()


def set_states(values: Mapping[str, object]) -> None:
    if not values:
        return
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        for key, value in values.items():
            _set_state_in_conn(conn, key, value)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def count_apps() -> int:
    conn = get_conn(readonly=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0])
    finally:
        conn.close()


def get_all_app_ids(conn: sqlite3.Connection | None = None) -> set[int]:
    own = conn is None
    conn = conn or get_conn(readonly=True)
    try:
        return {int(row[0]) for row in conn.execute("SELECT app_id FROM apps").fetchall()}
    finally:
        if own:
            conn.close()


def get_app_ids_after(cursor: int, limit: int) -> list[int]:
    conn = get_conn(readonly=True)
    try:
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM apps WHERE app_id > ? ORDER BY app_id LIMIT ?",
                (int(cursor), max(1, int(limit))),
            ).fetchall()
        ]
    finally:
        conn.close()


def get_apps_pending_change_sync(
    app_ids: Iterable[int], target_change_number: int, limit: int
) -> list[int]:
    requested = list(dict.fromkeys(int(app_id) for app_id in app_ids))
    if not requested:
        return []
    current: dict[int, int] = {}
    conn = get_conn(readonly=True)
    try:
        for start in range(0, len(requested), 400):
            chunk = requested[start:start + 400]
            placeholders = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT app_id, change_number FROM apps WHERE app_id IN ({placeholders})",
                chunk,
            ).fetchall():
                current[int(row["app_id"])] = int(row["change_number"])
    finally:
        conn.close()
    pending = [
        app_id
        for app_id in requested
        if current.get(app_id, -1) < int(target_change_number)
    ]
    return pending[:max(1, int(limit))]


def validate_fts(conn: sqlite3.Connection | None = None) -> bool:
    own = conn is None
    conn = conn or get_conn(readonly=False)
    try:
        try:
            conn.execute("INSERT INTO apps_fts(apps_fts) VALUES('integrity-check')")
            apps_count = conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
            fts_count = conn.execute("SELECT COUNT(*) FROM apps_fts").fetchone()[0]
            return apps_count == fts_count
        except sqlite3.DatabaseError:
            logger.warning("FTS integrity validation failed", exc_info=True)
            return False
    finally:
        if own:
            conn.close()


def _rebuild_fts_in_conn(conn: sqlite3.Connection) -> int:
    conn.execute("DELETE FROM apps_fts")
    rows = conn.execute("SELECT app_id, name FROM apps ORDER BY app_id").fetchall()
    ids = [int(row["app_id"]) for row in rows]
    localized = _fetch_localized(conn, ids)
    payload = []
    for row in rows:
        loc_text = " ".join(localized.get(int(row["app_id"]), {}).values())
        payload.append(
            (
                int(row["app_id"]),
                _normalize_fts(row["name"] or ""),
                _normalize_fts(loc_text),
            )
        )
    conn.executemany(
        "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)", payload
    )
    _set_state_in_conn(conn, "fts_version", FTS_VERSION)
    return len(payload)


def rebuild_fts() -> int:
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        count = _rebuild_fts_in_conn(conn)
        conn.commit()
        return count
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_fts() -> bool:
    conn = get_conn()
    try:
        if _state_in_conn(conn, "fts_version") == FTS_VERSION and validate_fts(conn):
            return False
        if conn.in_transaction:
            conn.rollback()
        conn.execute("BEGIN")
        _rebuild_fts_in_conn(conn)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_app_by_id(app_id: int) -> dict | None:
    conn = get_conn(readonly=True)
    try:
        row = conn.execute(
            "SELECT app_id, store_name, pics_name, name, pics_status, change_number, "
            "pics_checked_at, updated_at FROM apps WHERE app_id = ?",
            (int(app_id),),
        ).fetchone()
        if not row:
            return None
        names_rows = conn.execute(
            "SELECT lang, name FROM app_localized_names WHERE app_id = ? ORDER BY lang",
            (int(app_id),),
        ).fetchall()
        return {
            "app_id": int(row["app_id"]),
            "name": row["name"],
            "store_name": row["store_name"],
            "pics_name": row["pics_name"],
            "pics_status": row["pics_status"],
            "localized": {r["lang"]: r["name"] for r in names_rows if r["lang"] is not None},
            "change_number": int(row["change_number"]),
            "pics_checked_at": row["pics_checked_at"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def readiness() -> tuple[bool, str]:
    """Base directory readiness; PICS enrichment/cooldown never affects it."""
    try:
        conn = get_conn(readonly=True)
    except sqlite3.Error:
        return False, "database_unavailable"
    try:
        if _database_format_problem(conn) is not None:
            return False, "unsupported_format"
        if _state_in_conn(conn, "catalog_status") != "ready":
            return False, "catalog_not_ready"
        if _state_in_conn(conn, "service_ready") != "1":
            return False, "catalog_not_ready"
        apps_count = int(conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0])
        if apps_count == 0:
            return False, "catalog_empty"
        fts_count = int(conn.execute("SELECT COUNT(*) FROM apps_fts").fetchone()[0])
        if fts_count != apps_count:
            return False, "fts_incomplete"
        return True, "ready"
    except sqlite3.Error:
        logger.warning("Catalog readiness check failed", exc_info=True)
        return False, "database_unavailable"
    finally:
        conn.close()


def _fetch_localized(
    conn: sqlite3.Connection, app_ids: list[int], chunk_size: int = 400
) -> dict[int, dict[str, str]]:
    """Fetch localized names for all candidates in batched IN queries."""
    result: dict[int, dict[str, str]] = defaultdict(dict)
    for start in range(0, len(app_ids), chunk_size):
        chunk = app_ids[start : start + chunk_size]
        if not chunk:
            continue
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT app_id, lang, name
            FROM app_localized_names
            WHERE app_id IN ({placeholders})
            ORDER BY app_id, lang
            """,
            chunk,
        ).fetchall()
        for row in rows:
            if row["lang"] is not None and row["name"]:
                result[row["app_id"]].setdefault(row["lang"], row["name"])
    return dict(result)


def _fetch_name_rows(conn: sqlite3.Connection, app_ids: list[int]) -> dict[int, sqlite3.Row]:
    if not app_ids:
        return {}
    placeholders = ",".join("?" for _ in app_ids)
    return {
        row["app_id"]: row
        for row in conn.execute(
            f"SELECT app_id, name FROM apps WHERE app_id IN ({placeholders})",
            app_ids,
        ).fetchall()
    }


def _make_candidate(
    app_id: int,
    name: str | None,
    localized: Mapping[str, str],
    *,
    score: float,
    match: str,
    basis: str,
    matched_language: str | None,
) -> dict:
    return {
        "app_id": app_id,
        "name": name or "",
        "localized": dict(localized),
        "score": round(float(score), 2),
        "match": match,
        "match_basis": basis,
        "matched_language": matched_language,
    }


def _find_exact_matches_in_conn(
    conn: sqlite3.Connection, query: str, lang: str | None = None
) -> list[dict]:
    key = comparison_key(query)
    if not key:
        return []
    rows = conn.execute(
        """
        SELECT a.app_id, a.name, 'name' AS source, NULL AS lang
        FROM apps a
        WHERE a.name_key = ?
        UNION ALL
        SELECT a.app_id, a.name, 'localized' AS source, l.lang
        FROM app_localized_names l
        JOIN apps a ON a.app_id = l.app_id
        WHERE l.name_key = ?
        ORDER BY app_id
        """,
        (key, key),
    ).fetchall()
    by_app: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_app[row["app_id"]].append(row)
    if lang is not None:
        localized_langs = _fetch_localized(conn, sorted(by_app))
        by_app = {
            app_id: matches
            for app_id, matches in by_app.items()
            if lang in localized_langs.get(app_id, {})
        }
    if not by_app:
        return []
    ids = sorted(by_app)
    names = _fetch_name_rows(conn, ids)
    localized_by_id = _fetch_localized(conn, ids)
    candidates: list[dict] = []
    for app_id in ids:
        name = names.get(app_id)["name"] if app_id in names else ""
        localized = localized_by_id.get(app_id, {})
        matches = by_app[app_id]
        if any(row["source"] == "name" for row in matches):
            basis = "exact_name"
            matched_language = None
        else:
            exact_langs = [
                row["lang"]
                for row in matches
                if row["source"] == "localized" and row["lang"] is not None
            ]
            # UNION ALL can repeat a localized match only if data was somehow
            # duplicated; dict insertion order plus sorted app_ids keeps this
            # deterministic.
            basis = "exact_localized"
            matched_language = sorted(exact_langs)[0] if exact_langs else None
        candidates.append(
            _make_candidate(
                app_id,
                name,
                localized,
                score=100,
                match="exact",
                basis=basis,
                matched_language=matched_language,
            )
        )
    return candidates


def find_exact_matches(
    query: str, lang: str | None = None, conn: sqlite3.Connection | None = None
) -> list[dict]:
    """Return *all* apps whose original or localized name exactly matches."""
    own = conn is None
    conn = conn or get_conn(readonly=True)
    try:
        return _find_exact_matches_in_conn(conn, query, lang=lang)
    finally:
        if own:
            conn.close()


def _clean_query(q: str) -> str:
    return _WHITESPACE.sub(" ", _FTS_SPECIAL.sub(" ", q)).strip()


def _fts_expression(cleaned: str) -> str | None:
    terms = [term for term in cleaned.split() if len(term) >= 3]
    if not terms:
        return None
    return " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_fts(
    conn: sqlite3.Connection, expression: str, lang: str | None, limit: int
) -> list[sqlite3.Row]:
    if lang:
        return conn.execute(
            """
            SELECT a.app_id, a.name
            FROM apps_fts fts
            JOIN apps a ON a.app_id = fts.rowid
            WHERE apps_fts MATCH ?
              AND EXISTS (
                  SELECT 1 FROM app_localized_names an
                  WHERE an.app_id = a.app_id AND an.lang = ?
              )
            ORDER BY rank, a.app_id
            LIMIT ?
            """,
            (expression, lang, limit),
        ).fetchall()
    return conn.execute(
        """
        SELECT a.app_id, a.name
        FROM apps_fts fts
        JOIN apps a ON a.app_id = fts.rowid
        WHERE apps_fts MATCH ?
        ORDER BY rank, a.app_id
        LIMIT ?
        """,
        (expression, limit),
    ).fetchall()


def _search_like(
    conn: sqlite3.Connection, raw_query: str, lang: str | None, limit: int
) -> list[sqlite3.Row]:
    pattern = f"%{_escape_like(raw_query)}%"
    if lang:
        return conn.execute(
            """
            SELECT a.app_id, a.name
            FROM apps a
            WHERE (
                a.name LIKE ? ESCAPE '\\'
                OR EXISTS (
                    SELECT 1 FROM app_localized_names an
                    WHERE an.app_id = a.app_id AND an.name LIKE ? ESCAPE '\\'
                )
            )
              AND EXISTS (
                  SELECT 1 FROM app_localized_names f
                  WHERE f.app_id = a.app_id AND f.lang = ?
              )
            ORDER BY a.app_id
            LIMIT ?
            """,
            (pattern, pattern, lang, limit),
        ).fetchall()
    return conn.execute(
        """
        SELECT a.app_id, a.name
        FROM apps a
        WHERE a.name LIKE ? ESCAPE '\\'
           OR EXISTS (
               SELECT 1 FROM app_localized_names an
               WHERE an.app_id = a.app_id AND an.name LIKE ? ESCAPE '\\'
           )
        ORDER BY a.app_id
        LIMIT ?
        """,
        (pattern, pattern, limit),
    ).fetchall()


def _is_relevant(query_compact: str, query_tokens: list[str], text: str) -> bool:
    compact = comparison_key(text)
    if not compact:
        return False
    if query_compact in compact:
        return True
    tokens = set(spaced_key(text).split())
    hits = sum(
        1 for token in query_tokens if token in tokens or token in compact
    )
    # Every whitespace/punctuation-separated token of a multi-word query must
    # occur.  Requiring only two tokens used to let phrases like
    # "No Such Game" match any title containing "Such" and "Game"; a genuinely
    # stripped title/base is already handled by the exact pass before this
    # fuzzy relevance check.
    return bool(query_tokens) and hits == len(query_tokens)


def _score_text(query_compact: str, query_tokens: list[str], text: str) -> float | None:
    """Score a candidate name, keeping exact hits exclusively to the exact pass."""
    compact = comparison_key(text)
    if not compact:
        return None
    if not _is_relevant(query_compact, query_tokens, text):
        return None
    if compact == query_compact:
        # Exact lookups are indexed separately.  Treat a compact equality here
        # as a very strong fuzzy hit, never as a green exact hit.
        return 96.0
    if compact.startswith(query_compact):
        return 82.0 + 10.0 * (len(query_compact) / max(len(compact), 1))
    if query_compact in compact:
        return 68.0 + 10.0 * (len(query_compact) / max(len(compact), 1))
    spaced_tokens = set(spaced_key(text).split())
    hits = sum(
        1 for token in query_tokens if token in spaced_tokens or token in compact
    )
    if not query_tokens:
        return None
    return 30.0 + 40.0 * (hits / len(query_tokens))


def _search_fuzzy_in_conn(
    conn: sqlite3.Connection,
    query: str,
    limit: int,
    lang: str | None = None,
) -> list[dict]:
    raw = _WHITESPACE.sub(" ", (query or "").strip())
    if not raw:
        return []
    cleaned = _clean_query(_normalize_fts(raw))
    if not cleaned:
        return []
    pool = max(200, min(max(limit, 1) * 10, 1000))
    rows: list[sqlite3.Row] = []
    expression = _fts_expression(cleaned)
    if len(cleaned.replace(" ", "")) < 3 or expression is None:
        rows = _search_like(conn, raw, lang, pool)
    else:
        rows = _search_fts(conn, expression, lang, pool)
        # A trigram query can miss names with unusual separators or very short
        # trailing tokens.  A contained LIKE pass is a recall fallback only; it
        # is not used to hide database errors.
        if not rows:
            rows = _search_like(conn, raw, lang, pool)
    if not rows:
        return []

    ids = list(dict.fromkeys(row["app_id"] for row in rows))
    name_rows = _fetch_name_rows(conn, ids)
    localized_by_id = _fetch_localized(conn, ids)
    query_compact = comparison_key(raw)
    query_tokens = spaced_key(raw).split()
    candidates: list[dict] = []
    for app_id in ids:
        row = name_rows.get(app_id)
        if row is None:
            continue
        name = row["name"] or ""
        localized = localized_by_id.get(app_id, {})
        best_score: float | None = None
        best_basis = "fuzzy_name"
        best_language: str | None = None
        for text in [name, *localized.values()]:
            score = _score_text(query_compact, query_tokens, text)
            if score is not None and (best_score is None or score > best_score):
                best_score = score
        if best_score is None:
            continue
        name_score = _score_text(query_compact, query_tokens, name)
        if name_score is not None and abs(name_score - best_score) < 1e-9:
            best_basis = "fuzzy_name"
            best_language = None
        else:
            best_basis = "fuzzy_localized"
            best_language = next(
                (
                    language
                    for language, loc_name in localized.items()
                    if _score_text(query_compact, query_tokens, loc_name) is not None
                    and abs((_score_text(query_compact, query_tokens, loc_name) or 0) - best_score) < 1e-9
                ),
                None,
            )
        candidates.append(
            _make_candidate(
                app_id,
                name,
                localized,
                score=best_score,
                match="fuzzy",
                basis=best_basis,
                matched_language=best_language,
            )
        )
    candidates.sort(key=lambda item: (-item["score"], item["app_id"]))
    return candidates[:limit]


def search_fuzzy(
    query: str,
    limit: int = 20,
    lang: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    own = conn is None
    conn = conn or get_conn(readonly=True)
    try:
        return _search_fuzzy_in_conn(conn, query, limit, lang=lang)
    finally:
        if own:
            conn.close()
