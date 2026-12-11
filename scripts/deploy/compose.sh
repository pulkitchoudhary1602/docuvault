#!/usr/bin/env bash
# "docker compose" for production, with the right files and settings. For example:
#   bash scripts/deploy/compose.sh ps
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

if [[ ! -f .env.production ]]; then
  echo "There's no .env.production. Make one with: bash scripts/deploy/gen_secrets.sh DOMAIN" >&2
  exit 1
fi

exec docker compose --env-file .env.production \
  -f docker-compose.stack.yml -f docker-compose.prod.yml "$@"
