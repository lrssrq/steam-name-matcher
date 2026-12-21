#!/bin/sh
# API-only entrypoint. It deliberately does not initialize, migrate, backfill,
# or start a scheduler. The dedicated worker service owns all catalog writes.
set -eu
export PYTHONUNBUFFERED=1
exec gunicorn \
  -w "${GUNICORN_WORKERS:-2}" \
  -b "0.0.0.0:${PORT:-5000}" \
  --access-logfile - \
  --error-logfile - \
  --timeout "${GUNICORN_TIMEOUT:-60}" \
  app:app
