"""Repository synchronisation, parsing and repo-add for rpkg."""

from __future__ import annotations

import io
import os
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import Config, RepoConfig, substitute_server
from .models import (
    PackageError,
    PkgMeta,
    meta_to_repo_desc,
    read_package_meta,
    repo_desc_to_meta,
)


class RepoError(RuntimeError):
    pass


def fetch_to_file(url: str, dest: str | Path, timeout: float = 60.0) -> None:
    """Download url to dest atomically (supports http(s)://, file:// and paths)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rpkg-dl-", dir=dest.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            if url.startswith(("http://", "https://")):
                req = urllib.request.Request(url, headers={"User-Agent": "rpkg/0.1 (ReichOS)"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    shutil.copyfileobj(resp, out, length=1024 * 128)
            elif url.startswith("file://"):
                local = urllib.request.url2pathname(urllib.parse.urlparse(url).path)
                with open(local, "rb") as src:
                    shutil.copyfileobj(src, out, length=1024 * 128)
            else:
                with open(url, "rb") as src:
                    shutil.copyfileobj(src, out, length=1024 * 128)
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def parse_db_file(path: str | Path, repo: str = "") -> list[PkgMeta]:
    """Parse a pacman-format .db tar.gz file into package metadata."""
    path = Path(path)
    pkgs: dict[str, PkgMeta] = {}
    try:
        with tarfile.open(path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                parts = member.name.strip("./").split("/")
                if len(parts) == 2 and parts[1] == "desc":
                    fh = tf.extractfile(member)
                    if fh is None:
                        continue
                    text = fh.read().decode("utf-8", "replace")
                    meta = repo_desc_to_meta(text, repo=repo)
                    if meta.name:
                        pkgs[meta.name] = meta
    except (tarfile.TarError, OSError) as exc:
        raise RepoError(f"cannot read repository database {path}: {exc}") from exc
    return list(pkgs.values())


def sync_repo(cfg: Config, repo: RepoConfig, *, quiet: bool = False) -> int:
    """Download one repository database into DBPath/sync and return package count."""
    if not repo.servers:
        raise RepoError(f"repository '{repo.name}' has no Server configured")
    cfg.sync_dir.mkdir(parents=True, exist_ok=True)
    dest = cfg.sync_dir / f"{repo.name}.db"
    last_error: Exception | None = None
    for server in repo.servers:
        base = substitute_server(server, repo.name, cfg.arch).rstrip("/")
        if base.startswith("file://") or "://" not in base:
            # Our local repos place <name>.db directly in the server directory;
            # Arch-style mirrors use <server>/<name>.db as well.
            candidates = [f"{base}/{repo.name}.db", f"{base}/{repo.name}.db.tar.gz"]
        else:
            candidates = [f"{base}/{repo.name}.db", f"{base}/{repo.name}.db.tar.gz"]
        for url in candidates:
            try:
                fetch_to_file(url, dest)
                pkgs = parse_db_file(dest, repo=repo.name)
                if not quiet:
                    print(f" {repo.name} {len(pkgs)}")
                return len(pkgs)
            except Exception as exc:  # noqa: BLE001 - report last error
                last_error = exc
                continue
    raise RepoError(f"failed to synchronize repository '{repo.name}': {last_error}")


def sync_all(cfg: Config, *, quiet: bool = False) -> tuple[int, list[str]]:
    """Sync every configured repo. Returns (failures, messages)."""
    if not quiet:
        print(":: Synchronizing package databases...")
    failures = 0
    messages: list[str] = []
    for repo in cfg.repos:
        try:
            sync_repo(cfg, repo, quiet=quiet)
        except RepoError as exc:
            failures += 1
            msg = f"error: {exc}"
            messages.append(msg)
            if not quiet:
                print(msg, file=sys.stderr)
    return failures, messages


def load_sync_dbs(cfg: Config) -> dict[str, list[PkgMeta]]:
    """Load cached sync databases in configuration order."""
    result: dict[str, list[PkgMeta]] = {}
    for repo in cfg.repos:
        path = cfg.sync_dir / f"{repo.name}.db"
        if not path.is_file():
            continue
        try:
            result[repo.name] = parse_db_file(path, repo=repo.name)
        except RepoError as exc:
            print(f"warning: {exc}", file=sys.stderr)
    return result


def _db_base(path: str | Path) -> Path:
    p = Path(path)
    s = str(p)
    if s.endswith(".db.tar.gz"):
        return Path(s[: -len(".tar.gz")])
    if s.endswith(".db"):
        return p
    return Path(s + ".db")


def repo_add(db_path: str | Path, pkg_files: list[str | Path]) -> int:
    """Add/update packages in a pacman-compatible repository database."""
    base = _db_base(db_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, PkgMeta] = {}
    for candidate in (base, Path(str(base) + ".tar.gz")):
        if candidate.is_file():
            for meta in parse_db_file(candidate):
                existing[meta.name] = meta
            break

    added = 0
    for pkg in pkg_files:
        meta = read_package_meta(pkg, repo="")
        if meta.name in existing:
            old = existing[meta.name]
            print(f":: Replacing {old.name} {old.version} with {meta.name} {meta.version}")
        else:
            print(f":: Adding {meta.name} {meta.version}")
        existing[meta.name] = meta
        added += 1

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as tf:
        for name in sorted(existing):
            meta = existing[name]
            desc = meta_to_repo_desc(meta).encode("utf-8")
            info = tarfile.TarInfo(f"{meta.name}-{meta.version}/desc")
            info.size = len(desc)
            info.mode = 0o644
            info.mtime = int(time.time())
            tf.addfile(info, io.BytesIO(desc))
    data = buf.getvalue()
    for target in (base, Path(str(base) + ".tar.gz")):
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return added


def repo_remove(db_path: str | Path, names: list[str]) -> int:
    base = _db_base(db_path)
    existing: dict[str, PkgMeta] = {}
    for candidate in (base, Path(str(base) + ".tar.gz")):
        if candidate.is_file():
            for meta in parse_db_file(candidate):
                existing[meta.name] = meta
            break
    removed = 0
    for name in names:
        if name in existing:
            del existing[name]
            removed += 1
            print(f":: Removing {name}")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as tf:
        for name in sorted(existing):
            meta = existing[name]
            desc = meta_to_repo_desc(meta).encode("utf-8")
            info = tarfile.TarInfo(f"{meta.name}-{meta.version}/desc")
            info.size = len(desc)
            info.mode = 0o644
            info.mtime = int(time.time())
            tf.addfile(info, io.BytesIO(desc))
    data = buf.getvalue()
    for target in (base, Path(str(base) + ".tar.gz")):
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return removed
