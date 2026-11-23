#!/usr/bin/env bash
# Rebuild vendor/viewer.bundle.js (one self-contained ES module: three + Spark + viewer.js).
# Needs Node/npm and network once. Pinned versions; licences copied to vendor/LICENSES.txt.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="$(mktemp -d)"
cp "$HERE/viewer.js" "$WORK/"
cd "$WORK"
npm init -y >/dev/null
npm install --silent --no-audit --no-fund three@0.187.0 @sparkjsdev/spark@2.4.0 esbuild@0.25
npx esbuild viewer.js --bundle --format=esm --minify --legal-comments=none --outfile="$HERE/../vendor/viewer.bundle.js"
{
  echo "viewer.bundle.js contains three.js r187 and @sparkjsdev/spark 2.4.0 (both MIT)."
  echo; echo "===== three.js ====="; cat node_modules/three/LICENSE
  echo; echo "===== @sparkjsdev/spark ====="; cat node_modules/@sparkjsdev/spark/LICENSE* 2>/dev/null || echo "MIT (see package.json)"
} > "$HERE/../vendor/LICENSES.txt"
rm -rf "$WORK"
echo "built: $HERE/../vendor/viewer.bundle.js"
