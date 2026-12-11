#!/usr/bin/env bash
# Run this once, on the server. Makes .env.production: a copy of .env.production.example with the
# domain and new random secrets, which only this user can read.
#
#   bash scripts/deploy/gen_secrets.sh DOMAIN [file]
#
# It never replaces an existing file (the database keeps its old password), and prints no secrets.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "$*" >&2
  exit 1
}

[[ $# -ge 1 ]] || fail "Usage: bash scripts/deploy/gen_secrets.sh DOMAIN   (like 203-0-113-7.sslip.io)"
domain="$1"
target="${2:-.env.production}"
label='[a-z0-9]([a-z0-9-]*[a-z0-9])?'
[[ "$domain" =~ ^($label\.)+[a-z][a-z0-9-]*[a-z0-9]$ ]] \
  || fail "Not a domain: use lower case, and no https:// or slashes"
[[ "$domain" != app.* ]] || fail "Leave out the \"app.\", it's added automatically"
[[ ! -e "$target" ]] || fail "$target exists already, not touching it"
command -v openssl > /dev/null || fail "openssl is missing"

umask 077  # only this user may read the files
temporary="$(mktemp "$target.XXXXXX")"
trap 'rm -f -- "$temporary" "$temporary.sed"' EXIT

tr -d '\r' < .env.production.example > "$temporary"

set_value() {
  local name="$1" value="$2"
  grep -q "^$name=\$" "$temporary" || fail "$name should be in .env.production.example, and empty"
  # In a file, so that the value isn't visible in the list of processes
  printf 's/^%s=$/%s=%s/\n' "$name" "$name" "$value" > "$temporary.sed"
  sed -i -f "$temporary.sed" "$temporary"
}

set_random() {
  local value
  value="$(openssl rand -hex "$2")"
  [[ ${#value} -eq $((2 * $2)) ]] || fail "openssl didn't work"
  set_value "$1" "$value"
}

set_value DOMAIN "$domain"
set_random SECRET_KEY 32
set_random POSTGRES_PASSWORD 24
set_random REDIS_PASSWORD 24
set_random S3_ACCESS_KEY 10
set_random S3_SECRET_KEY 20
set_random METRICS_TOKEN 24
set_random GRAFANA_ADMIN_PASSWORD 16
set_random REGISTRATION_INVITE_CODE 8

chmod 600 "$temporary"
mv "$temporary" "$target"
echo "Created $target. Keep a copy of it in a safe place that isn't this server."
