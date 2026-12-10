#!/usr/bin/env bash
# One-time VM setup for TwinSeek (Ubuntu 22.04/24.04). Run as root:
#   sudo TWINSEEK_DOMAIN=<host name> bash bootstrap-vm.sh
# Installs Docker Engine + the compose plugin from Docker's apt repository, creates
# /opt/twinseek, and writes stack.env and an app.env template. Safe to re-run:
# it never overwrites an existing app.env.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
: "${TWINSEEK_DOMAIN:?set TWINSEEK_DOMAIN to the public host name (needed for HTTPS)}"

if ! command -v docker >/dev/null 2>&1; then
  apt-get update -q
  apt-get install -yq ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -yq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

install -d -m 750 /opt/twinseek /opt/twinseek/state /opt/twinseek/backups
printf 'TWINSEEK_DOMAIN=%s\n' "$TWINSEEK_DOMAIN" > /opt/twinseek/stack.env
chmod 644 /opt/twinseek/stack.env

if [ ! -f /opt/twinseek/app.env ]; then
  umask 077
  cat > /opt/twinseek/app.env <<'EOF'
# Secrets for the TwinSeek container. Edit with: sudo nano /opt/twinseek/app.env
GEMINI_API_KEY=
KB_LOGIN_USER=
KB_LOGIN_PASSWORD=
EOF
  echo "Created /opt/twinseek/app.env: fill in GEMINI_API_KEY, KB_LOGIN_USER and KB_LOGIN_PASSWORD."
fi
chmod 600 /opt/twinseek/app.env

docker --version
docker compose version
echo "Bootstrap done. The pipeline copies docker-compose.yml, Caddyfile and twinseek.sh on each deploy."
