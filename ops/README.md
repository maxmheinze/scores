# Deployment

The app runs on the VPS next to Zuluru and the other sites, without touching them:

| What | Where |
|---|---|
| App user | `scores` (no password; logs in with your SSH key; may only restart its own service) |
| Code | `/srv/scores/repo.git` (pushed from the Mac) → checked out in `/srv/scores/app` |
| Database, uploads | `/srv/scores/data/db.sqlite3`, `/srv/scores/data/media/` |
| Settings, secrets | `/srv/scores/.env` (only `scores` can read it) |
| Snapshots | `/srv/scores/backups/` (nightly, kept 14 days; before every deploy, kept 30 days; manual ones stay) |
| Service | `scores` (gunicorn on `127.0.0.1:8020`), logs: `sudo journalctl -u scores -n 100` |
| Web | nginx site `/etc/nginx/sites-available/<site>`, certificate by certbot |

All commands below run **on the Mac** in `new/`, unless marked *server*.
Settings for the scripts: `ops/deploy.env` (not committed; see `deploy.env.example`).

## First time

1. **DNS:** an A record `beta.scores.spitalcup.at` → the VPS's IP address.
2. **Set up the server:** `./ops/bootstrap.sh`. Asks for your sudo password and a user name and
   password for the beta site, then gets the certificate. Safe to run again.
3. **Code:** `./ops/deploy.sh`
4. **Data:** in the local app, reset SC6's test results and set its series to "Spital Cup"
   (`upload-data.sh` warns if you forget). Then `./ops/upload-data.sh`. It copies the local
   database and logos to the server, without the Testcup and without local logins.
5. **Mail** (*server*): `sudo -u scores nano /srv/scores/.env` (fill in `EMAIL_…`), then
   `sudo systemctl restart scores` and `sudo -u scores /srv/scores/venv/bin/python /srv/scores/app/manage.py sendtestemail you@example.com`.

## Every update

`./ops/deploy.sh`: runs the tests, then the server takes a snapshot, installs packages,
migrates, restarts and checks that the site answers. Only committed code is deployed.

## Snapshots and going back

- Before and after a cup (*server*): `/srv/scores/app/ops/snapshot.sh before-sc6`
- Restore (*server*): `/srv/scores/app/ops/restore.sh /srv/scores/backups/db-….sqlite3.gz`
  (the current state is saved first).
- Older code: `git checkout <commit> && ./ops/deploy.sh --skip-tests && git checkout main`.
- Copy backups to the Mac: `scp -i ~/.ssh/id_ed25519_vps -r scores@<server>:/srv/scores/backups ~/spitalcup-backups`
- Hetzner's server backups are the second layer.

## Switching scores.spitalcup.at (done once)

*Server:* `sudo bash /srv/scores/app/ops/server/golive.sh` (after a deploy, so the script is there).
It moves Zuluru to `old.scores.spitalcup.at` (its reminder cron is turned off), serves the new
platform on `scores.spitalcup.at` without a site password, turns `beta.…` into a redirect, sets
`DJANGO_ALLOWED_HOSTS` and `OLD_SITE_URL`, and gets the certificate for `old.…`. Every changed file
is copied to `/root/golive-<time>/` first, with an `UNDO.sh` next to it.

Old Zuluru links (`/divisions/standings?division=…`, `/teams/view?team=…`, …) redirect to the new
pages through the Zuluru ids kept at the import; anything else goes to the same path on
`OLD_SITE_URL`.

Afterwards set `SITE=scores.spitalcup.at` in `ops/deploy.env`.
