#!/usr/bin/env bash
# GPU server -> Mac: results into PATCHWORK_data/eval_reports/ (JSON, CSV, renders, SPZ, report.html, cost log).
#
#   bash pull_results.sh            # without the large gaussians.ply files
#   bash pull_results.sh --with-ply
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/_common.sh
source "$HERE/_common.sh"
EXCL=(--exclude '_stage_*/' --exclude '*/method_out/gaussians.ply')
[ "${1:-}" = "--with-ply" ] && EXCL=(--exclude '_stage_*/')
DST="$PATCHWORK_DATA/eval_reports"
mkdir -p "$DST"
rsync -av -e "$SSH_CMD" "${EXCL[@]}" "$REMOTE:$REMOTE_PW/data/eval_reports/" "$DST/"
echo
echo "results: $DST/results.csv   page: $DST/report.html (open in a browser)"
if command -v python3 >/dev/null; then
  python3 "$HERE/../costlog.py" total --dir "$DST" || true
fi
echo "Reminder: delete the Verda instance (and tick its volumes) when you are done - a shut-down instance keeps billing."
