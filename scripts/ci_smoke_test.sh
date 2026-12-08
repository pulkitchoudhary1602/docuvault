#!/usr/bin/env bash
# Waits for docker-compose.stack.yml, and then uses the app like a browser would: through nginx.
# Needs curl, jq and openssl. Creates a user and a document, so don't run it in production.
set -euo pipefail

cd "$(dirname "$0")/.."
export COMPOSE_FILE=docker-compose.stack.yml

WEB=http://127.0.0.1:8080
API="$WEB/api"
START_SECONDS=240  # for the services to become healthy
PROCESS_SECONDS=120  # for the worker to process the document

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

step() { echo "--- $*"; }

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

# curl that fails on HTTP errors, shows nothing else, and never hangs
request() { curl --fail --silent --show-error --max-time 30 "$@"; }

services="$(docker compose config --services)"

# Prints the services that aren't ready. "migrate" is ready when it has ended without an error.
unready_services() {
  local ready name
  # One object per service, or (older versions) a list of them
  ready="$(docker compose ps -a --format json | jq -rs 'flatten[] | select(
      (.Service == "migrate" and .State == "exited" and .ExitCode == 0)
      or .Health == "healthy"
    ) | .Service')" || ready=""
  for name in $services; do
    grep -qxF "$name" <<< "$ready" || echo "$name"
  done
}

step "Waiting for the services"
deadline=$((SECONDS + START_SECONDS))
while true; do
  unready="$(unready_services)"
  [[ -n "$unready" ]] || break
  ((SECONDS < deadline)) || fail "not ready after $START_SECONDS seconds: ${unready//$'\n'/ }"
  sleep 3
done
echo "All ready after $SECONDS seconds"

step "Web app"
request --output "$work/index.html" "$WEB/"
grep -q '<div id="root">' "$work/index.html" || fail "the page is not the web app"

step "Health"
request "$API/health" | jq -e '.status == "ok"' > /dev/null || fail "not alive"
request "$API/health/ready" | jq -e '.status == "ok"' > /dev/null || fail "not ready"

step "Metrics are not public"
code="$(curl --silent --max-time 30 --output /dev/null --write-out '%{http_code}' "$API/metrics")"
[[ "$code" == 404 ]] || fail "expected 404, but got $code"

step "Register and log in"
email="smoke-$(openssl rand -hex 6)@example.com"
password="$(openssl rand -hex 16)"
jq -n --arg email "$email" --arg password "$password" '{$email, $password}' > "$work/user"
request -H "Content-Type: application/json" --data "@$work/user" --output /dev/null \
  "$API/auth/register"
request --data-urlencode "username=$email" --data-urlencode "password=$password" \
  "$API/auth/login" > "$work/login"
jq -er '"Authorization: Bearer " + .access_token' "$work/login" > "$work/auth"

step "Upload"
# A word that can't be found by accident: random, and only letters
word="smoke$(openssl rand -hex 8 | tr '0-9' 'g-p')"
printf 'This document is about %s and nothing else.\n' "$word" > "$work/document.txt"
request -H "@$work/auth" -F "file=@$work/document.txt;type=text/plain" \
  "$API/documents" > "$work/document.json"
id="$(jq -er .id "$work/document.json")"

step "Waiting for the worker"
deadline=$((SECONDS + PROCESS_SECONDS))
while true; do
  status="$(request -H "@$work/auth" "$API/documents/$id" | jq -er .status)"
  case "$status" in
    ready) break ;;
    failed) fail "the document could not be processed" ;;
  esac
  ((SECONDS < deadline)) || fail "still $status after $PROCESS_SECONDS seconds"
  sleep 2
done

step "Search"
request -H "@$work/auth" "$API/search?q=$word" > "$work/search"
jq -e --arg id "$id" 'any(.results[]; .document_id == $id)' "$work/search" > /dev/null \
  || fail "the document was not found"

step "Download"
url="$(request -H "@$work/auth" "$API/documents/$id/download" | jq -er .url)"
request --output "$work/downloaded.txt" "$url"
cmp "$work/document.txt" "$work/downloaded.txt" || fail "the file has changed"

step "Everything works"
