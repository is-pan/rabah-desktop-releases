#!/usr/bin/env bash
# Before publishing Rabah Desktop <version>: the website must already have its notes, readable from
# the app's window (another origin). The update prompt opens them as soon as the release is out.
set -euo pipefail
version="${1:?usage: check-changelog.sh <version> [url]}"
url="${2:-https://www.rabah.ai/changelog.md}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
status="$(curl -sS --retry 2 --connect-timeout 10 --max-time 30 -H 'Origin: rabah://app' \
  -D "$work/headers" -o "$work/changelog.md" -w '%{http_code}' "$url")"
if [[ "$status" != 200 ]]; then
  printf '%s answered %s\n' "$url" "$status" >&2
  exit 1
fi
if ! tr -d '\r' <"$work/headers" | grep -Eqi '^access-control-allow-origin: *(\*|rabah://app)$'; then
  printf '%s does not let the app read it (no Access-Control-Allow-Origin)\n' "$url" >&2
  exit 1
fi
if ! grep -Eq "^## ${version//./\\.} - [0-9]{4}-[0-9]{2}-[0-9]{2}$" "$work/changelog.md"; then
  printf '%s has no notes for %s\n' "$url" "$version" >&2
  exit 1
fi
printf 'Changelog has notes for %s\n' "$version"
