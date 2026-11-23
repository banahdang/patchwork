#!/usr/bin/env bash
# PATCHWORK - convert today's captures on the Mac (blur on CPU, HD-24/HD-29).
# Run in Terminal:   bash ~/Claude/PATCHWORK_data/_code/mac_convert.sh
# 1) checks plan (dry run)  2) asks y/N  3) converts + blurs (raw stays on this Mac)
# 4) validates every session  5) opens the preview images for you to check the blur boxes
set -euo pipefail

D="$HOME/Claude/PATCHWORK_data"
CODE="$D/_code/patchwork"
PY="$HOME/.patchwork-venv/bin/python"
INBOX="$D/sessions/_inbox"
OUT="$D/sessions"
LOG="$D/eval_reports/convert_$(date +%Y%m%d_%H%M%S).log"

[ -x "$PY" ] || { echo "Run mac_blur_setup.sh first (environment missing)."; exit 1; }
[ -f "$D/admin/contributors.json" ] || {
  mkdir -p "$D/admin"; cp "$CODE/recon/io/contributors.example.json" "$D/admin/contributors.json"
  echo "Created $D/admin/contributors.json from the example. Open it, set your p-... ID and consent values, then run again."
  exit 1; }
cd "$CODE"

echo "== 1/4 plan (nothing is written)"
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --dry-run --blur-device cpu | tee "$LOG"
read -r -p "Convert now? Blur takes about 7 minutes per 60-second video. [y/N] " ok
[ "${ok:-N}" = "y" ] || { echo "Stopped. Nothing written."; exit 0; }

echo "== 2/4 convert + blur (CPU)"
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --blur-device cpu 2>&1 | tee -a "$LOG"

echo "== 3/4 validate"
"$PY" contracts/validate.py --recursive "$OUT" 2>&1 | tail -20 | tee -a "$LOG"

echo "== 4/4 previews (check every red blur box on the first sessions)"
find "$OUT" -path "*/derived/preview_*/preview.png" -newer "$LOG" 2>/dev/null | while IFS= read -r f; do open "$f"; done
echo "Log: $LOG"
echo "If the blur looks right, tell Claude: 'converted, blur checked'. Claude records the blur confirmation (7-day deletion window starts)."
