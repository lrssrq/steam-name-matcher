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

SCHEMA_VERSION = "1"
FTS_VERSION = "1"
# Independent from the historical schema_version numbering.  A pre-release
# database may also have called itself "version 1"; only this marker identifies
# the current catalog format.
DATABASE_FORMAT = "steam-namer-matcher-catalog-v1"
# SQLite file-header application id ("SNM1") so a wrong volume mount is rejected
# even before looking at any table.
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
        app_id        INTEGER PRIMARY KEY,
        name          TEXT,
        name_key      TEXT,
        change_number INTEGER DEFAULT 0,
        updated_at    TEXT DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_localized_names (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        app_id   INTEGER NOT NULL,
        lang     TEXT,
        name     TEXT,
        name_key TEXT,
        FOREIGN KEY (app_id) REFERENCES apps(app_id)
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
        value TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_products (
        app_id          INTEGER PRIMARY KEY,
        change_number   INTEGER,
        attempts        INTEGER NOT NULL DEFAULT 1,
        first_seen      TEXT NOT NULL DEFAULT (datetime('now')),
        last_attempt    TEXT NOT NULL DEFAULT (datetime('now')),
        next_attempt_at INTEGER NOT NULL DEFAULT 0,
        last_error      TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_app_localized_names_app_id ON app_localized_names(app_id)",
    "CREATE INDEX IF NOT EXISTS idx_apps_name_key ON apps(name_key)",
    "CREATE INDEX IF NOT EXISTS idx_app_localized_names_name_key ON app_localized_names(name_key)",
)


def _normalize_fts(text: str) -> str:
    """Normalize text for the trigram FTS index."""
    text = _STRIP_SYMBOLS.sub(" ", text or "")
    text = _CAMEL.sub(" ", text)
    text = _ALPHA_NUM.sub(" ", text)
    return text


def comparison_key(text: str | None) -> str:
    """Compact, case-insensitive key used for full-name exact comparisons."""
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in normalized if ch.isalnum())


def spaced_key(text: str | None) -> str:
    """Case-folded, punctuation-separated key used for fuzzy scoring."""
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


def _delete_pending_ids_in_conn(
    conn: sqlite3.Connection, app_ids: Iterable[int]
) -> int:
    ids = sorted({int(app_id) for app_id in app_ids})
    removed = 0
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        placeholders = ",".join("?" for _ in chunk)
        cursor = conn.execute(
            f"DELETE FROM pending_products WHERE app_id IN ({placeholders})",
            chunk,
        )
        if cursor.rowcount and cursor.rowcount > 0:
            removed += cursor.rowcount
    return removed


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        ).fetchall()
    }


