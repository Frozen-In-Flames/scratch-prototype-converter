#!/usr/bin/env bash
# Fetch the official raylib 5.5 Linux release used to compile converted
# projects. The converter itself is Python standard library only; raylib is
# needed only to build and run the emitted C++.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p third_party
cd third_party
if [ ! -d raylib-5.5_linux_amd64 ]; then
  curl -sL -o raylib.tar.gz \
    https://github.com/raysan5/raylib/releases/download/5.5/raylib-5.5_linux_amd64.tar.gz
  tar xzf raylib.tar.gz --no-same-owner || true
fi
echo "raylib ready: third_party/raylib-5.5_linux_amd64"
