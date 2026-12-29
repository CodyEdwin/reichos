"""rpkg local package database with two-way pacman local DB mirroring."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from .config import Config
from .models import (
    PkgMeta,
    local_desc_to_meta,
    meta_to_local_desc,
    meta_to_pacman_files,
    parse_blocks,
    parse_pacman_files,
)

ALPM_DB_VERSION = "9"
DB_JSON_VERSION = 1


# ---------------------------------------------------------------------------
# pacman local database helpers
# ---------------------------------------------------------------------------


def _entry_name(meta: PkgMeta) -> str:
    return f"{meta.name}-{meta.version}"


def _entry_package_name(entry: Path) -> str | None:
    desc = entry / "desc"
    if not desc.is_file():
        return None
    try:
        blocks = parse_blocks(desc.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    vals = blocks.get("NAME") or []
    return vals[0] if vals else None


def import_pacman_packages(cfg: Config) -> dict[str, PkgMeta]:
    """Read packages installed in pacman's local database (if available)."""
    local_dir = cfg.pacman_local
    if local_dir is None or not local_dir.is_dir():
        return {}
    packages: dict[str, PkgMeta] = {}
    for entry in sorted(local_dir.iterdir()):
        if not entry.is_dir():
            continue
        desc = entry / "desc"
        if not desc.is_file():
            continue
        try:
            meta = local_desc_to_meta(desc.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if not meta.name or not meta.version:
            continue
        files_path = entry / "files"
        if files_path.is_file():
            try:
                files, backup = parse_pacman_files(
                    files_path.read_text(encoding="utf-8", errors="replace")
                )
                meta.files = files
                meta.backup = backup
            except OSError:
                pass
        install_path = entry / "install"
        if install_path.is_file():
            try:
                meta.install_script = install_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        meta.repo = meta.repo or "pacman"
        meta.mirror = True
        # If duplicate entries exist, prefer the most recently installed one.
        old = packages.get(meta.name)
        if old is None or meta.install_date >= old.install_date:
            packages[meta.name] = meta
    return packages


def remove_pacman_entries(cfg: Config, name: str, keep_version: str | None = None) -> None:
    local_dir = cfg.pacman_local
    if local_dir is None or not local_dir.is_dir():
        return
    for entry in list(local_dir.iterdir()):
        if not entry.is_dir():
            continue
        pkgname = _entry_package_name(entry)
        if pkgname != name:
            continue
        if keep_version is not None and entry.name == f"{name}-{keep_version}":
            continue
        shutil.rmtree(entry, ignore_errors=True)


def write_pacman_entry(cfg: Config, meta: PkgMeta) -> None:
    """Create/update the pacman local DB entry so `pacman -Q` sees the package."""
    local_dir = cfg.pacman_local
    if local_dir is None:
        return
    local_dir.mkdir(parents=True, exist_ok=True)
    version_file = local_dir / "ALPM_DB_VERSION"
    if not version_file.exists():
        version_file.write_text(ALPM_DB_VERSION + "\n", encoding="utf-8")
    remove_pacman_entries(cfg, meta.name, keep_version=meta.version)
    final = local_dir / _entry_name(meta)
    if final.is_dir():
        shutil.rmtree(final, ignore_errors=True)
    tmp = local_dir / f".{meta.name}.rpkg-tmp"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / "desc").write_text(meta_to_local_desc(meta), encoding="utf-8")
    (tmp / "files").write_text(meta_to_pacman_files(meta), encoding="utf-8")
    if meta.install_script:
        (tmp / "install").write_text(meta.install_script, encoding="utf-8")
    tmp.replace(final)


# ---------------------------------------------------------------------------
# rpkg local database
# ---------------------------------------------------------------------------


class LocalDB:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.path = cfg.local_dir / "db.json"
        self.packages: dict[str, PkgMeta] = {}
        self._dirty = False
        self.load()

    # -- persistence --------------------------------------------------------
    def load(self) -> None:
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                for name, entry in data.get("packages", {}).items():
                    meta = PkgMeta.from_dict(entry)
                    self.packages[name] = meta
            except (OSError, ValueError, TypeError):
                self.packages = {}
        self.reconcile_pacman()

    def save(self) -> None:
        self.cfg.local_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": DB_JSON_VERSION,
            "updated": int(time.time()),
            "packages": {name: meta.to_dict() for name, meta in sorted(self.packages.items())},
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)
        self._dirty = False

    # -- pacman reconciliation ---------------------------------------------
    def reconcile_pacman(self) -> None:
        """Import packages installed by pacman and drop ones pacman removed."""
        if self.cfg.pacman_local is None:
            return
        local_dir = self.cfg.pacman_local
        if not local_dir.is_dir():
            return
        pacman_pkgs = import_pacman_packages(self.cfg)
        for name, pmeta in pacman_pkgs.items():
            current = self.packages.get(name)
            if current is None or current.version != pmeta.version:
                # Preserve explicit/dependency reason from rpkg when only the
                # version changed via a pacman upgrade? Pacman's reason wins.
                self.packages[name] = pmeta
                self._dirty = True
        for name in list(self.packages):
            meta = self.packages[name]
            if meta.mirror and name not in pacman_pkgs:
                del self.packages[name]
                self._dirty = True
        if self._dirty:
            self.save()

    def mark_dirty(self) -> None:
        self._dirty = True

    # -- mutation helpers ---------------------------------------------------
    def add(self, meta: PkgMeta, *, mirror: bool = True) -> None:
        self.packages[meta.name] = meta
        self._dirty = True
        if mirror:
            write_pacman_entry(self.cfg, meta)
        self.save()

    def remove(self, name: str) -> None:
        self.packages.pop(name, None)
        self._dirty = True
        remove_pacman_entries(self.cfg, name)
        self.save()

    # -- queries ------------------------------------------------------------
    def get(self, name: str) -> PkgMeta | None:
        return self.packages.get(name)

    def all(self) -> list[PkgMeta]:
        return sorted(self.packages.values(), key=lambda m: m.name)

    def owner_of(self, rel_path: str) -> PkgMeta | None:
        rel = rel_path.strip()
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.lstrip("/")
        for meta in self.packages.values():
            for entry in meta.files:
                if entry.rstrip("/") == rel:
                    return meta
        return None

    def file_owners(self) -> dict[str, PkgMeta]:
        owners: dict[str, PkgMeta] = {}
        for meta in self.packages.values():
            for entry in meta.files:
                owners[entry] = meta
                owners[entry.rstrip("/")] = meta
        return owners
