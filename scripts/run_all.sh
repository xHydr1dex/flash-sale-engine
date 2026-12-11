#!/usr/bin/env bash
# Run all three load tests back to back, then write results/REPORT.md.
# The API must be running (scripts/start.sh) in another terminal.
#   wsl -d Ubuntu -- bash scripts/run_all.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ulimit -n 65535 2>/dev/null || true
mkdir -p results
curl -sf localhost:8000/health > /dev/null || { echo "API not running: start scripts/start.sh first"; exit 1; }

for t in naive safe rush; do
  echo "=== $t ==="
  # A failed threshold makes k6 exit non-zero; still run the rest and report it.
  k6 run --quiet "loadtest/$t.js" 2>&1 | grep -v '^time=' | grep -E '"(test|rps|oversold|naive_oversold|confirmed|thresholds_passed)"' || true
  sleep 3  # let the server settle between tests
done

python3 scripts/report.py > /dev/null
echo "Report written to results/REPORT.md"
