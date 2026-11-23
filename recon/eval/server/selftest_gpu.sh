#!/usr/bin/env bash
# Self test on the GPU server: CPU unit tests (now with LPIPS) + GPU-only checks (F-03..F-12 of the
# first-run checklist). Writes eval_reports/_env/selftest_<UTC>.json. About 10-20 min on an L40S.
#   bash selftest_gpu.sh [--quick]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=SCRIPTDIR/config.sh
source "$HERE/config.sh"
PY="$PW_VENVS/ff/bin/python"
cd "$PW_REPO"
export PYTHONPATH="$PW_REPO${PYTHONPATH:+:$PYTHONPATH}"
STAMP="$(date -u +%Y%m%dT%H%M)"
mkdir -p "$PW_REPORTS/_env"
log "unit tests (contracts + recon/eval, CPU; LPIPS tests run here)"
"$PY" -m pytest -q contracts/tests recon/eval/tests 2>&1 | tail -5 | tee "$PW_REPORTS/_env/pytest_$STAMP.txt"
log "GPU checks"
"$PY" -m recon.eval.server.gpu_checks --work "/tmp/pw_selftest_$STAMP" --report "$PW_REPORTS/_env/selftest_$STAMP.json" "$@"
