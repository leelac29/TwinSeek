#!/usr/bin/env bash
# TwinSeek release manager, run on the VM as root (the pipeline calls it over `az ssh vm`).
#
#   twinseek.sh deploy   <image@sha256:...>     pull, snapshot data, start, health-check;
#                                                rolls back automatically if unhealthy
#   twinseek.sh rollback [image] [--restore-data] [--if-current <image>]
#                                                start the previous release (or the given
#                                                image); --restore-data also restores the data
#                                                snapshot taken just before the current release
#   twinseek.sh status                          current/previous release, health, backups
#   twinseek.sh preflight                       VM checks before a release (deploy runs it too)
#   twinseek.sh configure                       prompt for the secrets (Gemini key, login, ngrok)
#                                                and write app.env / ngrok.env / stack.env
#
# State lives in /opt/twinseek: state/current, state/previous, state/last_backup,
# state/history.log, and data snapshots in backups/.
set -euo pipefail

ROOT=/opt/twinseek
STATE="$ROOT/state"
BACKUPS="$ROOT/backups"
PROJECT=twinseek
VOLUME="${PROJECT}_data"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-180}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"

log() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
cd "$ROOT"
[ -f stack.env ] || die "$ROOT/stack.env is missing (TWINSEEK_DOMAIN=...). Run bootstrap-vm.sh first."
[ -f app.env ] || [ "${1:-}" = configure ] || die "$ROOT/app.env is missing (GEMINI_API_KEY=...). Run: sudo $0 configure"
# shellcheck disable=SC1091
set -a; . ./stack.env; set +a
mkdir -p "$STATE" "$BACKUPS"
chmod 700 "$STATE" "$BACKUPS"

# One release operation at a time.
exec 9>"$STATE/.lock"
flock -n 9 || die "another deploy or rollback is running"

read_state() { if [ -s "$STATE/$1" ]; then cat "$STATE/$1"; fi; }
write_state() { printf '%s\n' "$2" > "$STATE/$1.tmp" && mv "$STATE/$1.tmp" "$STATE/$1"; }
history() { printf '%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "$2" "${3:-}" >> "$STATE/history.log"; }

compose() { TWINSEEK_IMAGE="${IMAGE:-$(read_state current)}" docker compose -p "$PROJECT" -f "$ROOT/docker-compose.yml" "$@"; }

valid_image() { [[ "$1" =~ ^[a-z0-9./_-]+(:[A-Za-z0-9._-]+)?@sha256:[a-f0-9]{64}$ ]]; }

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) id status
  while [ "$SECONDS" -lt "$deadline" ]; do
    id="$(compose ps -q app 2>/dev/null || true)"
    if [ -n "$id" ]; then
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || echo missing)"
      case "$status" in
        healthy) log "app is healthy"; return 0 ;;
        unhealthy|exited|dead) log "app is $status"; return 1 ;;
      esac
    fi
    sleep 3
  done
  log "app not healthy after ${HEALTH_TIMEOUT}s"
  return 1
}

