#!/bin/sh
# Makes hf-hub.js again out of the published packages:  sh live/app/vendor/build_hf_hub.sh <new folder>
# Nothing is changed in them: one file is made because a browser cannot load "@huggingface/xetchunk-wasm" by its bare name.
set -eu
out=$(mkdir -p "$1" && cd "$1" && pwd); here=$(cd "$(dirname "$0")" && pwd); cd "$out"
get() { npm pack "$1@$2" >/dev/null 2>&1; echo "$3  $4" | sha256sum -c - >/dev/null; mkdir -p "$5"; tar xzf "$4" -C "$5" --strip-components=1; }
get @huggingface/hub 2.19.1 75e3785724103fcfbce4766d2d56dc9abf6fb67629e37c2afc566dd74506c193 huggingface-hub-2.19.1.tgz node_modules/@huggingface/hub
get @huggingface/xetchunk-wasm 0.2.0 49d8dc09cedc53df38d0b271303505831ca2cbbb9abd172b11f9e7a06e7ad098 huggingface-xetchunk-wasm-0.2.0.tgz node_modules/@huggingface/xetchunk-wasm
get @huggingface/blake3-jit 0.0.2 22e0b1129e4f76b1f27131006618ca24a36ee144a6c2faa9179bf863d8c64d3e huggingface-blake3-jit-0.0.2.tgz node_modules/@huggingface/blake3-jit
get gearhash-jit 1.0.2 8cfa841b5679808df75993142529552edde9392ce18a36777de0d527c85bf7e7 gearhash-jit-1.0.2.tgz node_modules/gearhash-jit
get @esbuild/linux-x64 0.28.2 9573bb2233aab0f9ea7647d5cca9726113cc1768de61d66b17267f4db84488f6 esbuild-linux-x64-0.28.2.tgz esbuild
echo "export { commitIter } from './node_modules/@huggingface/hub/dist/browser/index.mjs';" > entry.mjs
./esbuild/bin/esbuild entry.mjs --bundle --platform=browser --target=es2022 --format=esm --log-level=warning --outfile=hf-hub.js
sha256sum hf-hub.js; cmp hf-hub.js "$here/hf-hub.js" && echo same
