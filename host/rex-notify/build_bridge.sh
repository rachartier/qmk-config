#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CC="${CC:-x86_64-w64-mingw32-gcc}"

if ! command -v "$CC" >/dev/null 2>&1; then
    echo "error: MinGW-w64 C compiler not found ($CC); install mingw-w64" >&2
    exit 1
fi

"$CC" -O2 -Wall -Wextra -Werror \
    -o "$SCRIPT_DIR/rex-bridge.exe" \
    "$SCRIPT_DIR/rex_bridge.c" \
    -lhid -lsetupapi -luser32
chmod +x "$SCRIPT_DIR/rex-bridge.exe"
echo "Built $SCRIPT_DIR/rex-bridge.exe"
