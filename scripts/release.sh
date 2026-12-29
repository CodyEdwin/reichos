#!/usr/bin/env bash
# Validate and describe the local ReichOS release artifacts.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
VERSION="$(cat VERSION)"
mkdir -p out build/logs

echo "==> running test suite"
./scripts/test.sh > build/logs/release-tests.log 2>&1
tail -3 build/logs/release-tests.log

ISO="$(ls -t iso/reichos-*.iso 2>/dev/null | head -1 || true)"
if [ -z "$ISO" ]; then
  echo "error: no ISO found in iso/; run scripts/build-iso.sh first" >&2
  exit 1
fi
if [ ! -f iso/SHA256SUMS ]; then
  ( cd iso && sha256sum ./*.iso > SHA256SUMS )
fi
( cd iso && sha256sum -c SHA256SUMS )

python3 - "$VERSION" "$ISO" "$ROOT" <<'PY'
import hashlib, json, os, subprocess, sys, time
from pathlib import Path

version, iso_rel, root = sys.argv[1], sys.argv[2], Path(sys.argv[3])
iso = Path(iso_rel) if Path(iso_rel).is_absolute() else root / iso_rel

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

commit = None
if (root / ".git").exists():
    try:
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        commit = None

packages = []
for pkg in sorted((root / "repo" / "x86_64").glob("*.pkg.tar.zst")):
    packages.append({"name": pkg.name, "sha256": sha256(pkg), "size": pkg.stat().st_size})

manifest = {
    "distro": "ReichOS",
    "version": version,
    "codename": "Genesis",
    "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    "git_commit": commit,
    "iso": {"file": str(iso.relative_to(root)), "size": iso.stat().st_size, "sha256": sha256(iso)},
    "repo_db": {
        "file": "repo/x86_64/reichos.db",
        "sha256": sha256(root / "repo" / "x86_64" / "reichos.db") if (root / "repo" / "x86_64" / "reichos.db").is_file() else None,
    },
    "packages": packages,
    "checksums": "iso/SHA256SUMS",
}
out = root / "out" / "release-manifest.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(manifest, indent=2) + "\n")
print("wrote", out)
PY

cp -f iso/SHA256SUMS out/SHA256SUMS
echo "Release manifest: out/release-manifest.json"
