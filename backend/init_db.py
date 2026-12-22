"""Non-interactive catalog maintenance CLI.

Normal deployments never call this: worker.py owns initialization, backfill,
reconciliation and scheduled updates.  For one-off maintenance, stop the worker
first so only one writer touches the SQLite volume.

Usage:
    python init_db.py                 # initialize or resume missing apps
    python init_db.py --sync          # alias for the same non-interactive fill
    python init_db.py --reconcile     # resume/run a full name reconciliation
    python init_db.py --changes       # apply one PICS change window
"""
from __future__ import annotations

import gevent.monkey

gevent.monkey.patch_all()

import argparse
import json
import logging
import sys

import config
import db
import scheduler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Steam catalog maintenance CLI")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--sync",
        action="store_true",
        help="Fill missing app IDs (default behavior; resumes saved progress)",
    )
    group.add_argument(
        "--reconcile",
        action="store_true",
        help="Re-fetch existing apps to repair stale names, resuming from cursor",
    )
    group.add_argument(
        "--changes",
        action="store_true",
        help="Apply one PICS change window without advancing past failures",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "With --reconcile, start a new strict FORCE pass "
            "(does not skip parked IDs or recent completion)"
        ),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    db.init_db()
    db.ensure_fts()
    try:
        if args.reconcile:
            result = scheduler.reconcile_catalog(
                mode=(
                    scheduler.ReconcileMode.FORCE
                    if args.force
                    else scheduler.ReconcileMode.ROUTINE
                )
            )
        elif args.changes:
            result = scheduler.check_changelist()
        else:
            result = scheduler.initialize_catalog()
    except Exception as exc:  # explicit non-zero exit and a clear report
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