def _database_format_problem(conn: sqlite3.Connection) -> str | None:
    """Return a reason string if this is not the current catalog format."""
    application_id = conn.execute("PRAGMA application_id").fetchone()[0]
    if application_id != DATABASE_APPLICATION_ID:
        return f"application_id={application_id}"
    required_tables = {
        "apps",
        "app_localized_names",
        "apps_fts",
        "state",
        "pending_products",
    }
    missing = sorted(required_tables - _table_names(conn))
    if missing:
        return f"missing tables={','.join(missing)}"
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
    """Create the current format on an empty file or validate an existing one.

    No ALTER TABLE/backfill/auto-migration is performed.  An existing file with
    a different format is rejected untouched so a wrong volume mount cannot
    damage an old catalog.  Only the dedicated worker/maintenance CLI call this.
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
                # A non-empty file with no tables may be another application's
                # empty SQLite database.  Only a neutral header (no application
                # id or user version) is allowed to become our fresh catalog.
                application_id = conn.execute("PRAGMA application_id").fetchone()[0]
                user_version = conn.execute("PRAGMA user_version").fetchone()[0]
                if application_id != 0 or user_version != 0:
                    problem = (
                        "no catalog tables with foreign header "
                        f"application_id={application_id}, user_version={user_version}"
                    )
                    has_tables = True  # route through the common rejection below
        except sqlite3.DatabaseError as exc:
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
            conn.execute("BEGIN")
            _create_schema(conn)
            conn.commit()
            return

        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("BEGIN")
        _create_schema(conn)
        _set_state_in_conn(conn, "database_format", DATABASE_FORMAT)
        _set_state_in_conn(conn, "schema_version", SCHEMA_VERSION)
        _set_state_in_conn(conn, "fts_version", FTS_VERSION)
        conn.execute(f"PRAGMA application_id = {DATABASE_APPLICATION_ID}")
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def _localized_rows(conn: sqlite3.Connection, app_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT lang, name FROM app_localized_names WHERE app_id = ? ORDER BY id",
        (app_id,),
    ).fetchall()


def _replace_app_in_conn(
    conn: sqlite3.Connection,
    app_id: int,
    name: str | None,
    names_dict: Mapping[str, str] | None,
    change_number: int | None = None,
    *,
    only_if_changed: bool = False,
) -> bool:
    name = name or ""
    clean_names = {
        str(lang): str(loc_name)
        for lang, loc_name in (names_dict or {}).items()
        if loc_name
    }
    existing = conn.execute(
        "SELECT name, change_number FROM apps WHERE app_id = ?", (app_id,)
    ).fetchone()
    existing_names = {
        row["lang"]: row["name"] for row in _localized_rows(conn, app_id)
    }
    if only_if_changed and existing and (existing["name"] or "") == name and existing_names == clean_names:
        return False

    if existing is None:
        conn.execute(
            """
            INSERT INTO apps (app_id, name, name_key, change_number, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (app_id, name, comparison_key(name) or None, change_number or 0),
        )
    else:
        if change_number is None:
            conn.execute(
                """
                UPDATE apps
                SET name = ?, name_key = ?, updated_at = datetime('now')
                WHERE app_id = ?
                """,
                (name, comparison_key(name) or None, app_id),
            )
        else:
            conn.execute(
                """
                UPDATE apps
                SET name = ?, name_key = ?, change_number = ?,
                    updated_at = datetime('now')
                WHERE app_id = ?
                """,
                (name, comparison_key(name) or None, change_number, app_id),
            )

    conn.execute("DELETE FROM app_localized_names WHERE app_id = ?", (app_id,))
    localized_texts: list[str] = []
    for lang, loc_name in clean_names.items():
        conn.execute(
            """
            INSERT INTO app_localized_names (app_id, lang, name, name_key)
            VALUES (?, ?, ?, ?)
            """,
            (app_id, lang, loc_name, comparison_key(loc_name) or None),
        )
        localized_texts.append(loc_name)

    conn.execute("DELETE FROM apps_fts WHERE rowid = ?", (app_id,))
    conn.execute(
        "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)",
        (app_id, _normalize_fts(name), _normalize_fts(" ".join(localized_texts))),
    )
    return True


def insert_app(
    app_id: int,
    name: str | None,
    names_dict: Mapping[str, str] | None,
    change_number: int | None = 0,
    *,
    only_if_changed: bool = False,
) -> bool:
    """Insert or replace one app and its FTS row, committing immediately."""
    conn = get_conn()
    try:
        changed = _replace_app_in_conn(
            conn,
            int(app_id),
            name,
            names_dict,
            change_number,
            only_if_changed=only_if_changed,
        )
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_apps(
    apps: Iterable[tuple[int, str, Mapping[str, str] | None]],
    change_number: int | None = None,
    *,
    only_if_changed: bool = False,
    clear_pending_ids: Iterable[int] | None = None,
) -> int:
    """Write a whole fetched chunk in one transaction.

    Returns the number of rows actually inserted/replaced.  Re-running a failed
    chunk is safe: every app is upserted by app_id and its derived rows are
    replaced, never duplicated.
    """
    conn = get_conn()
    written = 0
    try:
        conn.execute("BEGIN")
        for app_id, name, names in apps:
            if _replace_app_in_conn(
                conn,
                int(app_id),
                name,
                names,
                change_number,
                only_if_changed=only_if_changed,
            ):
                written += 1
        if clear_pending_ids is not None:
            # The pending rows must disappear in the same transaction as the
            # app rows they compensate.  A failed insert rolls both back.
            _delete_pending_ids_in_conn(conn, clear_pending_ids)
        conn.commit()
        return written
    except Exception:
        conn.rollback()
        raise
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
            ORDER BY app_id, id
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


