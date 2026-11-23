#!/usr/bin/env bash
# Evaluate every session under $PW_SESSIONS with every method; results to $PW_REPORTS.
#
#   bash run_batch.sh                         # phase-1 models, 15/30/60 s, reference SfM if missing
#   bash run_batch.sh --with-b2               # + B2 (SfM + 3DGS 30k, 60 s only; ~20 min/session)
#   bash run_batch.sh --b1 FF-VG              # B1 initialised from the selected model (after model selection)
#   bash run_batch.sh --phase2                # + AnySplat (needs bootstrap.sh --phase2)
#   bash run_batch.sh --only se-malmo/20261208_iph13mini_001 --durations 30
#   bash run_batch.sh --methods FF-VG --ttpo split   # rc4 sensitivity (TTPO off is the default)
#   bash run_batch.sh --resume                # keep finished runs (after a stop or a spot eviction)
#
# Run it inside tmux so a dropped SSH connection does not stop it:  tmux new -s eval  (detach: Ctrl-b d)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/config.sh
source "$HERE/config.sh"

METHODS="FF-MA,FF-DA3,FF-VG,FF-PI3"
DURATIONS="15,30,60"
EXTRA=()
ONLY=""
TAG="batch-$(date -u +%Y%m%dT%H%M)"
while [ $# -gt 0 ]; do
  case "$1" in
    --methods) METHODS="$2"; shift 2 ;;
    --durations) DURATIONS="$2"; shift 2 ;;
    --with-b2) METHODS="$METHODS,B2"; shift ;;
    --b1) METHODS="$METHODS,B1"; EXTRA+=(--b1-init "$2"); shift 2 ;;
    --phase2) METHODS="$METHODS,FF-AS"; shift ;;
    --ttpo) EXTRA+=(--ttpo "$2"); shift 2 ;;
    --only) ONLY="$2"; shift 2 ;;
    --tag) TAG="$2"; shift 2 ;;
    --resume) EXTRA+=(--skip-existing); shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done

PY="$PW_VENVS/ff/bin/python"
[ -x "$PY" ] || die "env ff missing: run bootstrap.sh first"
[ -d "$PW_REPO/recon/eval" ] || die "repo missing at $PW_REPO"
SRC="$PW_SESSIONS"
[ -n "$ONLY" ] && SRC="$PW_SESSIONS/$ONLY"
[ -e "$SRC" ] || die "no sessions at $SRC (push them from the Mac with push_sessions.sh)"

# HD-12 guard: never evaluate anything that still carries raw media
if find "$SRC" -path '*/raw/*' -type f ! -name raw_manifest.json | grep -q .; then
  die "raw media found under $SRC/*/raw/ - only blurred export copies may be on the server (HD-12)"
fi

cd "$PW_REPO"
export PYTHONPATH="$PW_REPO${PYTHONPATH:+:$PYTHONPATH}"
"$PY" "$HERE/costlog.py" start --tag "$TAG" --dir "$PW_REPORTS/costlog"
trap '"$PY" "$HERE/costlog.py" stop --tag "$TAG" --dir "$PW_REPORTS/costlog"' EXIT

log "batch $TAG: methods=$METHODS durations=$DURATIONS sessions=$SRC"
GT_ARGS=()
[ -d "$PW_GT" ] && GT_ARGS=(--gt-root "$PW_GT")
"$PY" -m recon.eval run --sessions "$SRC" --out "$PW_REPORTS" --methods "$METHODS" --durations "$DURATIONS" \
  --run-sfm "${GT_ARGS[@]}" "${EXTRA[@]}" 2>&1 | tee -a "$PW_REPORTS/run_${TAG}.log"

log "report"
"$PY" -m recon.eval report --results "$PW_REPORTS" --out "$PW_REPORTS/report.html" --duration 30 || log "WARNING: report failed"
"$PY" "$HERE/costlog.py" now --dir "$PW_REPORTS/costlog"
cat <<EOF

Done. Results: $PW_REPORTS (results.csv, report.html, one folder per session).
Next on the Mac:  bash pull_results.sh
Then DELETE the instance in the Verda console (tick its volumes too) unless more batches follow today.
EOF
