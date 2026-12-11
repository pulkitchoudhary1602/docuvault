#!/usr/bin/env bash
# Backs up the database, and with --files the uploaded files too:
#
#   bash scripts/deploy/backup.sh           takes seconds, and nobody notices
#   bash scripts/deploy/backup.sh --files   the app is offline until it's done
#
# In ~/docuvault-backups (or BACKUP_DIR). The newest 7 of each kind are kept (or BACKUP_KEEP).
# How to copy them off the server and restore them: docs/deployment.md
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

BACKUP_DIR="${BACKUP_DIR:-$HOME/docuvault-backups}"
BACKUP_KEEP="${BACKUP_KEEP:-7}"
VOLUME=docuvault-prod_rustfs_data

dc() { bash scripts/deploy/compose.sh "$@"; }

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

[[ $# -eq 0 || "$*" == --files ]] || fail "the only option is --files"
[[ "$BACKUP_KEEP" =~ ^[1-9][0-9]*$ ]] || fail "BACKUP_KEEP must be a number above 0"

umask 077  # only this user may read the backups
mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
database="$BACKUP_DIR/database-$stamp.dump"
files="$BACKUP_DIR/files-$stamp.tar.gz"
stopped=false

clean_up() {
  rm -f -- "$database.part" "$files.part"
  if [[ "$stopped" == true ]]; then
    dc start rustfs worker web
  fi
}
trap clean_up EXIT

# Deletes all but the newest. Their names begin with the date, so they are sorted by age.
rotate() {
  local all=("$@") i
  for ((i = 0; i < ${#all[@]} - BACKUP_KEEP; i++)); do
    rm -f -- "${all[i]}"
  done
}

if [[ "${1:-}" == --files ]]; then
  # The database and the files must fit together, and files must not change while they are copied.
  echo "Stopping the app"
  stopped=true
  dc stop web worker
fi

# The single quotes are right: these are the variables of the container.
# shellcheck disable=SC2016
dc exec -T postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' \
  < /dev/null > "$database.part"
dc exec -T postgres pg_restore --list < "$database.part" > /dev/null || fail "the backup is damaged"
mv "$database.part" "$database"
echo "Created $database"

if [[ "${1:-}" == --files ]]; then
  docker volume inspect "$VOLUME" > /dev/null || fail "there is no volume $VOLUME"
  # Any image with tar will do, and this one is already here.
  image="$(docker inspect --format '{{.Config.Image}}' "$(dc ps -q postgres)")"
  dc stop rustfs
  docker run --rm --network none --entrypoint tar -v "$VOLUME:/data:ro" "$image" \
    -C /data -czf - . > "$files.part"
  gzip --test "$files.part" || fail "the backup is damaged"
  mv "$files.part" "$files"
  echo "Created $files"
fi

shopt -s nullglob
rotate "$BACKUP_DIR"/database-*.dump
rotate "$BACKUP_DIR"/files-*.tar.gz
