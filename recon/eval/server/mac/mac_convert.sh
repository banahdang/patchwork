#!/usr/bin/env bash
# PATCHWORK - convert today's captures on the Mac (blur on CPU, HD-24/HD-29).
# Run in Terminal:   bash ~/Claude/PATCHWORK_data/_code/mac_convert.sh [extra ingest options]
#   extra options are passed to recon.io.ingest EXCEPT --allow-* and --accept-warnings: those are never applied to all lines (T-015).
#   A line stopped by a risk warning (R_AREA_FAR, R_GPX_CLOCK_SUSPECT, R_ROTATION_CONTENT, other risks) is listed after the first
#   conversion and you are asked y/N for THAT line only; the matching option is then used for that one memo file.
#   (A capture file without a memo line is never converted here: add its memo line.)
# 1) checks plan (dry run)  2) asks y/N  3) converts + blurs (raw stays on this Mac)  3b) asks per stopped line
# 4) validates every session  5) makes the FIXED blur review sheet (20 random + 5 low-confidence frames per session),
# opens it, and for EACH session asks Q1 (sample looked at, no readable face/plate) and Q2 (picture upright); only a session
# with two y gets a confirmation record (T-014b / T-015).
set -euo pipefail

D="$HOME/Claude/PATCHWORK_data"
CODE="$D/_code/patchwork"
PY="$HOME/.patchwork-venv/bin/python"
INBOX="$D/sessions/_inbox"
OUT="$D/sessions"
LOG="$D/eval_reports/convert_$(date +%Y%m%d_%H%M%S).log"
EXTRA=(); BLANKET=()
for a in "$@"; do
  case "$a" in
    --allow-*|--accept-warnings) BLANKET+=("$a") ;;
    *) EXTRA+=("$a") ;;
  esac
done
if [ "${#BLANKET[@]}" -gt 0 ]; then
  echo "NOTE: ${BLANKET[*]} is NOT applied to all lines any more. You will be asked about each stopped line separately."
fi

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
  echo "   Fix the memo / GPX; for a STOPPED line you can decide line by line after the first conversion."
fi
PLAN_JSON="$(mktemp -t pw_plan.XXXXXX)"
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --dry-run --json --blur-device cpu ${EXTRA[@]+"${EXTRA[@]}"} > "$PLAN_JSON" 2>>"$LOG" || true
read -r -p "Convert the lines that are OK now? Blur takes about 7 minutes per 60-second video. [y/N] " ok
[ "${ok:-N}" = "y" ] || { echo "Stopped. Nothing written."; exit 0; }

echo "== 2/5 convert + blur (CPU)"
set +e
"$PY" -m recon.io.ingest --inbox "$INBOX" --out "$OUT" --blur-device cpu ${EXTRA[@]+"${EXTRA[@]}"} 2>&1 | tee -a "$LOG"
CONV_RC=${PIPESTATUS[0]}
set -e

echo "== 2b/5 stopped lines (each one is decided separately)"
STOPPED_TSV="$(mktemp -t pw_stopped.XXXXXX)"
"$PY" - "$PLAN_JSON" > "$STOPPED_TSV" <<'PYEOF'
import json, sys
HARD = {"R_AREA_FAR": "--allow-area-far", "R_GPX_CLOCK_SUSPECT": "--allow-gpx-clock-suspect", "R_ROTATION_CONTENT": "--allow-upside-down"}
try:
    rows = json.load(open(sys.argv[1]))
except Exception:
    rows = []
for r in rows:
    if r.get("status") != "stopped":
        continue
    risks = [f for f in r.get("findings", []) if f.get("level") == "risk"]
    flags = sorted({HARD[f["code"]] for f in risks if f["code"] in HARD})
    if any(f["code"] not in HARD for f in risks):
        flags.append("--accept-warnings")
    msg = "; ".join(f"[{f['code']}] {f['message']}" for f in risks).replace("\t", " ").replace("\n", " ")
    print("\t".join([r["line"], " ".join(flags), msg]))
PYEOF
if [ ! -s "$STOPPED_TSV" ]; then
  echo "No stopped line."
else
  while IFS=$'\t' read -r -u 3 line flags msg; do
    day="${line%%/*}"; file="${line#*/}"
    echo
    echo "STOPPED  $line"
    echo "   $msg"
    echo "   If you convert it anyway the options used for THIS line only are: ${flags:-none}"
    read -r -p "   You looked at the file / GPX / area= and want this line converted? [y/N] " yn
    if [ "${yn:-N}" = "y" ]; then
      set +e
      # shellcheck disable=SC2086  # $flags is a short list of fixed option names, split on purpose
      "$PY" -m recon.io.ingest --inbox "$INBOX/$day" --out "$OUT" --only "$file" --blur-device cpu ${EXTRA[@]+"${EXTRA[@]}"} $flags 2>&1 | tee -a "$LOG"
      LINE_RC=${PIPESTATUS[0]}
      set -e
      [ "$LINE_RC" -eq 0 ] || echo "   (this line exited with status $LINE_RC, see above)"
    else
      echo "   skipped: $line stays unconverted."
    fi
  done 3< "$STOPPED_TSV"
fi
rm -f "$PLAN_JSON" "$STOPPED_TSV"

echo "== 3/5 validate"
"$PY" contracts/validate.py --recursive "$OUT" 2>&1 | tail -20 | tee -a "$LOG"

echo "== 4/5 blur review sheets: 20 random + 5 lowest-confidence frames per session (the sample is fixed by the session id)"
SHEET_OUT="$("$PY" -m recon.io.blur_confirm --sessions "$OUT" --sheet all 2>&1 | tee -a "$LOG")"
SHEETS_TSV="$(mktemp -t pw_sheets.XXXXXX)"
echo "$SHEET_OUT" | awk '/^SHEET / && $NF ~ /sample_sheet\.png$/ {print $2 "\t" $NF}' > "$SHEETS_TSV"
if [ ! -s "$SHEETS_TSV" ]; then
  echo "No session needs a blur confirmation."
else
  echo "Look at EVERY tile of each sheet: orange frame = lowest detector confidence. Red boxes are blurred areas."
  echo "You are asked about each session separately; a session with a 'no' stays unconfirmed (export and push stay blocked for it)."
  while IFS=$'\t' read -r -u 3 label f; do
    echo
    echo "---- session $label"
    open "$f"
    read -r -p "Q1  $label: you looked at EVERY tile; no readable face or licence plate anywhere (also outside the red boxes)? [y/N] " q1
    read -r -p "Q2  $label: the picture stands upright in every tile (not upside down / mirrored)? [y/N] " q2
    if [ "${q1:-N}" = "y" ] && [ "${q2:-N}" = "y" ]; then
      "$PY" -m recon.io.purge_raw --sessions "$OUT" --confirm-blur "$label" --sample-viewed --preview-upright --confirmed-by mac_convert 2>&1 | tee -a "$LOG"
      echo "$label: blur confirmed. The 7-day deletion window for its originals has started."
    else
      echo "$label: NOT confirmed. Re-convert it (or tell Claude what you saw). Export and push stay blocked for this session."
    fi
  done 3< "$SHEETS_TSV"
fi
rm -f "$SHEETS_TSV"
echo "== 5/5 done"
echo "Log: $LOG"
if [ "${CONV_RC:-0}" -ne 0 ]; then
  echo "NOTE: the first conversion exited with status $CONV_RC: some line was stopped/failed or a capture file has no memo line (stopped lines were asked about above; see the log)."
fi
