#!/usr/bin/env bash
# Looks for known vulnerabilities in requirements.txt, except those in .pip-audit-ignore.
set -euo pipefail

cd "$(dirname "$0")/.."

ignore=()
while read -r id _; do  # whatever follows the id is the reason
  [[ -z "$id" || "$id" == "#"* ]] || ignore+=(--ignore-vuln "$id")
done < <(tr -d '\r' < .pip-audit-ignore)

# Everything is pinned in the file, so pip doesn't have to find out what to install.
pip-audit --requirement requirements.txt --no-deps --disable-pip "${ignore[@]}"
