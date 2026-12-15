#!/usr/bin/env bash
# Pack the code an open-data Hugging Face Job needs into patchwork/... inside a tar.gz (T-013).
#
#   bash tools/open_data/make_bundle.sh [OUT.tar.gz]        # default /tmp/pw_bundle.tar.gz
#
# Contents: contracts/ recon/ tools/open_data/ tools/gt_lidar/ (code; gt_lidar is imported by the synthetic
# self test) + BUNDLE_INFO.txt (git commit, dirty files, sha256 list). Working tree state, NOT a commit:
# BUNDLE_INFO lists uncommitted files so the run can be traced.
# Refuses (exit 3) when: a file looks like a secret (tokens, private keys, .env), user media / capture data
# appears outside contracts/examples/ (synthetic fixtures), or the bundle is over 25 MB.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${1:-/tmp/pw_bundle.tar.gz}"
MAX_MB="${MAX_MB:-25}"
INCLUDE=(contracts recon tools/open_data tools/gt_lidar)
EXCLUDES=(--exclude=__pycache__ --exclude=.pytest_cache --exclude='*.pyc' --exclude=node_modules --exclude=.git
          --exclude='tools/gt_lidar/data' --exclude='tools/gt_lidar/cache' --exclude='*.laz' --exclude='*.las'
          --exclude='recon/eval/server/mac/verda.env' --exclude='*.env' --exclude='.env*')

cd "$ROOT"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/patchwork"
tar -cf - "${EXCLUDES[@]}" "${INCLUDE[@]}" | tar -xf - -C "$STAGE/patchwork"

fail=0
# 1. secrets (names and contents)
names=$(cd "$STAGE/patchwork" && find . -type f \( -name '*.pem' -o -name '*.key' -o -name 'id_rsa*' -o -name 'id_ed25519*' \
        -o -name '*deploy*key*' -o -name 'credentials*' -o -name '.netrc' -o -name '*.env' \) | head)
if [ -n "$names" ]; then echo "REFUSED: secret-like file names:"; echo "$names"; fail=1; fi
# minified third-party viewer bundles are skipped (base64 runs look like AWS key ids); they are built from report/viewer_src
hits=$(grep -rIlE --exclude='*.bundle.js' 'hf_[A-Za-z0-9]{30,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{32,}' \
       "$STAGE/patchwork" 2>/dev/null | sed "s,$STAGE/patchwork/,," || true)
# the scanner's own pattern lines are not secrets
hits=$(printf '%s\n' "$hits" | grep -v -e '^tools/open_data/make_bundle.sh$' -e '^tools/open_data/tests/test_open_data.py$' -e '^$' || true)
if [ -n "$hits" ]; then echo "REFUSED: secret-like content in:"; echo "$hits"; fail=1; fi
# 2. user data: media / captures only allowed as synthetic contract fixtures
media=$(cd "$STAGE/patchwork" && find . -type f \( -iname '*.mov' -o -iname '*.mp4' -o -iname '*.heic' -o -iname '*.gpx' -o -iname '*.zip' \
        -o -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.dng' \) ! -path './contracts/examples/*' \
        ! -path './recon/eval/report/*' | head)
if [ -n "$media" ]; then echo "REFUSED: media outside contracts/examples (user data?):"; echo "$media"; fail=1; fi
if (cd "$STAGE/patchwork" && find . -path '*PATCHWORK_data*' -o -path '*/_inbox/*' -o -path '*/sessions/se-malmo/*' ! -path './contracts/examples/*' | grep -v '^./contracts/examples/' | grep -q .); then
  echo "REFUSED: capture store paths (PATCHWORK_data, _inbox, sessions/) outside contracts/examples"; fail=1
fi
[ "$fail" -eq 0 ] || exit 3

{
  echo "patchwork bundle for Hugging Face Jobs (T-013), built $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "git HEAD: $(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo none)"
  echo "uncommitted files in the bundled folders:"
  git -C "$ROOT" status --porcelain -- "${INCLUDE[@]}" 2>/dev/null | sed 's/^/  /' || true
  echo "file sha256 (first 12 hex):"
  (cd "$STAGE/patchwork" && find . -type f ! -name BUNDLE_INFO.txt | sort | xargs sha256sum | awk '{print "  " substr($1,1,12) "  " $2}')
} > "$STAGE/patchwork/BUNDLE_INFO.txt"

tar -czf "$OUT" -C "$STAGE" patchwork
MB=$(awk -v b="$(stat -c %s "$OUT")" 'BEGIN{printf "%.1f", b/1048576}')
if awk -v m="$MB" -v x="$MAX_MB" 'BEGIN{exit !(m>x)}'; then echo "REFUSED: bundle is $MB MB > $MAX_MB MB"; rm -f "$OUT"; exit 3; fi
echo "bundle: $OUT ($MB MB, $(tar -tzf "$OUT" | grep -vc '/$') files) sha256 $(sha256sum "$OUT" | cut -c1-16)"
