#!/usr/bin/env bash
# PATCHWORK - convert today's captures on the Mac (blur on CPU, HD-24/HD-29).
# Run in Terminal:   bash ~/Claude/PATCHWORK_data/_code/mac_convert.sh [extra ingest options]
#   extra options are passed to recon.io.ingest, e.g. after you CHECKED the warning:
#     --allow-area-far  --allow-gpx-clock-suspect  --allow-upside-down  --allow-unreferenced  --accept-warnings
# 1) checks plan (dry run)  2) asks y/N  3) converts + blurs (raw stays on this Mac)
# 4) validates every session  5) makes the FIXED blur review sheet (20 random + 5 low-confidence frames per session),
# opens it, and records your blur confirmation only after you answer the two questions (T-014b).
set -euo pipefail

D="$HOME/Claude/PATCHWORK_data"
CODE="$D/_code/patchwork"
PY="$HOME/.patchwork-venv/bin/python"
INBOX="$D/sessions/_inbox"
OUT="$D/sessions"
LOG="$D/eval_reports/convert_$(date +%Y%m%d_%H%M%S).log"
EXTRA=("$@")

[ -x "$PY" ] || { echo "Run mac_blur_setup.sh first (environment missing)."; exit 1; }
[ -f "$D/admin/contributors.json" ] || {
  mkdir -p "$D/admin"; cp "$CODE/recon/io/contributors.example.json" "$D/admin/contributors.json"
  echo "Created $D/admin/contributors.json from the example. Open it, set your p-... ID and consent values, then run again."
  exit 1; }
mkdir -p "$D/eval_reports"
cd "$CODE"

echo "== 1/5 plan (nothing is written)"
# exit status 1 = something is stopped / failed / a capture file has no memo line: show it, do not abort the script here
set +e
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --dry-run --blur-device cpu ${EXTRA[@]+"${EXTRA[@]}"} | tee "$LOG"
PLAN_RC=${PIPESTATUS[0]}
set -e
if [ "$PLAN_RC" -ne 0 ]; then
  echo
  echo "!! The plan has problems (STOPPED / FAILED / UNREFERENCED lines above). Those captures will NOT be converted."
  echo "   Fix the memo / GPX, or after checking add the matching option to this command (see the top of this script)."
fi
read -r -p "Convert the lines that are OK now? Blur takes about 7 minutes per 60-second video. [y/N] " ok
[ "${ok:-N}" = "y" ] || { echo "Stopped. Nothing written."; exit 0; }

echo "== 2/5 convert + blur (CPU)"
set +e
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --blur-device cpu ${EXTRA[@]+"${EXTRA[@]}"} 2>&1 | tee -a "$LOG"
CONV_RC=${PIPESTATUS[0]}
set -e

echo "== 3/5 validate"
"$PY" contracts/validate.py --recursive "$OUT" 2>&1 | tail -20 | tee -a "$LOG"

echo "== 4/5 blur review sheets: 20 random + 5 lowest-confidence frames per session (the sample is fixed by the session id)"
SHEET_OUT="$("$PY" -m recon.io.blur_confirm --sessions "$OUT" --sheet all 2>&1 | tee -a "$LOG")"
SHEETS=$(echo "$SHEET_OUT" | sed -n 's/^SHEET .* \([^ ]*sample_sheet\.png\)$/\1/p')
if [ -z "$SHEETS" ]; then
  echo "No session needs a blur confirmation."
else
  echo "$SHEETS" | while IFS= read -r f; do open "$f"; done
  echo "Look at EVERY tile: orange frame = lowest detector confidence. Red boxes are blurred areas."
  read -r -p "Q1  No readable face or licence plate anywhere in the sheets (also outside the red boxes)? [y/N] " q1
  read -r -p "Q2  The picture stands upright in every tile (not upside down / mirrored)? [y/N] " q2
  if [ "${q1:-N}" = "y" ] && [ "${q2:-N}" = "y" ]; then
    "$PY" -m recon.io.purge_raw --sessions "$OUT" --confirm-blur all --sample-viewed --preview-upright --confirmed-by mac_convert 2>&1 | tee -a "$LOG"
    echo "Blur confirmed. The 7-day deletion window for the originals has started."
  else
    echo "Not confirmed. Re-convert the session (or tell Claude what you saw). Export and push stay blocked until a confirmation exists."
  fi
fi
echo "== 5/5 done"
echo "Log: $LOG"
if [ "${CONV_RC:-0}" -ne 0 ]; then
  echo "NOTE: the converter exited with status $CONV_RC: some line was stopped/failed or a capture file has no memo line (see the log)."
fi
