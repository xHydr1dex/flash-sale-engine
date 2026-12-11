#!/usr/bin/env bash
# Start Redis + Postgres (if stopped) and run the API.
# From Windows:  wsl -d Ubuntu -- bash scripts/start.sh            (8 workers, port 8000)
#                wsl -d Ubuntu -- env WORKERS=1 bash scripts/start.sh
# Stop it with:  wsl -d Ubuntu -- bash scripts/stop.sh
set -euo pipefail
cd "$(dirname "$0")/.."

for svc in redis-server postgresql; do
  systemctl is-active --quiet "$svc" || sudo systemctl start "$svc"
done

ulimit -n 65535 2>/dev/null || true
echo $$ > /tmp/rush-api.pid   # exec keeps this PID, so scripts/stop.sh can find the server
exec ~/.venvs/rush/bin/uvicorn app.main:app \
  --host 0.0.0.0 --port "${PORT:-8000}" \
  --workers "${WORKERS:-8}" \
  --log-level warning --no-access-log \
  --timeout-graceful-shutdown 3   # don't wait forever for open live streams (/demo/api/stream)
