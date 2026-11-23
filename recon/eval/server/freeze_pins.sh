#!/usr/bin/env bash
# Freeze the upstream commits that the last bootstrap actually used (R5 / QA K2).
# Run on the server AFTER the first run passed the checklist (F-01..F-10); commit the result in the repo:
#   bash freeze_pins.sh            # writes server/pins.env from eval_reports/_env/upstream_commits.txt
# config.sh reads pins.env, so the next bootstrap checks out exactly these commits.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/config.sh
source "$HERE/config.sh"
SRC="$PW_REPORTS/_env/upstream_commits.txt"
[ -s "$SRC" ] || die "$SRC not found or empty: run bootstrap.sh first"
OUT="$HERE/pins.env"
{
  echo "# Frozen upstream commits ($(date -u +%Y-%m-%d)); made by freeze_pins.sh from $SRC"
  while read -r name commit _url; do
    case "$name" in
      map-anything) var=PIN_MAPANYTHING ;;
      vggt) var=PIN_VGGT ;;
      Pi3) var=PIN_PI3 ;;
      Depth-Anything-3) var=PIN_DA3 ;;
      AnySplat) var=PIN_ANYSPLAT ;;
      spz) var=PIN_SPZ ;;
      *) continue ;;
    esac
    echo "$var=$commit"
  done < "$SRC"
} > "$OUT"
cat "$OUT"
echo "written: $OUT (commit it with the repo)"
