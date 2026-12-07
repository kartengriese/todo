#!/usr/bin/env bash
# Wird vom Timer todo-update.timer alle 5 Minuten aufgerufen.
# Holt den Stand von GitHub (main) und startet die App neu, wenn sich etwas geändert hat.
set -euo pipefail
cd /opt/todo

git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0

ALT_REQ="$(git rev-parse HEAD:requirements.txt)"
git reset -q --hard origin/main
if [ "$ALT_REQ" != "$(git rev-parse HEAD:requirements.txt)" ]; then
    venv/bin/pip install -q -r requirements.txt
fi
systemctl restart todo
echo "Aktualisiert auf $(git log -1 --format='%h %s')"
