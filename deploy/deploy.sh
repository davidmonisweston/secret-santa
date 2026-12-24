#!/usr/bin/env bash
# Push the current checkout to the server and restart. Run from the repo root.
# Settings come from deploy/deploy.env (git-ignored); see deploy/deploy.env.example.
set -euo pipefail
[ -f deploy/deploy.env ] || { echo "Copy deploy/deploy.env.example to deploy/deploy.env and fill it in." >&2; exit 1; }
source deploy/deploy.env
: "${DEPLOY_HOST:?}" "${DEPLOY_KEY:?}" "${DEPLOY_URL:?}"
APP=/var/www/secret-santa  # the systemd units in this folder use the same path
rsync -az --delete -e "ssh -i $DEPLOY_KEY" \
  --exclude .git --exclude .env --exclude .venv --exclude instance --exclude .taste-skill --exclude inbox --exclude .claude --exclude '__pycache__' --exclude .pytest_cache \
  --exclude private --exclude deploy/deploy.env \
  ./ "$DEPLOY_HOST:$APP/"
ssh -i "$DEPLOY_KEY" "$DEPLOY_HOST" "cd $APP"' && { [ -d .venv ] || python3 -m venv .venv; } \
  && .venv/bin/pip install -q -r requirements.txt && sudo systemctl restart secret-santa && systemctl is-active secret-santa'
# The service can say "active" while gunicorn is still failing to boot, and a
# broken import would also kill every tick silently. Check both for real.
sleep 4
curl -fsS -o /dev/null -w "site: %{http_code}\n" "$DEPLOY_URL"
ssh -i "$DEPLOY_KEY" "$DEPLOY_HOST" "cd $APP"' && .venv/bin/flask --app secret_santa --help >/dev/null && echo "tick: imports ok"'
