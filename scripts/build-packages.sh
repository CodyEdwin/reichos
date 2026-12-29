#!/usr/bin/env bash
# Build all first-party ReichOS packages with makepkg into build/pkgs.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
OUT="$ROOT/build/pkgs"
LOGS="$ROOT/build/logs"
mkdir -p "$OUT" "$LOGS"

if [ "$(id -u)" -eq 0 ]; then
  echo "error: build packages as a regular user, not root (makepkg refuses root)" >&2
  exit 1
fi

for dir in packages/*/; do
  [ -f "$dir/PKGBUILD" ] || continue
  name="$(basename "$dir")"
  echo "==> building $name"
  (
    cd "$dir"
    PKGDEST="$OUT" makepkg -f --nodeps --noconfirm > "$LOGS/makepkg-$name.log" 2>&1
  ) || {
    echo "error: package build failed: $name (see build/logs/makepkg-$name.log)" >&2
    tail -20 "$LOGS/makepkg-$name.log" >&2
    exit 1
  }
done

echo "==> built packages:"
ls -lh "$OUT"/*.pkg.tar.zst | sed 's|.*/||'
