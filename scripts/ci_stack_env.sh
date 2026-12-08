#!/usr/bin/env bash
# Makes an .env file for docker-compose.stack.yml: a copy of .env.example with new random secrets.
#
#   bash scripts/ci_stack_env.sh [file]     (default: .env)
#
# It never replaces an existing file, and doesn't print the secrets.
set -euo pipefail

cd "$(dirname "$0")/.."
target="${1:-.env}"

if [[ -e "$target" ]]; then
  echo "$target exists already, not touching it" >&2
  exit 1
fi

umask 077  # only this user may read the files
temporary="$(mktemp "${target}.XXXXXX")"
trap 'rm -f "$temporary" "$temporary.sed"' EXIT

tr -d '\r' < .env.example > "$temporary"

set_random() {
  local name="$1" bytes="$2" value
  if ! grep -q "^${name}=" "$temporary"; then
    echo "$name is missing in .env.example" >&2
    exit 1
  fi
  value="$(openssl rand -hex "$bytes")"
  # In a file, so the value isn't visible in the list of processes
  printf 's/^%s=.*/%s=%s/\n' "$name" "$name" "$value" > "$temporary.sed"
  sed -i -f "$temporary.sed" "$temporary"
}

set_random SECRET_KEY 32
set_random POSTGRES_PASSWORD 24
set_random REDIS_PASSWORD 24
set_random S3_ACCESS_KEY 10
set_random S3_SECRET_KEY 20
set_random METRICS_TOKEN 24
set_random GRAFANA_ADMIN_PASSWORD 16

mv "$temporary" "$target"
echo "Created $target"
