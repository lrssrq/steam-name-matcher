#!/bin/sh
export PYTHONUNBUFFERED=1

if ! python -c "
from db import init_db, get_conn
init_db()
c = get_conn()
n = c.execute('SELECT COUNT(*) FROM apps').fetchone()[0]
c.close()
exit(0 if n > 0 else 1)
"; then
    echo "Database empty, running full init..."
    python -u init_db.py
fi

python -c "from db import _ensure_fts; _ensure_fts()"

python -u init_db.py --sync &

python -u scheduler_daemon.py &
exec gunicorn -w 2 -b 0.0.0.0:${PORT:-5000} --access-logfile - --error-logfile - app:app
