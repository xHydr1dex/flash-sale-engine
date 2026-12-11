#!/usr/bin/env bash
# One-time setup of everything Rush needs inside WSL Ubuntu.
# Run from Windows:   wsl -d Ubuntu -u root -- bash scripts/setup_wsl.sh
# Safe to run again: every step checks before it changes anything.
set -euo pipefail

K6_VERSION="${K6_VERSION:-v2.4.0}"
APP_USER="${APP_USER:-$(getent passwd 1000 | cut -d: -f1)}"
VENV="/home/$APP_USER/.venvs/rush"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "==> apt packages (redis, postgres, python venv)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq redis-server postgresql python3-venv curl > /dev/null

echo "==> start services"
systemctl enable --now redis-server postgresql > /dev/null 2>&1 || {
  service redis-server start; service postgresql start; }

echo "==> postgres role + database (user rush / password rush, local only)"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='rush'" | grep -q 1 \
  || sudo -u postgres psql -qc "CREATE ROLE rush LOGIN PASSWORD 'rush'"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='rush'" | grep -q 1 \
  || sudo -u postgres psql -qc "CREATE DATABASE rush OWNER rush"

echo "==> python venv at $VENV (on the Linux disk: much faster than /mnt/c)"
if [ ! -d "$VENV" ]; then
  sudo -u "$APP_USER" python3 -m venv "$VENV"
fi
sudo -u "$APP_USER" "$VENV/bin/pip" install -q --upgrade pip
sudo -u "$APP_USER" "$VENV/bin/pip" install -q -r "$PROJECT_DIR/requirements.txt"

echo "==> k6 $K6_VERSION"
if ! command -v k6 > /dev/null || ! k6 version | grep -q "${K6_VERSION#v}"; then
  tmp="$(mktemp -d)"
  curl -sSL "https://github.com/grafana/k6/releases/download/$K6_VERSION/k6-$K6_VERSION-linux-amd64.tar.gz" \
    | tar -xz -C "$tmp"
  install -m 0755 "$tmp/k6-$K6_VERSION-linux-amd64/k6" /usr/local/bin/k6
  rm -rf "$tmp"
fi

echo "==> raise open-file limit for load tests"
grep -q "rush-nofile" /etc/security/limits.conf \
  || printf '* soft nofile 65535 # rush-nofile\n* hard nofile 65535 # rush-nofile\n' >> /etc/security/limits.conf

echo
redis-cli ping
sudo -u postgres psql -tAc "SELECT 'postgres ok: ' || version()" | cut -c1-40
k6 version | head -1
echo "Setup done."
