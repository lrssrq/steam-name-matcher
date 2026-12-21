#!/usr/bin/env python3
"""Host wrapper for the stdlib-only SQLite backup used by the worker image."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from backup_sqlite import backup_database, main  # noqa: E402

__all__ = ["backup_database", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
