"""Data model and package/repository metadata helpers for rpkg."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field, fields
from pathlib import Path

META_FILES = {".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL", ".CHANGELOG"}
PKG_EXTENSIONS = (".pkg.tar.zst", ".pkg.tar.xz", ".pkg.tar.gz", ".pkg.tar.bz2", ".pkg.tar")


class PackageError(RuntimeError):
    pass


@dataclass
class PkgMeta:
    name: str
    version: str
    desc: str = ""
    arch: str = "any"
    filename: str = ""
    csize: int = 0
    sha256: str = ""
    depends: list[str] = field(default_factory=list)
    provides: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    license: list[str] = field(default_factory=list)
    url: str = ""
    builddate: int = 0
    packager: str = ""
    base: str = ""
    installed_size: int = 0
    repo: str = ""
    reason: int = 0  # 0 = explicit, 1 = dependency
    files: list[str] = field(default_factory=list)
    backup: dict[str, str] = field(default_factory=dict)  # path -> md5 of packaged file
    install_date: int = 0
    install_script: str = ""
    mirror: bool = True

    @property
    def explicit(self) -> bool:
        return self.reason == 0

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict) -> "PkgMeta":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    def copy(self) -> "PkgMeta":
        return PkgMeta.from_dict(self.to_dict())


# ---------------------------------------------------------------------------
# .PKGINFO / .INSTALL helpers
# ---------------------------------------------------------------------------


def read_package_member(pkg_path: str | Path, member: str) -> str | None:
    """Read a metadata member from a package archive, or None if absent."""
    path = str(pkg_path)
    names = [member]
    if not member.startswith("./"):
        names.append("./" + member)
    cmds: list[list[str]] = []
    for name in names:
        cmds.append(["tar", "-xOf", path, name])
        if path.endswith(".zst"):
            cmds.append(["tar", "--zstd", "-xOf", path, name])
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True)
        except OSError:
            continue
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
        # GNU tar exits 2 for "not found in archive"; other failures may be
        # compression related, so the second attempt is useful either way.
    return None


def parse_pkginfo(text: str) -> dict:
    info: dict = {"depends": [], "provides": [], "conflicts": [], "replaces": [],
                  "groups": [], "license": [], "backup": [], "optdepends": []}
    multi = {
        "depend": "depends",
        "optdepend": "optdepends",
        "provides": "provides",
        "conflict": "conflicts",
        "replaces": "replaces",
        "group": "groups",
        "license": "license",
        "backup": "backup",
    }
    single = {
        "pkgname": "name", "pkgver": "version", "pkgdesc": "desc", "url": "url",
        "builddate": "builddate", "packager": "packager", "size": "installed_size",
        "arch": "arch", "pkgbase": "base",
    }
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (p.strip() for p in line.split("=", 1))
        if key in multi:
            info[multi[key]].append(value)
        elif key in single:
            target = single[key]
            if target in ("builddate", "installed_size"):
                try:
                    info[target] = int(value)
                except ValueError:
                    info[target] = 0
            else:
                info[target] = value
    if "name" not in info or not info.get("version"):
        raise PackageError("invalid package: missing pkgname/pkgver in .PKGINFO")
    return info


def read_package_meta(pkg_path: str | Path, repo: str = "local") -> PkgMeta:
    pkg_path = Path(pkg_path)
    if not pkg_path.is_file():
        raise PackageError(f"package file not found: {pkg_path}")
    pkginfo = read_package_member(pkg_path, ".PKGINFO")
    if pkginfo is None:
        raise PackageError(f"not a valid package archive (no .PKGINFO): {pkg_path}")
    info = parse_pkginfo(pkginfo)
    script = read_package_member(pkg_path, ".INSTALL") or ""
    meta = PkgMeta(
        name=info["name"],
        version=info["version"],
        desc=info.get("desc", ""),
        arch=info.get("arch", "any"),
        filename=pkg_path.name,
        csize=pkg_path.stat().st_size,
        sha256=sha256_file(pkg_path),
        depends=info["depends"],
        provides=info["provides"],
        conflicts=info["conflicts"],
        replaces=info["replaces"],
        groups=info["groups"],
        license=info["license"],
        url=info.get("url", ""),
        builddate=info.get("builddate", 0),
        packager=info.get("packager", ""),
        base=info.get("base", info["name"]),
        installed_size=info.get("installed_size", 0),
        repo=repo,
        backup={normalize_rel(p): "" for p in info["backup"]},
        install_script=script,
    )
    return meta


# ---------------------------------------------------------------------------
# Repository / local database desc & files format
# ---------------------------------------------------------------------------


def parse_blocks(text: str) -> dict[str, list[str]]:
    """Parse pacman's %KEY%\\nvalue... blocks."""
    result: dict[str, list[str]] = {}
    key: str | None = None
    for line in text.splitlines():
        if len(line) >= 2 and line.startswith("%") and line.endswith("%"):
            key = line[1:-1].strip()
            result.setdefault(key, [])
        elif line.strip() == "":
            key = None
        elif key is not None:
            result[key].append(line)
    return result


