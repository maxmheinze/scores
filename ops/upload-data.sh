#!/usr/bin/env bash
# Copy the local database and uploads (logos) to the server, replacing the data there:
#   ./ops/upload-data.sh [--keep-testcup]
# Meant for bringing the locally built cup + history to the server once. The server's data is
# saved as a snapshot first. Uploaded copy: without the Testcup and without local logins (sessions).
set -euo pipefail
. "$(dirname "$0")/_common.sh"
DATA_DIR="${DJANGO_DATA_DIR:-data}"
[ -f "$DATA_DIR/db.sqlite3" ] || { echo "No local database at $DATA_DIR/db.sqlite3"; exit 1; }
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

echo "Checking the local data…"
DJANGO_DATA_DIR="$DATA_DIR" .venv/bin/python manage.py shell -v0 -c "
from cup.models import Game, Tournament
from cup.services.demo import DEMO_NAME
for t in Tournament.objects.filter(legacy_id__isnull=True).exclude(name=DEMO_NAME):
    n = Game.objects.filter(tournament=t).exclude(status=Game.SCHEDULED).count()
    if n and t.date.isoformat() > '$(date +%F)':
        print(f'WARNING: {t.name} ({t.date}) already has {n} started or finished games. Simulated? Use \"Reset results\" first.')
    if t.series in ('', 'Demo'):
        print(f'WARNING: {t.name} has series \"{t.series}\": set it under Basics (e.g. Spital Cup) for the all-time table.')
" > "$TMP/check.txt"
if [ -s "$TMP/check.txt" ]; then
  cat "$TMP/check.txt"
  read -rp "Upload anyway? [y/N] " ok; [ "$ok" = y ] || exit 1
fi

N=$(remote "test -f /srv/scores/data/db.sqlite3 && sqlite3 /srv/scores/data/db.sqlite3 'select count(*) from cup_tournament' 2>/dev/null || echo 0")
if [ "$N" != "0" ]; then
  echo "The server already has data ($N tournaments). It will be replaced (a snapshot is kept)."
  read -rp "Type 'replace' to continue: " ok; [ "$ok" = replace ] || exit 1
fi

echo "Preparing the copy…"
mkdir -p "$TMP/data"
python3 - "$DATA_DIR/db.sqlite3" "$TMP/data/db.sqlite3" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
PY
KEEP="${1:-}"
DJANGO_DATA_DIR="$TMP/data" .venv/bin/python manage.py shell -v0 -c "
from django.contrib.sessions.models import Session
from cup.models import Tournament
from cup.services.demo import DEMO_NAME
Session.objects.all().delete()
if '$KEEP' != '--keep-testcup':
    Tournament.objects.filter(name=DEMO_NAME).delete()
"
python3 -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('pragma wal_checkpoint(truncate)'); c.execute('pragma journal_mode=delete'); c.close()" "$TMP/data/db.sqlite3"
tar -C "$DATA_DIR" -czf "$TMP/media.tgz" media

echo "Uploading…"
scp -q "${SSH_OPTS[@]}" "$TMP/data/db.sqlite3" "$TMP/media.tgz" "$DEPLOY_HOST:/srv/scores/incoming/"
remote 'set -euo pipefail
R=/srv/scores; cd $R/app
ops/snapshot.sh before-upload
rm -rf $R/incoming/media && tar -xzf $R/incoming/media.tgz -C $R/incoming
sudo systemctl stop scores
rm -f $R/data/db.sqlite3-wal $R/data/db.sqlite3-shm
mv $R/incoming/db.sqlite3 $R/data/db.sqlite3 && chmod 640 $R/data/db.sqlite3
rsync -rlt --delete --chmod=D2750,F640 $R/incoming/media/ $R/data/media/
rm -rf $R/incoming/media $R/incoming/media.tgz
$R/venv/bin/python manage.py migrate --noinput
sudo systemctl start scores
echo "Data uploaded."'
