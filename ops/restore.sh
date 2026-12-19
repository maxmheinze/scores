#!/usr/bin/env bash
# On the server: put a database snapshot back (the current state is saved first).
#   ls /srv/scores/backups
#   /srv/scores/app/ops/restore.sh /srv/scores/backups/db-2027-01-06-0700-before-sc6.sqlite3.gz
# Uploads (logos) are not touched; copy a media-… folder back by hand if ever needed.
set -euo pipefail
SNAP="${1:?which snapshot? see: ls /srv/scores/backups}"
R=/srv/scores
[ -f "$SNAP" ] || { echo "not found: $SNAP"; exit 1; }
cd "$R/app"
ops/snapshot.sh before-restore
sudo systemctl stop scores
gunzip -c "$SNAP" > "$R/data/db.sqlite3.restore"
rm -f "$R/data/db.sqlite3-wal" "$R/data/db.sqlite3-shm"
mv "$R/data/db.sqlite3.restore" "$R/data/db.sqlite3"
chmod 600 "$R/data/db.sqlite3"
"$R/venv/bin/python" manage.py migrate --noinput    # in case the snapshot is from older code
sudo systemctl start scores
echo "restored $SNAP"