def format_blocks(items: list[tuple[str, list[str]]]) -> str:
    out: list[str] = []
    for key, values in items:
        if values is None:
            continue
        out.append(f"%{key}%")
        out.extend(str(v) for v in values)
        out.append("")
    return "\n".join(out) + ("\n" if out else "")


def meta_to_repo_desc(meta: PkgMeta) -> str:
    items: list[tuple[str, list[str]]] = [
        ("FILENAME", [meta.filename]),
        ("NAME", [meta.name]),
        ("BASE", [meta.base or meta.name]),
        ("VERSION", [meta.version]),
        ("DESC", [meta.desc]),
        ("CSIZE", [str(meta.csize)]),
        ("ISIZE", [str(meta.installed_size)]),
        ("SHA256SUM", [meta.sha256]),
        ("URL", [meta.url] if meta.url else []),
        ("ARCH", [meta.arch]),
        ("BUILDDATE", [str(meta.builddate)]),
        ("PACKAGER", [meta.packager] if meta.packager else []),
        ("LICENSE", meta.license),
        ("GROUPS", meta.groups),
        ("DEPENDS", meta.depends),
        ("PROVIDES", meta.provides),
        ("CONFLICTS", meta.conflicts),
        ("REPLACES", meta.replaces),
    ]
    return format_blocks(items)


def repo_desc_to_meta(text: str, repo: str = "") -> PkgMeta:
    b = parse_blocks(text)

    def one(key: str, default: str = "") -> str:
        vals = b.get(key) or []
        return vals[0] if vals else default

    def integer(key: str) -> int:
        try:
            return int(one(key, "0"))
        except ValueError:
            return 0

    return PkgMeta(
        name=one("NAME"),
        version=one("VERSION"),
        desc=one("DESC"),
        arch=one("ARCH", "any"),
        filename=one("FILENAME"),
        csize=integer("CSIZE"),
        sha256=one("SHA256SUM"),
        depends=list(b.get("DEPENDS", [])),
        provides=list(b.get("PROVIDES", [])),
        conflicts=list(b.get("CONFLICTS", [])),
        replaces=list(b.get("REPLACES", [])),
        groups=list(b.get("GROUPS", [])),
        license=list(b.get("LICENSE", [])),
        url=one("URL"),
        builddate=integer("BUILDDATE"),
        packager=one("PACKAGER"),
        base=one("BASE"),
        installed_size=integer("ISIZE"),
        repo=repo,
    )


def meta_to_local_desc(meta: PkgMeta) -> str:
    items: list[tuple[str, list[str]]] = [
        ("NAME", [meta.name]),
        ("VERSION", [meta.version]),
        ("BASE", [meta.base or meta.name]),
        ("DESC", [meta.desc]),
        ("URL", [meta.url] if meta.url else []),
        ("ARCH", [meta.arch]),
        ("BUILDDATE", [str(meta.builddate)]),
        ("INSTALLDATE", [str(meta.install_date)]),
        ("PACKAGER", [meta.packager] if meta.packager else []),
        ("SIZE", [str(meta.installed_size)]),
        ("REASON", [str(meta.reason)]),
        ("LICENSE", meta.license),
        ("VALIDATION", ["none"]),
        ("REPLACES", meta.replaces),
        ("DEPENDS", meta.depends),
        ("PROVIDES", meta.provides),
        ("CONFLICTS", meta.conflicts),
    ]
    return format_blocks(items)


