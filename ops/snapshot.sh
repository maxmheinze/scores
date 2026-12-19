#!/usr/bin/env bash
# On the server: consistent copy of the database and the uploads into /srv/scores/backups.
#   ops/snapshot.sh before-sc6      (any label; kept until you delete it)
# "nightly" copies (cron) are removed after 14 days, "deploy-…" copies after 30 days.
# Uploads use hard links to the previous copy: each copy only costs the files that changed.
set -euo pipefail
LABEL="${1:-manual}"
R=/srv/scores
DB=$R/data/db.sqlite3
B=$R/backups
[ -f "$DB" ] || { echo "no database yet, nothing to save"; exit 0; }
STAMP=$(date -u +%Y-%m-%d-%H%M)
OUT="$B/db-$STAMP-$LABEL.sqlite3"
python3 - "$DB" "$OUT" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
assert dst.execute("pragma quick_check").fetchone()[0] == "ok", "snapshot failed its check"
dst.close(); src.close()
PY
gzip -f "$OUT"
PREV=$(ls -1d "$B"/media-* 2>/dev/null | tail -1 || true)
rsync -rlt --delete ${PREV:+--link-dest="$PREV"} "$R/data/media/" "$B/media-$STAMP-$LABEL/"
if [ "$LABEL" = nightly ]; then
  find "$B" -maxdepth 1 -name '*-nightly*' -mtime +14 -exec rm -rf {} +
  find "$B" -maxdepth 1 -name '*-deploy-*' -mtime +30 -exec rm -rf {} +
fi
echo "snapshot $(date -u +%FT%TZ): $OUT.gz"
