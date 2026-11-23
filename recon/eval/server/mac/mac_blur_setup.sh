#!/usr/bin/env bash
# PATCHWORK - macOS blur setup + speed test (HD-22 option A: run natively on the Mac).
# Run in Terminal:   bash ~/Claude/PATCHWORK_data/_code/mac_blur_setup.sh
# What it does (raw footage never leaves this Mac):
#   1. checks Apple Silicon + Homebrew, installs python@3.12 and ffmpeg if missing
#   2. creates ~/.patchwork-venv and installs the hash-pinned EgoBlur environment
#   3. runs the blur selftest on CPU and on the Apple GPU (MPS), saves the timings
# Result file: ~/Claude/PATCHWORK_data/eval_reports/blur_speed_mac.txt  (Claude reads it)
set -euo pipefail

D="$HOME/Claude/PATCHWORK_data"
CODE="$D/_code/patchwork"
VENV="$HOME/.patchwork-venv"
OUT="$D/eval_reports/blur_speed_mac.txt"
mkdir -p "$D/eval_reports"

say() { printf '\n== %s\n' "$*"; }

say "1/4 checks"
[ "$(uname -m)" = "arm64" ] || { echo "This script expects an Apple Silicon Mac (arm64)."; exit 1; }
[ -d "$CODE/recon" ] || { echo "Code not found at $CODE. Tell Claude: '_code missing'."; exit 1; }
[ -f "$D/models/blur/ego_blur_face_gen2.jit" ] && [ -f "$D/models/blur/ego_blur_lp_gen2.jit" ] \
  || { echo "EgoBlur .jit files not found in $D/models/blur"; exit 1; }
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is not installed. Install it from https://brew.sh (one command), then run this script again."
  exit 1
fi

say "2/4 python 3.12 + ffmpeg (Homebrew)"
brew list python@3.12 >/dev/null 2>&1 || brew install python@3.12
brew list ffmpeg      >/dev/null 2>&1 || brew install ffmpeg
PY="$(brew --prefix python@3.12)/bin/python3.12"
"$PY" --version; ffmpeg -version | head -1

say "3/4 environment (~1 GB, a few minutes the first time)"
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q --require-hashes -r "$CODE/recon/requirements-egoblur.lock"

say "4/4 blur selftest (CPU, then Apple GPU)"
cd "$CODE"
{
  echo "# PATCHWORK blur speed on this Mac - $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "# $(sysctl -n machdep.cpu.brand_string 2>/dev/null) / $(sysctl -n hw.ncpu) cores / $(( $(sysctl -n hw.memsize) / 1073741824 )) GB"
  for dev in cpu mps; do
    echo "--- device: $dev"
    "$VENV/bin/python" -m recon.privacy.selftest --backend egoblur --blur-device "$dev" \
      --models-dir "$D/models/blur" --assets "$D/models/blur/test_assets" --frames 5 2>&1 || echo "(device $dev failed)"
  done
} | tee "$OUT"

say "done - results saved to $OUT"
echo "Tell Claude: 'blur speed measured'."
