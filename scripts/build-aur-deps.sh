#!/usr/bin/env bash
# Build the two AUR icon packages required by the Athena Sweet design.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
OUT="$ROOT/build/pkgs"
LOGS="$ROOT/build/logs"
AUR="$ROOT/build/aur"
mkdir -p "$OUT" "$LOGS" "$AUR"

if [ "$(id -u)" -eq 0 ]; then
  echo "error: build AUR packages as a regular user, not root" >&2
  exit 1
fi

for pkg in candy-icons-git sweet-folders-icons-git; do
  if ls "$OUT/${pkg}-"*.pkg.tar.zst >/dev/null 2>&1; then
    echo "==> $pkg already built in build/pkgs"
    continue
  fi
  echo "==> fetching and building $pkg from AUR"
  if [ ! -d "$AUR/$pkg/.git" ]; then
    git clone --depth 1 "https://aur.archlinux.org/$pkg.git" "$AUR/$pkg"
  fi
  (
    cd "$AUR/$pkg"
    PKGDEST="$OUT" makepkg -f --nodeps --noconfirm > "$LOGS/makepkg-$pkg.log" 2>&1
  ) || {
    echo "error: failed to build $pkg (see build/logs/makepkg-$pkg.log)" >&2
    tail -20 "$LOGS/makepkg-$pkg.log" >&2
    exit 1
  }
done
ls -lh "$OUT"/candy-icons-git-*.pkg.tar.zst "$OUT"/sweet-folders-icons-git-*.pkg.tar.zst
