import sqlite3
import re
import logging
import config

logger = logging.getLogger(__name__)

_FTS_SPECIAL = re.compile(r'["*+\-():^]')
_ALPHA_NUM = re.compile(r'(?<=[a-zA-Z])(?=\d)|(?<=\d)(?=[a-zA-Z])')
_CAMEL = re.compile(r'(?<=[a-z])(?=[A-Z])')
_STRIP_SYMBOLS = re.compile(r'[^a-zA-Z0-9一-鿿\s]')


def _normalize_fts(text):
    """统一索引和查询的文本格式：去符号、字母-数字分拆、驼峰分拆"""
    text = _STRIP_SYMBOLS.sub(' ', text)
    text = _CAMEL.sub(' ', text)
    text = _ALPHA_NUM.sub(' ', text)
    return text


def get_conn():
    conn = sqlite3.connect(config.DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


_FTS_VERSION = "2"

def _ensure_fts():
    """检测 FTS 格式版本，过期则自动重建"""
    ver = get_state("fts_version")
    if ver == _FTS_VERSION:
        return
    print(f"FTS version changed ({ver} -> {_FTS_VERSION}), rebuilding index...")
    init_db()
    rebuild_fts()
    set_state("fts_version", _FTS_VERSION)


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS apps (
            app_id      INTEGER PRIMARY KEY,
            name        TEXT,
            change_number INTEGER DEFAULT 0,
            updated_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS app_localized_names (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id      INTEGER NOT NULL,
            lang        TEXT,
            name        TEXT,
            FOREIGN KEY (app_id) REFERENCES apps(app_id)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS apps_fts USING fts5(
            name,
            localized_names,
            tokenize='trigram'
        );

        CREATE TABLE IF NOT EXISTS state (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
    """)
    conn.commit()
    conn.close()


def insert_app(app_id, name, names_dict, change_number=0):
    conn = get_conn()
    conn.execute("""
        INSERT INTO apps (app_id, name, change_number, updated_at)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(app_id) DO UPDATE SET
            name = excluded.name,
            change_number = excluded.change_number,
            updated_at = datetime('now')
    """, (app_id, name, change_number))

    conn.execute("DELETE FROM app_localized_names WHERE app_id = ?", (app_id,))

    localized_texts = []
    for lang, loc_name in (names_dict or {}).items():
        if loc_name:
            conn.execute(
                "INSERT INTO app_localized_names (app_id, lang, name) VALUES (?, ?, ?)",
                (app_id, lang, loc_name)
            )
            localized_texts.append(loc_name)

    localized_concat = " ".join(localized_texts)

    conn.execute("DELETE FROM apps_fts WHERE rowid = ?", (app_id,))
    conn.execute(
        "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)",
        (app_id, _normalize_fts(name), _normalize_fts(localized_concat))
    )

    conn.commit()
    conn.close()


def search(query, lang=None, limit=20):
    if not query or not query.strip():
        return []

    cleaned = _clean_query(_normalize_fts(query))
    if not cleaned:
        return []

    conn = get_conn()
    try:
        if len(cleaned) < 3:
            rows = _search_like(conn, cleaned, lang, limit)
        else:
            rows = _search_fts(conn, cleaned, lang, max(limit, 200))

        results = []
        for row in rows:
            names_rows = conn.execute(
                "SELECT lang, name FROM app_localized_names WHERE app_id = ?",
                (row["app_id"],)
            ).fetchall()
            localized = {r["lang"]: r["name"] for r in names_rows}
            results.append({
                "app_id": row["app_id"],
                "name": row["name"],
                "localized": localized,
            })

        # 精确/前缀匹配加权，确保词条精确命中排在前面
        q_lower = query.strip().lower()
        for r in results:
            name_lower = r["name"].lower()
            if name_lower == q_lower:
                r["_boost"] = 100
            elif name_lower.startswith(q_lower):
                r["_boost"] = 50
            elif any(ln.lower() == q_lower for ln in r["localized"].values()):
                r["_boost"] = 90
            else:
                r["_boost"] = 0

        # 过滤无关噪声
        orig_words = query.strip().lower().split()
        if len(orig_words) >= 2:
            results = [
                r for r in results
                if _orig_word_hits(orig_words, r["name"], r["localized"]) >= 2
            ]
        elif len(orig_words) == 1:
            norm_parts = cleaned.lower().split()
            if len(norm_parts) >= 3:
                q_compact = orig_words[0]  # "NBA2K26" — 无空格原文
                results = [
                    r for r in results
                    if _norm_part_hits(norm_parts, r["name"], r["localized"]) >= 2
                    and _compact_substring(q_compact, r["name"], r["localized"])
                ]

        results.sort(key=lambda r: r["_boost"], reverse=True)
        for r in results:
            del r["_boost"]

        return results[:limit]
    except sqlite3.OperationalError:
        logger.warning("FTS5 search failed for query=%r", query, exc_info=True)
        return []
    finally:
        conn.close()


def _search_fts(conn, query, lang, limit):
    if lang:
        return conn.execute("""
            SELECT a.app_id, a.name, a.updated_at
            FROM apps_fts fts
            JOIN apps a ON a.app_id = fts.rowid
            JOIN app_localized_names an ON a.app_id = an.app_id AND an.lang = ?
            WHERE apps_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (lang, query, limit)).fetchall()
    else:
        return conn.execute("""
            SELECT a.app_id, a.name, a.updated_at
            FROM apps_fts fts
            JOIN apps a ON a.app_id = fts.rowid
            WHERE apps_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (query, limit)).fetchall()


def _search_like(conn, query, lang, limit):
    pattern = f"%{query}%"
    if lang:
        return conn.execute("""
            SELECT DISTINCT a.app_id, a.name, a.updated_at
            FROM apps a
            JOIN app_localized_names an ON a.app_id = an.app_id AND an.lang = ?
            LEFT JOIN app_localized_names an2 ON a.app_id = an2.app_id
            WHERE a.name LIKE ? OR an2.name LIKE ?
            ORDER BY a.app_id
            LIMIT ?
        """, (lang, pattern, pattern, limit)).fetchall()
    else:
        return conn.execute("""
            SELECT DISTINCT a.app_id, a.name, a.updated_at
            FROM apps a
            LEFT JOIN app_localized_names an ON a.app_id = an.app_id
            WHERE a.name LIKE ? OR an.name LIKE ?
            ORDER BY a.app_id
            LIMIT ?
        """, (pattern, pattern, limit)).fetchall()


def get_app_by_id(app_id):
    conn = get_conn()
    row = conn.execute(
        "SELECT app_id, name, change_number, updated_at FROM apps WHERE app_id = ?",
        (app_id,)
    ).fetchone()
    if not row:
        conn.close()
        return None

    names_rows = conn.execute(
        "SELECT lang, name FROM app_localized_names WHERE app_id = ?",
        (app_id,)
    ).fetchall()
    conn.close()

    return {
        "app_id": row["app_id"],
        "name": row["name"],
        "change_number": row["change_number"],
        "updated_at": row["updated_at"],
        "localized": {r["lang"]: r["name"] for r in names_rows},
    }


def rebuild_fts():
    conn = get_conn()
    conn.execute("DELETE FROM apps_fts")
    rows = conn.execute("SELECT app_id, name FROM apps").fetchall()
    count = 0
    for row in rows:
        names_rows = conn.execute(
            "SELECT name FROM app_localized_names WHERE app_id = ?", (row["app_id"],)
        ).fetchall()
        localized = " ".join(r["name"] for r in names_rows if r["name"])
        conn.execute(
            "INSERT INTO apps_fts(rowid, name, localized_names) VALUES (?, ?, ?)",
            (row["app_id"], _normalize_fts(row["name"]), _normalize_fts(localized))
        )
        count += 1
    conn.commit()
    conn.close()
    logger.info("FTS rebuilt for %d apps", count)
    print(f"FTS rebuilt for {count} apps")


def get_state(key):
    conn = get_conn()
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else None


def set_state(key, value):
    conn = get_conn()
    conn.execute("""
        INSERT INTO state (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (key, str(value)))
    conn.commit()
    conn.close()


def _orig_word_hits(orig_words, name, localized):
    """原始查询词作为完整子串在结果中的命中数"""
    text = (name + " " + " ".join(localized.values())).lower()
    return sum(1 for w in orig_words if w.lower() in text)


def _norm_part_hits(norm_parts, name, localized):
    """归一化后的子词在结果中的命中数"""
    text = (name + " " + " ".join(localized.values())).lower()
    return sum(1 for p in norm_parts if p in text)


def _compact_substring(word, name, localized):
    """无空格原文是否是结果名（去分隔符）的子串"""
    compact_q = word.lower()
    def compact(s):
        return _normalize_fts(s).lower().replace(" ", "")
    texts = [compact(n) for n in [name] + list(localized.values())]
    return any(compact_q in t for t in texts)


def _clean_query(q):
    return _FTS_SPECIAL.sub(' ', q).strip()
