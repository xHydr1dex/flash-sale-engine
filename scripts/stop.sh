#!/usr/bin/env bash
# Stop the API started by scripts/start.sh (Redis and Postgres keep running).
# Closing the Windows terminal does NOT stop the server inside WSL; this does.
pidfile=/tmp/rush-api.pid
if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
  kill "$(cat "$pidfile")"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 "$(cat "$pidfile")" 2>/dev/null || break
    sleep 0.5
  done
  rm -f "$pidfile"
  echo "API stopped."
else
  echo "API is not running."
fi
