#!/usr/bin/env python3
"""Consistent online SQLite backup with an integrity and row-count report.

Uses SQLite's backup API (safe with WAL and a live writer). It writes a .partial
file first, runs PRAGMA integrity_check on the copy, and only then renames it
into place. It never overwrites an existing backup.

Inside the worker image (stdlib only):
    docker compose exec -T worker python backup_sqlite.py \
        --source /data/steam_names.db --output /data/backups/steam_names-backup.db

From the repository host, use the thin wrapper deploy/backup.py against a
server-side path, or run the same command above and `docker compose cp` the
completed file out of the volume.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path


def _as_uri(path: Path, readonly: bool = False) -> str:
    uri = path.resolve().as_uri()
    return f"{uri}?mode=ro" if readonly else uri


def backup_database(source: str | Path, output: str | Path) -> dict:
    source_path = Path(source).expanduser().resolve()
    output_path = Path(output).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"source database does not exist: {source_path}")
    if source_path == output_path:
        raise ValueError("source and output must be different files")
    if output_path.exists():
        raise FileExistsError(f"refusing to overwrite existing backup: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial = output_path.with_name(output_path.name + ".partial")
    if partial.exists():
        raise FileExistsError(f"partial backup already exists: {partial}")

    source_conn = sqlite3.connect(_as_uri(source_path, readonly=True), uri=True, timeout=30)
    dest_conn = sqlite3.connect(str(partial))
    try:
        source_conn.backup(dest_conn)
        dest_conn.commit()
        integrity = dest_conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"backup integrity_check failed: {integrity}")
        apps = dest_conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
        localized = dest_conn.execute(
            "SELECT COUNT(*) FROM app_localized_names"
        ).fetchone()[0]
        state_rows = dest_conn.execute("SELECT key, value FROM state").fetchall()
        keys = (
            "schema_version",
            "fts_version",
            "change_number",
            "init_progress",
            "reconcile_last_completed_at",
        )
        state = {key: value for key, value in state_rows if key in keys}
        dest_conn.close()
        dest_conn = None
        os.replace(partial, output_path)
        report = {
            "status": "ok",
            "source": str(source_path),
            "backup": str(output_path),
            "integrity_check": integrity,
            "apps": apps,
            "localized_names": localized,
            "state": state,
            "bytes": output_path.stat().st_size,
        }
        return report
    except Exception:
        try:
            if dest_conn is not None:
                dest_conn.close()
        finally:
            if partial.exists():
                partial.unlink()
        raise
    finally:
        source_conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default=os.environ.get("DATABASE", "/data/steam_names.db"),
        help="live SQLite database path (default: $DATABASE or /data/steam_names.db)",
    )
    parser.add_argument("--output", required=True, help="new backup file to create")
    args = parser.parse_args(argv)
    try:
        report = backup_database(args.source, args.output)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
