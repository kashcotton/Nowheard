#!/bin/sh
set -eu
cd "$(dirname "$0")"
COMMIT=5d2b0058143ae225a7eb9664bba1f7324ab4a098
SUM=2e1741fd7eebd067d44410d089f7616f7283766fe79304d202a6ee94a4f7d365
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
curl -fsSL "https://raw.githubusercontent.com/lieff/minih264/$COMMIT/minih264e.h" -o "$WORK/minih264e.h"
echo "$SUM  $WORK/minih264e.h" | shasum -a 256 -c -
python3 -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install -q ziglang==0.17.1
"$WORK/venv/bin/python" -m ziglang cc -target wasm32-wasi -mexec-model=reactor -O3 -msimd128 \
  -DNDEBUG -fno-sanitize=all -w -I"$WORK" -Wl,--strip-all encode.c -o ../../server/static/encoder/h264.wasm
ls -l ../../server/static/encoder/h264.wasm