def local_desc_to_meta(text: str) -> PkgMeta:
    b = parse_blocks(text)

    def one(key: str, default: str = "") -> str:
        vals = b.get(key) or []
        return vals[0] if vals else default

    def integer(key: str) -> int:
        try:
            return int(one(key, "0"))
        except ValueError:
            return 0

    return PkgMeta(
        name=one("NAME"),
        version=one("VERSION"),
        desc=one("DESC"),
        arch=one("ARCH", "any"),
        depends=list(b.get("DEPENDS", [])),
        provides=list(b.get("PROVIDES", [])),
        conflicts=list(b.get("CONFLICTS", [])),
        replaces=list(b.get("REPLACES", [])),
        license=list(b.get("LICENSE", [])),
        url=one("URL"),
        builddate=integer("BUILDDATE"),
        install_date=integer("INSTALLDATE"),
        packager=one("PACKAGER"),
        base=one("BASE"),
        installed_size=integer("SIZE"),
        reason=integer("REASON"),
    )


def meta_to_pacman_files(meta: PkgMeta) -> str:
    files = sorted(set(meta.files))
    items: list[tuple[str, list[str]]] = [("FILES", files)]
    backup_lines = [f"{path}\t{digest}" for path, digest in sorted(meta.backup.items()) if digest]
    if backup_lines:
        items.append(("BACKUP", backup_lines))
    return format_blocks(items)


def parse_pacman_files(text: str) -> tuple[list[str], dict[str, str]]:
    b = parse_blocks(text)
    files = list(b.get("FILES", []))
    backup: dict[str, str] = {}
    for line in b.get("BACKUP", []):
        if "\t" in line:
            path, digest = line.split("\t", 1)
            backup[normalize_rel(path)] = digest.strip()
        else:
            backup[normalize_rel(line)] = ""
    return files, backup


# ---------------------------------------------------------------------------
# Hashing / paths
# ---------------------------------------------------------------------------


def normalize_rel(path: str) -> str:
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path: str | Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_package_file(path: str | Path) -> bool:
    return str(path).endswith(PKG_EXTENSIONS)


def extract_package(pkg_path: str | Path, dest: str | Path) -> None:
    """Extract a package archive (without metadata files) into dest."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    cmd = ["tar", "-xf", str(pkg_path), "-C", str(dest)]
    for meta_file in sorted(META_FILES):
        cmd.extend(["--exclude", meta_file, "--exclude", "./" + meta_file])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise PackageError(f"failed to extract {pkg_path}: {r.stderr.strip()}")


def list_tree(root: str | Path) -> list[str]:
    """Return package file entries: directories end with '/', files don't."""
    root = Path(root)
    entries: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir
        for d in sorted(dirnames):
            rel = f"{rel_dir}/{d}" if rel_dir else d
            full = Path(dirpath) / d
            if full.is_symlink():
                entries.append(rel)
            else:
                entries.append(rel + "/")
        for f in sorted(filenames):
            rel = f"{rel_dir}/{f}" if rel_dir else f
            entries.append(rel)
    return sorted(entries)


def extract_pkginfo_only(pkg_path: str | Path) -> str:
    data = read_package_member(pkg_path, ".PKGINFO")
    if data is None:
        raise PackageError(f"not a valid package archive: {pkg_path}")
    return data


def split_dep(dep: str) -> tuple[str, str, str]:
    """Split 'name>=1.0' into ('name', '>=', '1.0')."""
    m = re.match(r"^([^<>=]+?)(>=|<=|=|>|<)(.+)$", dep.strip())
    if m:
        return m.group(1).strip(), m.group(2), m.group(3).strip()
    return dep.strip(), "", ""
