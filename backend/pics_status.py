"""Read-only worker/PICS status command: python -m pics_status."""
from __future__ import annotations

import json
import sys
import time

import config
import db


def collect_status(now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    ready, reason = db.readiness()
    catalog_status = db.get_state("catalog_status") or "missing"
    try:
        cooldown_until = float(db.get_state("pics_cooldown_until") or 0)
    except ValueError:
        cooldown_until = 0.0
    try:
        last_ratio = float(db.get_state("pics_last_valid_ratio") or 0)
    except ValueError:
        last_ratio = 0.0
    counts = db.get_pics_counts()
    total = sum(counts.values())
    processed = counts["complete"] + counts["unavailable"]
    return {
        "catalog_status": "READY" if ready else catalog_status.upper(),
        "catalog_apps": db.count_apps(),
        "search_ready": ready,
        "readiness_reason": reason,
        "pics_counts": counts,
        "pics_total": total,
        "pics_progress": (processed / total * 100.0) if total else 0.0,
        "pics_status": db.get_state("pics_status") or "pending",
        "guard_state": db.get_state("pics_guard_state") or "NORMAL",
        "target_rate": config.PICS_APPIDS_PER_MINUTE,
        "last_valid_ratio": last_ratio,
        "cooldown_remaining": max(0.0, cooldown_until - now),
        "cooldown_count": int(db.get_state("pics_cooldown_count") or 0),
        "change_number": db.get_state("change_number") or "",
        "pending_products": db.count_pending_products(),
    }


def format_status(status: dict) -> str:
    counts = status["pics_counts"]
    lines = [
        "Steam Name Matcher",
        "----------------------------------------",
        f"Catalog status       {status['catalog_status']}",
        f"Catalog applications {status['catalog_apps']}",
        f"Search ready         {'YES' if status['search_ready'] else 'NO'}",
        "",
        "PICS enrichment",
        "----------------------------------------",
        f"Complete             {counts.get('complete', 0)}",
        f"Unavailable          {counts.get('unavailable', 0)}",
        f"Pending              {counts.get('pending', 0)}",
        f"Retry                {counts.get('retry', 0)}",
        f"Progress             {status['pics_progress']:.2f}%",
        "",
        "PICS protection",
        "----------------------------------------",
        f"State                {status['guard_state']}",
        f"Target rate          {status['target_rate']} apps/min",
        f"Last valid ratio     {status['last_valid_ratio'] * 100:.2f}%",
        f"Cooldown remaining   {int(status['cooldown_remaining'])} seconds",
        f"Cooldown count       {status['cooldown_count']}",
        "",
        "Synchronization",
        "----------------------------------------",
        f"Change number        {status['change_number'] or '-'}",
        f"Pending products     {status['pending_products']}",
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    try:
        db.init_db()
        status = collect_status()
    except db.DatabaseFormatError as exc:
        print(f"Unsupported catalog database format: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Status unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if argv and "--json" in argv:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(format_status(status))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