def search(query: str, lang: str | None = None, limit: int = 20) -> list[dict]:
    """Fuzzy lookup convenience used by diagnostics and benchmarks."""
    if not query or not query.strip():
        return []
    rows = find_exact_matches(query, lang=lang)
    if rows:
        return rows[:limit]
    return search_fuzzy(query, limit=limit, lang=lang)


def get_app_by_id(app_id: int) -> dict | None:
    conn = get_conn(readonly=True)
    try:
        row = conn.execute(
            "SELECT app_id, name, change_number, updated_at FROM apps WHERE app_id = ?",
            (app_id,),
        ).fetchone()
        if not row:
            return None
        names_rows = conn.execute(
            "SELECT lang, name FROM app_localized_names WHERE app_id = ? ORDER BY id",
            (app_id,),
        ).fetchall()
        return {
            "app_id": row["app_id"],
            "name": row["name"],
            "change_number": row["change_number"],
            "updated_at": row["updated_at"],
            "localized": {
                r["lang"]: r["name"] for r in names_rows if r["lang"] is not None
            },
        }
    finally:
        conn.close()


def _rebuild_fts_in_conn(conn: sqlite3.Connection) -> int:
    conn.execute("DELETE FROM apps_fts")
    rows = conn.execute(
        "SELECT app_id, name FROM apps ORDER BY app_id"
    ).fetchall()
    ids = [row["app_id"] for row in rows]
    localized = _fetch_localized(conn, ids)
    payload = []
    for row in rows:
        loc_text = " ".join(localized.get(row["app_id"], {}).values())
        payload.append(
            (row["app_id"], _normalize_fts(row["name"] or ""), _normalize_fts(loc_text))
        )
    conn.executemany(
        "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)", payload
    )
    _set_state_in_conn(conn, "fts_version", FTS_VERSION)
    return len(payload)


def rebuild_fts() -> int:
    conn = get_conn()
    try:
        count = _rebuild_fts_in_conn(conn)
        conn.commit()
        logger.info("FTS rebuilt for %d apps", count)
        return count
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def validate_fts(conn: sqlite3.Connection | None = None) -> bool:
    own = conn is None
    # FTS5's integrity-check command opens a write transaction even though it
    # only verifies shadow tables, so this maintenance check needs the worker's
    # writable connection rather than the API's read-only connection.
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


