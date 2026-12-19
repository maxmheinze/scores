#!/usr/bin/env bash
# On the server, started by ops/deploy.sh after the new code is checked out.
# Snapshot → packages → database migrations → static files → checks → restart → health check.
set -euo pipefail
R=/srv/scores
REV="${1:?revision}"
cd "$R/app"
ln -sfn "$R/.env" "$R/app/.env"     # settings.py reads .env next to manage.py
PY=$R/venv/bin/python

"$R/venv/bin/pip" install -q --upgrade pip
"$R/venv/bin/pip" install -q --only-binary=bcrypt -r requirements.lock
ops/snapshot.sh "deploy-${REV:0:8}"
$PY manage.py migrate --noinput
$PY manage.py collectstatic --noinput -v0
$PY manage.py check --deploy --fail-level WARNING
chmod 640 "$R"/data/db.sqlite3* 2>/dev/null || true

sudo systemctl restart scores
SITE=$(grep '^DJANGO_ALLOWED_HOSTS=' "$R/.env" | cut -d= -f2 | cut -d, -f1)
for _ in $(seq 1 20); do
  if curl -fs -o /dev/null -H "Host: $SITE" -H "X-Forwarded-Proto: https" http://127.0.0.1:8020/; then
    echo "$(date -u +%FT%TZ) $REV" >> "$R/deploys.log"
    echo "running: https://$SITE"
    exit 0
  fi
  sleep 1
done
echo "!! The app does not answer. See: sudo journalctl -u scores -n 50"
exit 1
