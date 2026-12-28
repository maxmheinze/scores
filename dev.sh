#!/usr/bin/env bash
# Start the platform locally for testing: ./dev.sh
# First run: creates the Python environment, the database, imports the Zuluru dump
# (if found next to this folder) and creates the demo tournament "Testcup".
set -euo pipefail
cd "$(dirname "$0")"
export DJANGO_DEBUG="${DJANGO_DEBUG:-1}"

PY=$(command -v python3.12 || command -v python3)
if [ ! -d .venv ]; then
  echo "Creating Python environment…"
  "$PY" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q --only-binary=bcrypt -r requirements-dev.txt
fi

.venv/bin/python manage.py migrate -v0

DUMP="${ZULURU_DUMP:-../export/zuluru-db.sql}"
LOGOS="${ZULURU_LOGOS:-../zuluru/webroot/img/logos}"
if [ "$(.venv/bin/python manage.py shell -c 'from cup.models import Tournament; print(Tournament.objects.filter(legacy_id__isnull=False).count())' 2>/dev/null | tail -1)" = "0" ] && [ -f "$DUMP" ]; then
  echo "Importing Zuluru data from $DUMP…"
  .venv/bin/python manage.py import_zuluru "$DUMP" --logos "$LOGOS"
fi
if [ "$(.venv/bin/python manage.py shell -c 'from cup.models import Tournament; print(Tournament.objects.filter(name="Testcup").exists())' 2>/dev/null | tail -1)" != "True" ]; then
  .venv/bin/python manage.py seed_demo
fi

IP=$(ipconfig getifaddr en0 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}' || true)
echo
echo "  On this computer:  http://localhost:8000"
[ -n "$IP" ] && echo "  On your phone (same Wi-Fi):  http://$IP:8000"
echo "  Stop with Ctrl+C"
echo
exec .venv/bin/python manage.py runserver 0.0.0.0:8000
