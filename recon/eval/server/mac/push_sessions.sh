#!/usr/bin/env bash
# Mac -> GPU server: blurred EXPORT copies only (HD-12), plus the ground-truth LiDAR (T-004).
#
#   bash push_sessions.sh                       # every session under PATCHWORK_data/export
#   bash push_sessions.sh se-malmo/20261208_iph13mini_001 es-sapobla/20261210_iph13mini_002
#   bash push_sessions.sh --no-gt               # skip gt_lidar
#
# Refuses to send anything unless every session passes recon/eval/server/push_guard.py (HD-12).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/_common.sh
source "$HERE/_common.sh"

SRC="$PATCHWORK_DATA/export"
GT=1
IDS=()
for arg in "$@"; do
  case "$arg" in
    --no-gt) GT=0 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) IDS+=("$arg") ;;
  esac
done

[ -d "$SRC" ] || { echo "ERROR: $SRC not found. Make the export first: python -m recon.io.export --sessions \$D/sessions --out \$D/export --all" >&2; exit 1; }

# HD-12 guard: per session, the export manifest CONTENT (sha256), blur flags + blur_report, the person's blur confirmation for
# exactly that blur report (T-014b, admin/blur_confirmations.json), contract 1.2.1, and an extension whitelist (jpg/png/csv/json/txt).
# Any violation stops the whole push before ssh/rsync.
if ! (cd "$REPO_ROOT" && PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PW_PY" -m recon.eval.server.push_guard "$SRC" "${IDS[@]+"${IDS[@]}"}" --confirmations "$PATCHWORK_DATA/admin/blur_confirmations.json"); then
  exit 2
fi

$SSH_CMD "$REMOTE" "mkdir -p $REMOTE_PW/data/sessions $REMOTE_PW/data/gt_lidar"
if [ ${#IDS[@]} -eq 0 ]; then
  echo "sending all sessions in $SRC"
  rsync -av -e "$SSH_CMD" --exclude '.partial/' --exclude 'export_manifest.json' "$SRC/" "$REMOTE:$REMOTE_PW/data/sessions/"
else
  for id in "${IDS[@]}"; do
    [ -d "$SRC/$id" ] || { echo "ERROR: $SRC/$id not found" >&2; exit 1; }
    region="${id%%/*}"
    $SSH_CMD "$REMOTE" "mkdir -p $REMOTE_PW/data/sessions/$region"
    rsync -av -e "$SSH_CMD" "$SRC/$id" "$REMOTE:$REMOTE_PW/data/sessions/$region/"
  done
fi

if [ "$GT" -eq 1 ] && [ -d "$PATCHWORK_DATA/gt_lidar" ]; then
  for d in "$PATCHWORK_DATA"/gt_lidar/*/; do
    region="$(basename "$d")"
    ls "$d"clip/*_enu.la[sz] >/dev/null 2>&1 || continue
    echo "sending ground truth $region (ENU clip + meta.json + attribution.json)"
    $SSH_CMD "$REMOTE" "mkdir -p $REMOTE_PW/data/gt_lidar/$region/clip"
    rsync -av -e "$SSH_CMD" "$d"clip/*_enu.la[sz] "$REMOTE:$REMOTE_PW/data/gt_lidar/$region/clip/"
    rsync -av -e "$SSH_CMD" "$d"meta.json "$d"attribution.json "$REMOTE:$REMOTE_PW/data/gt_lidar/$region/" 2>/dev/null || true
  done
fi
echo "done. On the server: bash $REMOTE_PW/patchwork/recon/eval/server/run_batch.sh"
