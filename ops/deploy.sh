#!/usr/bin/env bash
# Put the committed code live: ./ops/deploy.sh [--skip-tests]
# Runs the tests, pushes to the server over SSH, saves a database snapshot, migrates, restarts.
# To go back to an older version: git checkout <commit>, ./ops/deploy.sh, git checkout main
# (if its database changes must be undone too: ops/restore.sh with the "deploy-…" snapshot).
set -euo pipefail
. "$(dirname "$0")/_common.sh"
if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes. Only committed code is deployed; commit first:"; git status --short; exit 1
fi
[ "${1:-}" = "--skip-tests" ] || ./test.sh
SHA=$(git rev-parse HEAD)
echo "Deploying $(git log -1 --format='%h %s') to $SITE"
git push -q "ssh://$DEPLOY_HOST/srv/scores/repo.git" "+HEAD:refs/heads/main"
remote "git --git-dir=/srv/scores/repo.git --work-tree=/srv/scores/app checkout -f -q $SHA && /srv/scores/app/ops/remote-deploy.sh $SHA"
