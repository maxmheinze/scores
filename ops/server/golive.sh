#!/usr/bin/env bash
# One-time switch: the new platform takes over scores.spitalcup.at, Zuluru moves to
# old.scores.spitalcup.at, beta redirects to the new address, the beta site password goes away.
#
#   sudo bash /srv/scores/app/ops/server/golive.sh
#
# Every file it changes is copied to /root/golive-<time>/ first; at the end it prints how to undo.
# Safe to stop at any question. Run it once.
set -euo pipefail

NEW=scores.spitalcup.at
OLD=old.scores.spitalcup.at
BETA=beta.scores.spitalcup.at
R=/srv/scores
ZULURU=/var/www/zuluru

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { echo "!! $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run with sudo"

say "checks"
ZCONF=$(grep -ls "root $ZULURU/webroot" /etc/nginx/sites-enabled/* | head -1 || true)
[ -n "$ZCONF" ] || die "no nginx site for Zuluru found in /etc/nginx/sites-enabled"
ZCONF=$(readlink -f "$ZCONF")
grep -q "server_name $NEW;" "$ZCONF" || die "$ZCONF does not serve $NEW (already switched?)"
BCONF=/etc/nginx/sites-available/$BETA
[ -f "$BCONF" ] || die "missing $BCONF"
for c in "$NEW" "$BETA"; do
  [ -f "/etc/letsencrypt/live/$c/fullchain.pem" ] || die "no certificate for $c"
done
MYIP=$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}')
OLDIP=$(getent ahostsv4 "$OLD" | awk 'NR==1{print $1}')
[ "$OLDIP" = "$MYIP" ] || die "$OLD points to '${OLDIP:-nothing}', this server is $MYIP"
[ -f "$ZULURU/config/.env" ] || die "missing $ZULURU/config/.env"
echo "Zuluru site:  $ZCONF"
echo "beta site:    $BCONF"
echo "$OLD → $OLDIP (this server)"
read -r -p "Switch now? Both sites may hiccup for about a minute. [y/N] " ok
[ "$ok" = y ] || die "nothing changed"

BK=/root/golive-$(date -u +%Y%m%d-%H%M%S)
say "backup → $BK"
mkdir -p "$BK"
cp -a "$ZCONF" "$BK/zuluru-nginx.conf"
cp -a "$BCONF" "$BK/beta-nginx.conf"
cp -a "$R/.env" "$BK/scores.env"
cp -a "$ZULURU/config/.env" "$BK/zuluru.env"
crontab -u www-data -l > "$BK/crontab-www-data.txt" 2>/dev/null || true
[ -f /etc/nginx/scores-beta.htpasswd ] && cp -a /etc/nginx/scores-beta.htpasswd "$BK/"
cat > "$BK/UNDO.sh" <<EOF
#!/usr/bin/env bash
# Puts everything back as it was before golive.sh. Run: sudo bash $BK/UNDO.sh
set -e
rm -f /etc/nginx/sites-enabled/$NEW /etc/nginx/sites-enabled/$OLD
cp -a "$BK/zuluru-nginx.conf" "$ZCONF"
[ -e "/etc/nginx/sites-enabled/\$(basename "$ZCONF")" ] || ln -s "$ZCONF" /etc/nginx/sites-enabled/
cp -a "$BK/beta-nginx.conf" "$BCONF"
[ -f "$BK/scores-beta.htpasswd" ] && cp -a "$BK/scores-beta.htpasswd" /etc/nginx/
cp -a "$BK/scores.env" "$R/.env"
cp -a "$BK/zuluru.env" "$ZULURU/config/.env"
crontab -u www-data "$BK/crontab-www-data.txt"
nginx -t && systemctl reload nginx
systemctl restart scores
echo "undone: Zuluru is back on $NEW, the new platform on $BETA"
EOF
chmod 700 "$BK"

# TLS settings certbot keeps up to date (present since certbot set up beta)
TLS=""
[ -f /etc/letsencrypt/options-ssl-nginx.conf ] && TLS+="    include /etc/letsencrypt/options-ssl-nginx.conf;"$'\n'
[ -f /etc/letsencrypt/ssl-dhparams.pem ] && TLS+="    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;"$'\n'

say "Zuluru → $OLD"
# Zuluru gets its own site file under the old address. Its config may be a plain file in
# sites-enabled named after $NEW, which the new site's link below would otherwise replace.
ZNEW=/etc/nginx/sites-available/$OLD
sed "s/server_name $NEW;/server_name $OLD;/g" "$ZCONF" > "$ZNEW"
rm -f "$(grep -ls "root $ZULURU/webroot" /etc/nginx/sites-enabled/* | head -1)"
ln -sf "$ZNEW" "/etc/nginx/sites-enabled/$OLD"
sed -i "s|^export SITE_BASE_URL=.*|export SITE_BASE_URL=\"https://$OLD\"|" "$ZULURU/config/.env"
crontab -u www-data -l 2>/dev/null | sed 's|^\([^#].*bin/cake scheduler.*\)$|# off since the switch to the new platform: \1|' \
  | crontab -u www-data -
echo "Zuluru scheduler (reminder emails) turned off"

say "new platform → $NEW (no site password)"
cat > "/etc/nginx/sites-available/$NEW" <<EOF
# Spital Cup scores (written by ops/server/golive.sh)
server {
    listen 80;
    listen [::]:80;
    server_name $NEW;
    return 301 https://\$host\$request_uri;
}

server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name $NEW;
    ssl_certificate /etc/letsencrypt/live/$NEW/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$NEW/privkey.pem;
$TLS
    client_max_body_size 20m;

    location /static/ {
        # file names carry a content hash, so browsers may keep them
        alias $R/app/staticfiles/;
        expires 1y;
        add_header Cache-Control "public, immutable";
        access_log off;
    }

    location /media/ {
        alias $R/data/media/;
        expires 7d;
    }

    location / {
        proxy_pass http://127.0.0.1:8020;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
}
EOF
ln -sf "/etc/nginx/sites-available/$NEW" "/etc/nginx/sites-enabled/$NEW"

say "$BETA → redirect to $NEW"
cat > "$BCONF" <<EOF
# Former test site: everything redirects to the real address (written by ops/server/golive.sh)
server {
    listen 80;
    listen [::]:80;
    server_name $BETA;
    return 301 https://$NEW\$request_uri;
}

server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name $BETA;
    ssl_certificate /etc/letsencrypt/live/$BETA/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$BETA/privkey.pem;
$TLS
    return 301 https://$NEW\$request_uri;
}
EOF
rm -f /etc/nginx/scores-beta.htpasswd

say "app settings"
sed -i "s|^DJANGO_ALLOWED_HOSTS=.*|DJANGO_ALLOWED_HOSTS=$NEW,$BETA|" "$R/.env"
if grep -q '^OLD_SITE_URL=' "$R/.env"; then
  sed -i "s|^OLD_SITE_URL=.*|OLD_SITE_URL=https://$OLD|" "$R/.env"
else
  echo "OLD_SITE_URL=https://$OLD" >> "$R/.env"
fi

say "reload"
if ! nginx -t; then
  echo "!! nginx config test failed, undoing"; bash "$BK/UNDO.sh"; exit 1
fi
systemctl reload nginx
systemctl restart scores

say "certificate for $OLD"
if ! certbot --nginx -d "$OLD" --cert-name "$OLD" --non-interactive --agree-tos --no-redirect \
     --keep-until-expiring --register-unsafely-without-email; then
  echo "!! certbot failed: $OLD works but shows a certificate warning. Try again later with:"
  echo "   sudo certbot --nginx -d $OLD --cert-name $OLD --no-redirect"
fi
nginx -t && systemctl reload nginx

say "checks"
sleep 2
check() {  # url, expected status, what (asks nginx on this server directly)
  local host got
  host=$(echo "$1" | sed -E 's|https?://([^/]+).*|\1|')
  got=$(curl -s -o /dev/null -w '%{http_code}' --resolve "$host:443:127.0.0.1" --resolve "$host:80:127.0.0.1" "$1" || true)
  if [ "$got" = "$2" ]; then echo "ok   $got  $3"; else echo "!!   $got  $3 (expected $2)"; fi
}
check "https://$NEW/cups/" 200 "new platform, no site password"
check "http://$NEW/" 301 "http → https"
check "https://$NEW/leagues" 301 "old Zuluru link → new page"
check "https://$BETA/" 301 "beta → $NEW"
check "https://$OLD/" 302 "Zuluru on $OLD (redirects to its start page)"

cat <<EOF

Done. Open in the browser:
  https://$NEW              the new platform, for everyone
  https://$OLD          old Zuluru (archive)
  https://$BETA         should land on $NEW
A "!!" line above does not have to be a problem (e.g. Zuluru may answer 200 instead of 302).
To undo everything:  sudo bash $BK/UNDO.sh
EOF
