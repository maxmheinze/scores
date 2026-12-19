#!/usr/bin/env bash
# One-time server set-up for the Spital Cup scores app. Safe to run again: it only adds what is
# missing and never touches Zuluru, the other sites or existing data.
# Started from the Mac with ./ops/bootstrap.sh (runs this as root).
#
#   user scores (no password; deploys log in with the SSH keys of the admin user)
#   /srv/scores/repo.git   code pushed from the Mac
#   /srv/scores/app        checked-out code (+ staticfiles/)
#   /srv/scores/venv       Python packages
#   /srv/scores/data       db.sqlite3 and media/ (uploads)
#   /srv/scores/backups    snapshots
#   /srv/scores/.env       settings and secrets (only user scores can read it)
set -euo pipefail
SITE="${1:?usage: setup.sh <site, e.g. beta.scores.spitalcup.at> [admin user]}"
ADMIN="${2:-zuluru}"
HERE="$(cd "$(dirname "$0")" && pwd)"
R=/srv/scores
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

say "Packages"
MISSING=$(for p in python3-venv git rsync sqlite3; do dpkg -s "$p" >/dev/null 2>&1 || echo "$p"; done)
if [ -n "$MISSING" ]; then
  echo "installing: $MISSING (waits if automatic updates are running)"
  # no questions (needrestart would otherwise ask which services to restart, invisibly)
  apt-get update -q -o DPkg::Lock::Timeout=300 >/dev/null
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l NEEDRESTART_SUSPEND=1 \
    apt-get install -y -q -o DPkg::Lock::Timeout=300 $MISSING
else
  echo "all there"
fi

say "User and folders"
id scores >/dev/null 2>&1 || useradd --system --home-dir "$R" --shell /bin/bash scores
install -d -o scores -g scores -m 755 "$R" "$R/app"
install -d -o scores -g www-data -m 710 "$R/data"           # nginx may pass through to media/, not read the database
install -d -o scores -g www-data -m 2750 "$R/data/media"    # new uploads get group www-data (readable for nginx)
install -d -o scores -g scores -m 700 "$R/backups" "$R/incoming" "$R/.ssh"
[ -d "$R/repo.git" ] || sudo -u scores git init -q --bare -b main "$R/repo.git"
[ -x "$R/venv/bin/python" ] || sudo -u scores python3 -m venv "$R/venv"

say "SSH keys for deploys (copied from $ADMIN)"
ADMIN_HOME=$(getent passwd "$ADMIN" | cut -d: -f6)
if [ -s "$ADMIN_HOME/.ssh/authorized_keys" ]; then
  install -o scores -g scores -m 600 "$ADMIN_HOME/.ssh/authorized_keys" "$R/.ssh/authorized_keys"
else
  echo "!! $ADMIN has no SSH keys. Put your Mac's public key into $R/.ssh/authorized_keys (owner scores, mode 600)."
fi

say "Settings (.env)"
if [ ! -f "$R/.env" ]; then
  SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')
  cat > "$R/.env" <<ENV
DJANGO_SECRET_KEY=$SECRET
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=$SITE
DJANGO_DATA_DIR=$R/data
DEV_TOOLS=0
# Mail (Mailgun EU). Without EMAIL_HOST, mails only appear in the log (journalctl -u scores).
EMAIL_HOST=
EMAIL_PORT=587
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL=Spital Cup <noreply@spitalcup.at>
ENV
  chown scores:scores "$R/.env"; chmod 600 "$R/.env"
  echo "created $R/.env (new secret key, mail not set up yet)"
else
  echo "kept existing $R/.env"
fi

say "Service, sudo rule, nightly jobs"
install -m 644 "$HERE/scores.service" /etc/systemd/system/scores.service
systemctl daemon-reload
systemctl enable -q scores
visudo -cqf "$HERE/sudoers" && install -m 440 "$HERE/sudoers" /etc/sudoers.d/scores
install -m 644 "$HERE/cron" /etc/cron.d/scores

say "nginx site $SITE"
CONF=/etc/nginx/sites-available/$SITE
if [ ! -f "$CONF" ]; then
  AUTH=""
  if [[ "$SITE" == beta.* ]]; then
    HT=/etc/nginx/scores-beta.htpasswd
    if [ ! -f "$HT" ]; then
      echo "The beta site gets a password (keeps visitors and search engines out until the switch)."
      read -rp "  user name: " HTUSER
      read -rsp "  password: " HTPASS; echo
      printf '%s:%s\n' "$HTUSER" "$(openssl passwd -apr1 "$HTPASS")" > "$HT"
      chown root:www-data "$HT"; chmod 640 "$HT"
    fi
    AUTH="    auth_basic \"Spital Cup beta\";\n    auth_basic_user_file $HT;\n"
  fi
  sed -e "s/__SITE__/$SITE/" -e "s|__AUTH__|$AUTH|" "$HERE/nginx-site.conf" > "$CONF"
  ln -sf "$CONF" "/etc/nginx/sites-enabled/$SITE"
  nginx -t && systemctl reload nginx
else
  echo "kept existing $CONF"
fi

say "HTTPS certificate"
MYIP=$(curl -s -4 ifconfig.me || true)
DNSIP=$(getent ahostsv4 "$SITE" | awk 'NR==1{print $1}')
if [ -d "/etc/letsencrypt/live/$SITE" ]; then
  echo "certificate exists"
elif [ -n "$DNSIP" ] && [ "$DNSIP" = "$MYIP" ]; then
  certbot --nginx -d "$SITE" --redirect
else
  echo "!! $SITE does not point to this server yet ($MYIP). Add the DNS record, then run:"
  echo "   sudo certbot --nginx -d $SITE --redirect"
fi

say "Done. Next, on the Mac: ./ops/deploy.sh"
