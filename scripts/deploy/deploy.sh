#!/usr/bin/env bash
# Installs the app on the server, or updates it. Run it as the user "deploy":
#
#   bash scripts/deploy/deploy.sh             the newest version from git
#   bash scripts/deploy/deploy.sh --no-pull   the version that's here
#
# Without --no-backup, an existing database is backed up first.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

HEALTH_SECONDS=300
HTTPS_SECONDS=120

dc() { bash scripts/deploy/compose.sh "$@"; }

step() { echo; echo "--- $*"; }

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

# Prints the services that aren't ready yet
unready_services() {
  local service id state
  for service in $services; do
    [[ "$service" != migrate ]] || continue
    id="$(dc ps -aq "$service")"
    state=missing
    if [[ -n "$id" ]]; then
      state="$(docker inspect --format \
        '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")" \
        || state=unknown
    fi
    [[ "$state" == healthy || "$state" == running ]] || echo "$service ($state)"
  done
}

main() {
  local pull=true backup=true argument original=("$@")
  for argument in "$@"; do
    case "$argument" in
      --no-pull) pull=false ;;
      --no-backup) backup=false ;;
      *) fail "unknown option $argument" ;;
    esac
  done

  [[ $EUID -ne 0 ]] || fail "run it as the user deploy, not as root"
  [[ -f .env.production ]] || fail "first run: bash scripts/deploy/gen_secrets.sh DOMAIN"
  [[ "$(stat -c %a .env.production)" == 600 ]] || fail "first run: chmod 600 .env.production"

  if [[ "$pull" == true ]]; then
    step "Getting the newest version"
    git pull --ff-only
    # Continue with the new version of this script.
    exec bash scripts/deploy/deploy.sh --no-pull "${original[@]}"
  fi

  step "Building (the first time takes several minutes)"
  # One after the other, to save memory. The date: install today's updates of the system packages.
  local today
  today="$(date -u +%F)"
  dc build --pull --build-arg "SECURITY_UPDATES=$today" migrate
  dc build --pull --build-arg "SECURITY_UPDATES=$today" web

  step "Checking the settings"
  dc run --rm --no-deps -T migrate python -c '
import sys
from app.core.config import InsecureSettingsError, settings, validate_production_settings
try:
    validate_production_settings(settings)
except InsecureSettingsError as exc:
    sys.exit(str(exc))
' || fail "fix .env.production"
  dc run --rm --no-deps -T caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile \
    || fail "fix deploy/caddy/Caddyfile"

  if [[ "$backup" == true && -n "$(dc ps -q --status running postgres)" ]]; then
    step "Backing up the database"
    bash scripts/deploy/backup.sh
  fi

  step "Updating the database"
  dc run --rm -T migrate

  step "Starting (the old worker may take some minutes to finish its work)"
  dc up -d --remove-orphans || {
    dc ps -a
    fail "could not start, see: bash scripts/deploy/compose.sh logs --tail 100"
  }
  dc restart caddy  # it only reads its Caddyfile when it starts

  step "Waiting until everything is healthy"
  local services unready deadline
  services="$(dc config --services)"
  deadline=$((SECONDS + HEALTH_SECONDS))
  while true; do
    unready="$(unready_services)"
    [[ -n "$unready" ]] || break
    if ((SECONDS >= deadline)); then
      dc ps -a
      fail "not healthy: ${unready//$'\n'/, }. See: bash scripts/deploy/compose.sh logs SERVICE"
    fi
    sleep 5
  done

  local domain
  domain="$(sed -n 's/^DOMAIN=//p' .env.production | tr -d '\r')"
  step "Waiting for HTTPS (the first time, Caddy has to get certificates)"
  deadline=$((SECONDS + HTTPS_SECONDS))
  # --resolve: some servers can't reach their own public address.
  until curl --fail --silent --max-time 10 --output /dev/null \
      --resolve "app.$domain:443:127.0.0.1" "https://app.$domain/api/health/ready" \
    && curl --silent --max-time 10 --output /dev/null \
      --resolve "files.$domain:443:127.0.0.1" "https://files.$domain/"; do
    if ((SECONDS >= deadline)); then
      fail "no HTTPS. See \"If certificates fail\" in docs/deployment.md"
    fi
    sleep 5
  done

  docker image prune -f > /dev/null  # the previous versions

  step "Done"
  echo "https://app.$domain"
}

main "$@"
exit
