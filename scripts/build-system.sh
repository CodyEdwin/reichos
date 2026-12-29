#!/usr/bin/env bash
# Build all ReichOS system binaries (Rust CLIs/daemons + C GTK 3 GUIs) into build/bin.
# No Python is compiled, installed, or required by any of these binaries.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
export PATH="$HOME/.cargo/bin:$PATH"
mkdir -p "$ROOT/build/bin"

echo "==> building Rust binaries (offline)"
(cd "$ROOT/rust" && cargo build --release --offline --quiet)
for bin in rpkg reichos-agentd reichosctl reichos-mcp reichos-installer reich-theme; do
  install -m 755 "$ROOT/rust/target/release/$bin" "$ROOT/build/bin/$bin"
done

echo "==> building C GTK 3 front-ends"
CFLAGS_GTK="$(pkg-config --cflags gtk+-3.0 json-c)"
LIBS_GTK="$(pkg-config --libs gtk+-3.0 json-c)"
gcc -O2 -Wall -Wno-deprecated-declarations -Wno-format-truncation $CFLAGS_GTK "$ROOT/c/installer_gui.c" -o "$ROOT/build/bin/reichos-installer-gui" $LIBS_GTK
gcc -O2 -Wall $CFLAGS_GTK "$ROOT/c/theme_gui.c" -o "$ROOT/build/bin/reich-theme-manager" $LIBS_GTK
chmod 755 "$ROOT/build/bin"/*
ls -1 "$ROOT/build/bin"
