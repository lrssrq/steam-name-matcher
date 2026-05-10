#!/bin/sh

export USE_PROXY=false

if ! python -c "
from db import init_db, get_conn
init_db()
c = get_conn()
n = c.execute('SELECT COUNT(*) FROM apps').fetchone()[0]
c.close()
exit(0 if n > 0 else 1)
"; then
    echo "Database empty, running full init..."
    python init_db.py
fi

python scheduler_daemon.py &
exec gunicorn -w 2 -b 0.0.0.0:${PORT:-5000} app:app
