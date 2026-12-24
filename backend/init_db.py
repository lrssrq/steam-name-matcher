"""Maintenance CLI for the base catalog and PICS status."""
from __future__ import annotations

import gevent.monkey

gevent.monkey.patch_all()

import argparse
import json
import logging
import sys

import catalog
import config
import db
import pics_status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Steam catalog maintenance CLI")
    parser.add_argument(
        "--status", action="store_true", help="Print read-only catalog/PICS status"
    )
    parser.add_argument("--json", action="store_true", help="JSON output for --status")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh the GetAppList base catalog (requires base catalog already ready)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        db.init_db()
        if args.status:
            status = pics_status.collect_status()
            print(
                json.dumps(status, ensure_ascii=False, indent=2)
                if args.json
                else pics_status.format_status(status)
            )
            return 0
        if args.refresh:
            result = catalog.refresh_base_catalog()
        else:
            result = catalog.ensure_base_catalog()
    except db.DatabaseFormatError as exc:
        print(f"Unsupported catalog database format: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
