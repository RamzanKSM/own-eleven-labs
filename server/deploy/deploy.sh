#!/bin/bash
# Update the running studio from GitHub: pull, install dependencies, restart, check health.
set -euo pipefail
BASE="$HOME/.local/share/own-eleven-labs"
cd "$BASE/app"
git pull -q --ff-only
git log --oneline -1
"$BASE/venv/bin/pip" install -q -r server/requirements.txt
systemctl --user restart own-eleven-labs
for _ in $(seq 1 30); do
  if curl -fsS -m 2 http://127.0.0.1:8795/healthz >/dev/null 2>&1; then echo "healthy"; exit 0; fi
  sleep 1
done
echo "not healthy, see: journalctl --user -u own-eleven-labs -n 50" >&2
exit 1
