#!/usr/bin/env bash
# Verify rpkg against the real Arch Linux and Athena repositories.
set -euo pipefail
cd "$(dirname "$0")/.."
work="${1:-build/test-real}"
mkdir -p "$work/root"
conf="$work/rpkg.conf"
cat > "$conf" <<'EOF'
[options]
DBPath = /var/lib/rpkg
CacheDir = /var/cache/rpkg/pkg
LogFile = /var/log/rpkg.log
PacmanDB = none
Architecture = x86_64

[core]
Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch

[athena]
Server = https://hub.athenaos.org/$repo/os/$arch
EOF

run() { ./bin/rpkg --config "$conf" --root "$work/root" "$@"; }

echo "== syncing real repositories =="
run -Sy

echo "== Arch core: search/info =="
run -Ss '^bash$' | grep -q '^core/bash '
run -Si bash | grep -q '^Name.*: bash$'
run -Si bash | grep -q '^Repository.*: core$'

echo "== Athena: search/info =="
run -Ss '^athena-sweetdark-design$' | grep -q '^athena/athena-sweetdark-design '
run -Si athena-sweetdark-design | grep -q 'athena-purple-base'
run -Si athena-graphite-design | grep -q '^Repository.*: athena$'

echo "real-repository checks passed"