def ensure_fts() -> bool:
    """Rebuild only when the format version differs or validation fails."""
    conn = get_conn()
    try:
        version = _state_in_conn(conn, "fts_version")
        if version == FTS_VERSION and validate_fts(conn):
            return False
        logger.info("Rebuilding FTS index (stored version=%r, expected=%r)", version, FTS_VERSION)
        _rebuild_fts_in_conn(conn)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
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
    """Commit several state keys in one SQLite transaction.

    Task creation/completion and sync success updates must never leave a
    half-written mode, cursor or change number after a crash.
    """
    if not values:
        return
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        for key, value in values.items():
            _set_state_in_conn(conn, key, value)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def count_apps() -> int:
    conn = get_conn(readonly=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
    finally:
        conn.close()


def get_all_app_ids(conn: sqlite3.Connection | None = None) -> set[int]:
    own = conn is None
    conn = conn or get_conn(readonly=True)
    try:
        return {row[0] for row in conn.execute("SELECT app_id FROM apps")}
    finally:
        if own:
            conn.close()


def get_app_ids_after(cursor: int, limit: int) -> list[int]:
    conn = get_conn(readonly=True)
    try:
        return [
            row[0]
            for row in conn.execute(
                "SELECT app_id FROM apps WHERE app_id > ? ORDER BY app_id LIMIT ?",
                (cursor, limit),
            ).fetchall()
        ]
    finally:
        conn.close()


def _pending_retry_delay(attempts: int) -> int:
    base = int(config.PENDING_PRODUCT_RETRY_BASE_SECONDS)
    if base <= 0:
        return 0
    exponent = max(0, attempts - 2)
    return int(min(base * (2**exponent), 6 * 3600))


def record_pending_products(
    app_ids: Iterable[int],
    *,
    change_number: int | None = None,
    error: str | None = None,
) -> dict[int, int]:
    """Durably record IDs that Steam omitted after the immediate retry budget.

    Returns the incremented attempt count for every recorded app ID.  This
    lets the sync loop distinguish a first unexplained omission (keep the old
    cursor) from a persistent one (park in the queue after a threshold so one
    bad AppID cannot block all future updates).
    """
    ids = sorted({int(app_id) for app_id in app_ids})
    if not ids:
        return {}
    conn = get_conn()
    attempts: dict[int, int] = {}
    try:
        conn.execute("BEGIN")
        for app_id in ids:
            row = conn.execute(
                "SELECT attempts FROM pending_products WHERE app_id = ?",
                (app_id,),
            ).fetchone()
            if row is None:
                updated_attempts = 1
                conn.execute(
                    """
                    INSERT INTO pending_products
                        (app_id, change_number, attempts, last_error)
                    VALUES (?, ?, 1, ?)
                    """,
                    (app_id, change_number, error),
                )
            else:
                updated_attempts = int(row["attempts"]) + 1
                next_attempt_at = int(time.time()) + _pending_retry_delay(
                    updated_attempts
                )
                conn.execute(
                    """
                    UPDATE pending_products
                    SET attempts = ?,
                        change_number = COALESCE(?, change_number),
                        last_attempt = datetime('now'),
                        next_attempt_at = ?,
                        last_error = ?
                    WHERE app_id = ?
                    """,
                    (
                        updated_attempts,
                        change_number,
                        next_attempt_at,
                        error,
                        app_id,
                    ),
                )
            attempts[app_id] = updated_attempts
        conn.commit()
        return attempts
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def clear_pending_products(app_ids: Iterable[int]) -> int:
    ids = sorted({int(app_id) for app_id in app_ids})
    if not ids:
        return 0
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        removed = _delete_pending_ids_in_conn(conn, ids)
        conn.commit()
        return removed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_pending_product_ids(limit: int = 1000) -> list[int]:
    conn = get_conn(readonly=True)
    try:
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM pending_products "
                "ORDER BY next_attempt_at, last_attempt, app_id LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        ]
    finally:
        conn.close()


def get_due_pending_product_ids(limit: int = 1000) -> list[int]:
    """Return only queue entries whose backoff has elapsed, fairest first."""
    conn = get_conn(readonly=True)
    try:
        now = int(time.time())
        return [
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM pending_products "
                "WHERE next_attempt_at <= ? "
                "ORDER BY next_attempt_at, last_attempt, app_id LIMIT ?",
                (now, max(1, int(limit))),
            ).fetchall()
        ]
    finally:
        conn.close()


def get_parked_product_ids(threshold: int) -> set[int]:
    """IDs that already reached the parking threshold in an earlier cycle."""
    conn = get_conn(readonly=True)
    try:
        return {
            int(row[0])
            for row in conn.execute(
                "SELECT app_id FROM pending_products WHERE attempts >= ?",
                (int(threshold),),
            ).fetchall()
        }
    finally:
        conn.close()


def count_pending_products() -> int:
    conn = get_conn(readonly=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM pending_products").fetchone()[0])
    finally:
        conn.close()


def readiness() -> tuple[bool, str]:
    """Return (ready, reason) without raising for a missing/uninitialized DB."""
    try:
        conn = get_conn(readonly=True)
    except sqlite3.Error:
        return False, "database_unavailable"
    try:
        if _database_format_problem(conn) is not None:
            return False, "unsupported_format"
        if _state_in_conn(conn, "service_ready") != "1":
            return False, "initializing"
        # A flag alone is not proof of a usable catalog.  An initialization
        # that received no usable Steam products must never open the site with
        # an empty search index.
        if conn.execute("SELECT 1 FROM apps LIMIT 1").fetchone() is None:
            return False, "catalog_empty"
        if conn.execute("SELECT 1 FROM apps_fts LIMIT 1").fetchone() is None:
            return False, "fts_empty"
        return True, "ready"
    except sqlite3.Error:
        logger.warning("Catalog readiness check failed", exc_info=True)
        return False, "database_unavailable"
    finally:
        conn.close()
