#!/usr/bin/env bash
# Build the ReichOS live ISO with archiso (mkarchiso).
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
PROFILE="$ROOT/profile"
AIROOTFS="$PROFILE/airootfs"
OUT="$ROOT/iso"
WORK="$ROOT/build/iso-work"
LOGS="$ROOT/build/logs"
CACHE="$ROOT/build/pacman-sync-cache"
mkdir -p "$OUT" "$LOGS" "$CACHE"

log() { printf '==> %s\n' "$*"; }

if ! command -v mkarchiso >/dev/null 2>&1; then
  echo "error: mkarchiso not found; install the 'archiso' package (sudo pacman -S archiso)" >&2
  exit 1
fi

# 1. Local package repository ---------------------------------------------------
if [ ! -f "$ROOT/repo/x86_64/reichos.db" ] || [ "${REBUILD_PACKAGES:-0}" = "1" ]; then
  log "building ReichOS packages and local repository"
  "$ROOT/scripts/build-packages.sh"
  "$ROOT/scripts/build-repo.sh"
fi
if ! ls "$ROOT"/repo/x86_64/candy-icons-git-*.pkg.tar.zst >/dev/null 2>&1 \
   || ! ls "$ROOT"/repo/x86_64/sweet-folders-icons-git-*.pkg.tar.zst >/dev/null 2>&1; then
  log "missing Sweet icon dependencies; building AUR packages"
  "$ROOT/scripts/build-aur-deps.sh"
  "$ROOT/scripts/build-repo.sh"
fi
for pkg in reichos-release rpkg reichos-agent reichos-opencode-config reichos-installer reich-theme-manager; do
  ls "$ROOT"/repo/x86_64/${pkg}-*.pkg.tar.zst >/dev/null 2>&1 || {
    echo "error: missing package $pkg in repo/x86_64; run scripts/build-packages.sh && scripts/build-repo.sh" >&2
    exit 1
  }
done

# 2. Stage the live-only overlay (generated, not tracked in git) ----------------
log "staging live overlay: /opt/reichos/repo, /home/reich, pacman sync databases"
cp -f "$ROOT/packages/reichos-release/os-release" "$AIROOTFS/etc/os-release"
ln -sfn /usr/share/zoneinfo/UTC "$AIROOTFS/etc/localtime"
if [ ! -f "$PROFILE/syslinux/splash.png" ]; then
  if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 640 -h 480 "$ROOT/assets/reichos-splash.svg" -o "$PROFILE/syslinux/splash.png"
  else
    echo "error: profile/syslinux/splash.png is missing and rsvg-convert is not available" >&2
    exit 1
  fi
fi
rm -rf "$AIROOTFS/opt/reichos/repo"
mkdir -p "$AIROOTFS/opt/reichos/repo/x86_64"
cp -a "$ROOT"/repo/x86_64/. "$AIROOTFS/opt/reichos/repo/x86_64/"

rm -rf "$AIROOTFS/home/reich"
mkdir -p "$AIROOTFS/home/reich"
cp -a "$AIROOTFS/etc/skel/." "$AIROOTFS/home/reich/"
mkdir -p "$AIROOTFS/home/reich/.config/reichos" "$AIROOTFS/home/reich/Desktop"
chmod 700 "$AIROOTFS/home/reich"
chmod +x "$AIROOTFS"/home/reich/Desktop/*.desktop 2>/dev/null || true

# mkarchiso deletes /var/lib/pacman/sync from the airootfs at build time, so the
# databases are staged under /opt/reichos/pacman-sync and copied into place by
# reichos-live-setup.service at boot (and into installed systems by the installer).
rm -rf "$AIROOTFS/var"
SYNC="$AIROOTFS/opt/reichos/pacman-sync"
mkdir -p "$SYNC"
fetch_db() {
  local name="$1" url="$2"
  local dest="$CACHE/${name}.db"
  if [ ! -s "$dest" ] || [ "${REFRESH_DB:-0}" = "1" ]; then
    log "downloading $name database"
    curl -fsSL --retry 3 --connect-timeout 20 --max-time 240 -o "$dest.tmp" "$url" \
      && mv "$dest.tmp" "$dest" || { rm -f "$dest.tmp"; echo "warning: could not download $name.db" >&2; return 0; }
  fi
  cp -f "$dest" "$SYNC/${name}.db"
}
fetch_db core "https://fastly.mirror.pkgbuild.com/core/os/x86_64/core.db"
fetch_db extra "https://fastly.mirror.pkgbuild.com/extra/os/x86_64/extra.db"
fetch_db athena "https://hub.athenaos.org/athena/os/x86_64/athena.db"

# 3. Build the ISO -------------------------------------------------------------
log "running mkarchiso (log: build/logs/mkarchiso.log)"
sudo rm -rf "$WORK"
sudo -v
if ! sudo mkarchiso -v -w "$WORK" -o "$OUT" "$PROFILE" > "$LOGS/mkarchiso.log" 2>&1; then
  echo "error: mkarchiso failed; last 40 log lines:" >&2
  tail -40 "$LOGS/mkarchiso.log" >&2
  exit 1
fi
ls -lh "$OUT"/*.iso
( cd "$OUT" && sha256sum ./*.iso > SHA256SUMS )
cat "$OUT/SHA256SUMS"
log "ISO build complete"
