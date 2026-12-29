#!/usr/bin/env bash
# Populate repo/x86_64 with all built packages and regenerate reichos.db using rpkg.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
SRC="$ROOT/build/pkgs"
DEST="$ROOT/repo/x86_64"
mkdir -p "$DEST"

shopt -s nullglob
pkgs=("$SRC"/*.pkg.tar.zst)
if [ "${#pkgs[@]}" -eq 0 ]; then
  echo "error: no packages in build/pkgs; run scripts/build-packages.sh first" >&2
  exit 1
fi
# Copy only the newest package file for each package name.
declare -A newest=()
for pkg in "${pkgs[@]}"; do
  base="$(basename "$pkg")"
  name="${base%%-[0-9]*}"
  # Package names may contain digits/dashes; parse from .PKGINFO instead.
  pname="$(tar -xOf "$pkg" .PKGINFO 2>/dev/null | awk -F' = ' '$1=="pkgname"{print $2; exit}')"
  [ -n "$pname" ] || pname="$name"
  newest["$pname"]="$pkg"
done
rm -f "$DEST"/*.pkg.tar.zst "$DEST"/*.db "$DEST"/*.db.tar.gz "$DEST"/*.files*
for pname in "${!newest[@]}"; do
  cp -f "${newest[$pname]}" "$DEST/"
done
cd "$DEST"
../../bin/rpkg repo-add reichos.db ./*.pkg.tar.zst
ls -lh reichos.db reichos.db.tar.gz reichos-*.pkg.tar.zst | sed 's/  */ /g'
