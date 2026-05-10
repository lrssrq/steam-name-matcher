#!/bin/sh
python scheduler_daemon.py &
exec gunicorn -w 2 -b 0.0.0.0:${PORT:-5000} app:app
