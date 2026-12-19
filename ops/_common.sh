# Shared by the Mac-side scripts (deploy.sh, bootstrap.sh, upload-data.sh).
cd "$(dirname "$0")/.."
if [ ! -f ops/deploy.env ]; then
  echo "Copy ops/deploy.env.example to ops/deploy.env and fill it in first."; exit 1
fi
. ops/deploy.env
SSH_OPTS=(-o ServerAliveInterval=30)
if [ -n "${SSH_KEY:-}" ]; then
  SSH_OPTS+=(-i "${SSH_KEY/#\~/$HOME}" -o IdentitiesOnly=yes)
fi
export GIT_SSH_COMMAND="ssh ${SSH_OPTS[*]}"
remote() { ssh "${SSH_OPTS[@]}" "$DEPLOY_HOST" "$@"; }
