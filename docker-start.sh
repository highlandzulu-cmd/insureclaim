#!/bin/bash
# Runs inside the container: database first, then the web server. Stops both cleanly.
rm -f .pgdata/postmaster.pid          # left behind if the laptop was switched off; nothing else runs in here
python manage.py ensure || { cat postgres.log; exit 1; }
trap 'kill "$web"; python manage.py stop; exit 0' TERM INT
IC_WARM=1 python -m flask --app app run --host 0.0.0.0 --port 5050 &
web=$!
wait "$web"
