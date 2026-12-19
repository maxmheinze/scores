#!/usr/bin/env bash
# One-time server set-up, from the Mac: ./ops/bootstrap.sh
# Logs in as your admin user (asks for the sudo password once) and runs ops/server/setup.sh.
set -euo pipefail
. "$(dirname "$0")/_common.sh"
ssh "${SSH_OPTS[@]}" "$ADMIN_HOST" "rm -rf /tmp/scores-setup"
scp -q "${SSH_OPTS[@]}" -r ops/server "$ADMIN_HOST:/tmp/scores-setup"
ssh -t "${SSH_OPTS[@]}" "$ADMIN_HOST" "sudo bash /tmp/scores-setup/setup.sh '$SITE' \$(whoami); rm -rf /tmp/scores-setup"