# Snapshot /data with the app stopped, so the index and .kb are consistent.
snapshot() {
  local image="$1" name
  docker volume inspect "$VOLUME" >/dev/null 2>&1 || { log "no data volume yet, skipping snapshot"; return 0; }
  name="$(date -u +%Y%m%dT%H%M%SZ).tgz"
  log "snapshotting data to $BACKUPS/$name"
  docker run --rm --network none --user 0 --entrypoint tar \
    -v "$VOLUME":/data:ro -v "$BACKUPS":/backup "$image" czf "/backup/$name" -C /data .
  chmod 600 "$BACKUPS/$name"
  write_state last_backup "$BACKUPS/$name"
  ls -1t "$BACKUPS"/*.tgz 2>/dev/null | tail -n +"$((KEEP_BACKUPS + 1))" | xargs -r rm -f
}

restore() {
  local image="$1" file="$2"
  [ -f "$file" ] || die "backup $file not found"
  log "restoring data from $file"
  docker run --rm --network none --user 0 --entrypoint sh \
    -v "$VOLUME":/data -v "$(dirname "$file")":/backup:ro "$image" \
    -c 'find /data -mindepth 1 -delete && tar xzf "/backup/$1" -C /data && chown -R 10001:10001 /data' \
    _ "$(basename "$file")"
}

# The ngrok tunnel runs only when both its domain (stack.env) and its token (ngrok.env) exist.
ngrok_enabled() { [ -n "${NGROK_DOMAIN:-}" ] && [ -s "$ROOT/ngrok.env" ]; }

start() {
  if ngrok_enabled; then
    IMAGE="$1" compose --profile ngrok up -d --remove-orphans app caddy ngrok
  else
    IMAGE="$1" compose up -d --remove-orphans app caddy
    IMAGE="$1" compose --profile ngrok rm -sf ngrok >/dev/null 2>&1 || true
  fi
}

prune_images() {
  local keep
  keep="$(read_state current) $(read_state previous)"
  docker image ls --format '{{.Repository}}@{{.Digest}}' | grep -E '/twinseek@sha256:' | while read -r ref; do
    case " $keep " in *" $ref "*) ;; *) docker image rm "$ref" >/dev/null 2>&1 || true ;; esac
  done
}

cmd_deploy() {
  local new="${1:-}" current
  valid_image "$new" || die "deploy needs an image pinned by digest, e.g. ghcr.io/owner/twinseek@sha256:<64 hex>"
  cmd_preflight >&2 || die "preflight failed; the live release was not touched"
  current="$(read_state current)"
  [ "$new" != "$current" ] || { log "$new is already live"; wait_healthy; return; }

  log "pulling $new"
  docker pull -q "$new" >/dev/null

  if [ -n "$current" ]; then
    log "stopping current release $current"
    compose stop app
    snapshot "$current"
  fi

  log "starting $new"
  if start "$new" && wait_healthy; then
    [ -n "$current" ] && write_state previous "$current"
    write_state current "$new"
    history deploy "$new" ok
    prune_images
    log "deployed $new"
    return 0
  fi

  compose logs --no-color --tail 80 app >&2 || true
  history deploy "$new" failed
  if [ -z "$current" ]; then
    die "first deploy failed and there is nothing to roll back to"
  fi
  log "AUTO-ROLLBACK to $current"
  compose stop app || true
  [ -n "$(read_state last_backup)" ] && restore "$current" "$(read_state last_backup)"
  if start "$current" && wait_healthy; then
    history auto-rollback "$current" ok
    die "deploy of $new failed health checks; rolled back to $current"
  fi
  history auto-rollback "$current" failed
  die "deploy failed AND rollback failed; manual action needed"
}

cmd_rollback() {
  local target="" restore_data=0 if_current="" current
  while [ $# -gt 0 ]; do
    case "$1" in
      --restore-data) restore_data=1 ;;
      --if-current) if_current="${2:-}"; shift ;;
      *) target="$1" ;;
    esac
    shift
  done
  current="$(read_state current)"
  # Used by the pipeline after a failed deploy: only roll back if the failed image is still
  # live. If deploy already rolled itself back, rolling back again would go one release too far.
  if [ -n "$if_current" ] && [ "$if_current" != "$current" ]; then
    log "$if_current is not live (live: ${current:-nothing}); nothing to roll back"
    return 0
  fi
  target="${target:-$(read_state previous)}"
  [ -n "$target" ] || die "no previous release recorded; pass an image to roll back to"
  valid_image "$target" || die "rollback target must be pinned by digest"
  [ "$target" != "$current" ] || die "$target is already live"

  docker image inspect "$target" >/dev/null 2>&1 || { log "pulling $target"; docker pull -q "$target" >/dev/null; }
  log "rolling back from ${current:-nothing} to $target"
  compose stop app || true
  if [ "$restore_data" -eq 1 ]; then
    local before
    before="$(read_state last_backup)"            # taken just before the current release started
    if [ -z "$before" ] || [ ! -f "$before" ]; then die "no earlier snapshot to restore"; fi
    if [ -n "$current" ]; then snapshot "$current"; fi   # keep what the bad release wrote, just in case
    restore "$target" "$before"
  fi
  if start "$target" && wait_healthy; then
    [ -n "$current" ] && write_state previous "$current"
    write_state current "$target"
    history rollback "$target" ok "restore_data=$restore_data"
    log "rolled back to $target"
    return 0
  fi
  compose logs --no-color --tail 80 app >&2 || true
  history rollback "$target" failed "restore_data=$restore_data"
  die "rollback to $target failed health checks"
}

# ---------------------------------------------------------------- preflight
# Checks that only the VM can answer, run before the live app is touched. Values in app.env
# are read with grep, never sourced, so the file can't run code here.
# Every substitution below ends in `|| true`: under `set -euo pipefail` a failed lookup would
# otherwise end the script silently instead of producing a ❌ row.
env_value() { { grep -E "^$1=" "$ROOT/app.env" || true; } | tail -n 1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//'; }

cmd_preflight() {
  local fails=0 warns=0
  ok()   { printf '| ✅ | %s |\n' "$1"; }
  bad()  { printf '| ❌ | %s |\n' "$1"; fails=$((fails + 1)); }
  warn() { printf '| ⚠️ | %s |\n' "$1"; warns=$((warns + 1)); }
  printf '\n### VM preflight (%s)\n\n| | Check |\n|---|---|\n' "$(hostname)"

  # Secrets file: root-only, never world-readable.
  local mode owner
  mode="$(stat -c %a app.env || true)"; owner="$(stat -c %U app.env || true)"
  if [ "$mode" = 600 ] && [ "$owner" = root ]; then ok "app.env is root:600"; else bad "app.env is $owner:$mode, must be root:600"; fi

  local key user pass
  key="$(env_value GEMINI_API_KEY)"; user="$(env_value KB_LOGIN_USER)"; pass="$(env_value KB_LOGIN_PASSWORD)"
  if [ ${#key} -ge 20 ]; then ok "GEMINI_API_KEY is set"; else bad "GEMINI_API_KEY is missing or too short"; fi

  # Demo login (server/auth.py): the built-in default is test/test, which must never reach a server.
  if [ -z "$user" ] || [ "$user" = test ]; then bad "KB_LOGIN_USER is empty or the demo default 'test'"; else ok "KB_LOGIN_USER is set"; fi
  if [ -z "$pass" ] || [ "$pass" = test ] || [ "$pass" = "$user" ]; then
    bad "KB_LOGIN_PASSWORD is empty, the demo default, or equal to the user name"
  elif [ ${#pass} -lt 12 ]; then bad "KB_LOGIN_PASSWORD is shorter than 12 characters"
  else ok "KB_LOGIN_PASSWORD is not a default and has ${#pass}+ characters"; fi

  if [ "$(env_value KB_API_DOCS)" = 1 ]; then bad "KB_API_DOCS=1 exposes the OpenAPI docs (audit L2)"; else ok "API docs off"; fi
  if [ -n "$(env_value KB_API_TOKEN)" ]; then warn "KB_API_TOKEN is fixed; leave it unset so each start gets a random token"; fi
  if [ -n "$(env_value KB_ALLOWED_HOSTS)" ]; then warn "KB_ALLOWED_HOSTS in app.env is ignored; compose sets it from TWINSEEK_DOMAIN"; fi

  # DNS: Caddy needs the name to point here, or Let's Encrypt fails and HTTPS breaks.
  local public resolved
  public="$(curl -fsS -H Metadata:true --max-time 3 \
    'http://169.254.169.254/metadata/instance/network/interface/0/ipv4/ipAddress/0/publicIpAddress?api-version=2021-02-01&format=text' 2>/dev/null || true)"
  resolved="$(getent ahostsv4 "${TWINSEEK_DOMAIN:-}" 2>/dev/null | awk 'NR==1{print $1}' || true)"
  if [ -z "${TWINSEEK_DOMAIN:-}" ]; then bad "TWINSEEK_DOMAIN is not set in stack.env"
  elif [[ "$TWINSEEK_DOMAIN" =~ ^[0-9.]+$ ]]; then bad "TWINSEEK_DOMAIN is an IP; HTTPS certificates need a host name"
  elif [ -z "$resolved" ]; then bad "$TWINSEEK_DOMAIN does not resolve"
  elif [ -n "$public" ] && [ "$resolved" != "$public" ]; then bad "$TWINSEEK_DOMAIN resolves to $resolved, but this VM's public IP is $public"
  elif [ -z "$public" ]; then warn "$TWINSEEK_DOMAIN resolves to $resolved; could not read this VM's public IP to compare"
  else ok "$TWINSEEK_DOMAIN resolves to this VM ($public)"; fi

  # ngrok: optional. If a domain is configured, its token must be there and private too.
  if [ -n "${NGROK_DOMAIN:-}" ]; then
    local ntoken
    ntoken="$({ grep -E '^NGROK_AUTHTOKEN=' "$ROOT/ngrok.env" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2-)"
    if [ ${#ntoken} -lt 20 ]; then bad "NGROK_DOMAIN is set but ngrok.env has no NGROK_AUTHTOKEN"
    elif [ "$(stat -c %U:%a ngrok.env || true)" != root:600 ]; then bad "ngrok.env must be root:600"
    elif [[ ! "$NGROK_DOMAIN" =~ ^[a-z0-9.-]+$ ]]; then bad "NGROK_DOMAIN must be a bare host name (no https://, no path)"
    else ok "ngrok tunnel configured for https://$NGROK_DOMAIN"; fi
  else
    ok "ngrok tunnel off (set NGROK_DOMAIN with: twinseek.sh configure)"
  fi

  # Clock: TLS validation and certificate issuance fail on a skewed clock.
  if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = yes ]; then ok "clock is NTP-synchronised"; else bad "clock is not NTP-synchronised"; fi

  # Docker, disk and memory.
  if docker info >/dev/null 2>&1; then ok "Docker is running ($(docker version -f '{{.Server.Version}}'))"; else bad "Docker is not running"; fi
  local free_gb
  free_gb="$(df -BG --output=avail "$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /)" 2>/dev/null | tail -n 1 | tr -dc 0-9 || true)"
  if [ "${free_gb:-0}" -ge 5 ]; then ok "${free_gb} GB free for images and snapshots"; else bad "only ${free_gb:-0} GB free; need 5 GB for the new image and a data snapshot"; fi
  local limit_gb mem_gb
  limit_gb="$(grep -E '^\s*mem_limit:' docker-compose.yml | head -n 1 | tr -dc 0-9 || true)"
  mem_gb="$(awk '/MemTotal/ {printf "%d", $2/1048576}' /proc/meminfo || true)"
  if [ "${mem_gb:-0}" -gt "${limit_gb:-0}" ]; then ok "${mem_gb} GB RAM > container limit ${limit_gb} GB"; else warn "${mem_gb} GB RAM is not above the container limit ${limit_gb} GB"; fi

  # Ports 80/443 must be free or already ours (docker-proxy for Caddy).
  local port users
  for port in 80 443; do
    users="$(ss -Hltnp "sport = :$port" 2>/dev/null | grep -o 'users:(("[^"]*"' | cut -d'"' -f2 | sort -u | tr '\n' ' ' || true)"
    if [ -z "$users" ] || [ "$users" = "docker-proxy " ]; then ok "port $port is free or served by Caddy"; else bad "port $port is taken by: $users"; fi
  done

  printf '\n%s failure(s), %s warning(s)\n' "$fails" "$warns"
  [ "$fails" -eq 0 ]
}

# Interactive: asks for each secret (input hidden), keeps the current value on Enter, and
# writes the files root:600. Values never appear on the command line or in shell history.
set_kv() {  # file key value: replace or append KEY=value without interpreting the value
  local file="$1" key="$2" value="$3" tmp
  tmp="$(mktemp "$file.XXXXXX")"
  { grep -v -E "^$key=" "$file" 2>/dev/null || true; printf '%s=%s\n' "$key" "$value"; } > "$tmp"
  chmod 600 "$tmp"; mv "$tmp" "$file"
}

ask() {  # ask <prompt> <current> <hidden 0|1> -> prints the new value
  local reply shown="$2"
  [ "$3" = 1 ] && [ -n "$2" ] && shown="(set, ${#2} chars)"
  if [ "$3" = 1 ]; then read -r -s -p "$1 [${shown:-empty}]: " reply </dev/tty; echo >/dev/tty
  else read -r -p "$1 [${shown:-empty}]: " reply </dev/tty; fi
  printf '%s' "${reply:-$2}"
}

cmd_configure() {
  [ -t 0 ] || [ -r /dev/tty ] || die "configure is interactive; connect with: az ssh vm --ip <ip> -- -t 'sudo $0 configure'"
  touch app.env ngrok.env; chmod 600 app.env ngrok.env
  local v pass
  v="$(ask 'Gemini API key' "$(env_value GEMINI_API_KEY)" 1)"; set_kv app.env GEMINI_API_KEY "$v"
  v="$(ask 'Login user name (not "test")' "$(env_value KB_LOGIN_USER)" 0)"; set_kv app.env KB_LOGIN_USER "$v"
  pass="$(env_value KB_LOGIN_PASSWORD)"
  if [ -z "$pass" ]; then
    pass="$(head -c 18 /dev/urandom | base64 | tr -d '/+=' | cut -c1-20)"
    echo "Generated a login password: $pass   (share it with your teammates; Enter keeps it)" >/dev/tty
  fi
  v="$(ask 'Login password (12+ chars)' "$pass" 1)"; set_kv app.env KB_LOGIN_PASSWORD "$v"
  local ntoken
  ntoken="$({ grep -E '^NGROK_AUTHTOKEN=' ngrok.env || true; } | tail -n 1 | cut -d= -f2-)"
  v="$(ask 'ngrok authtoken (dashboard.ngrok.com > Your Authtoken; empty = no tunnel)' "$ntoken" 1)"
  if [ -n "$v" ]; then
    set_kv ngrok.env NGROK_AUTHTOKEN "$v"
    v="$(ask 'ngrok domain (dashboard.ngrok.com > Domains, e.g. name.ngrok-free.app)' "${NGROK_DOMAIN:-}" 0)"
    v="${v#https://}"; v="${v%%/*}"
    set_kv stack.env NGROK_DOMAIN "$v"; chmod 644 stack.env
  else
    : > ngrok.env; set_kv stack.env NGROK_DOMAIN ""; chmod 644 stack.env
  fi
  echo "Saved. Checking:" >/dev/tty
  # shellcheck disable=SC1091
  set -a; . ./stack.env; set +a
  cmd_preflight || true
  if [ -n "$(read_state current)" ]; then
    log "restarting $(read_state current) with the new settings"
    start "$(read_state current)" && wait_healthy
  fi
}

cmd_status() {
  echo "current:  $(read_state current)"
  echo "previous: $(read_state previous)"
  echo "backups:"; ls -1t "$BACKUPS"/*.tgz 2>/dev/null | head -n "$KEEP_BACKUPS" | sed 's/^/  /' || true
  echo "history (last 10):"; tail -n 10 "$STATE/history.log" 2>/dev/null | sed 's/^/  /' || true
  echo "urls:     https://${TWINSEEK_DOMAIN:-?}${NGROK_DOMAIN:+   https://$NGROK_DOMAIN (ngrok)}"
  compose --profile ngrok ps 2>/dev/null || true
}

case "${1:-}" in
  deploy) shift; cmd_deploy "$@" ;;
  rollback) shift; cmd_rollback "$@" ;;
  status) cmd_status ;;
  preflight) cmd_preflight ;;
  configure) cmd_configure ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
