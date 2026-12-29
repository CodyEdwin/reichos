"""Package transactions (install, upgrade, remove) for rpkg."""

from __future__ import annotations

import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .config import Config, substitute_server
from .db import LocalDB
from .models import (
    PackageError,
    PkgMeta,
    extract_package,
    list_tree,
    md5_file,
    normalize_rel,
    parse_pkginfo,
    read_package_member,
    sha256_file,
)
from .repo import fetch_to_file
from .resolver import Plan, ResolveError, satisfies


class TransactionError(RuntimeError):
    pass


class LockError(TransactionError):
    pass


@contextmanager
def transaction_lock(cfg: Config):
    """Exclusive rpkg lock plus a pacman db.lck guard when mirroring."""
    cfg.dbpath.mkdir(parents=True, exist_ok=True)
    lock_path = cfg.dbpath / "rpkg.lock"
    fd = open(lock_path, "w")
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockError("unable to lock database: another rpkg is running") from exc
        paclock: Path | None = None
        if cfg.pacman_local is not None:
            paclock = cfg.pacman_local.parent / "db.lck"
            if paclock.exists():
                raise LockError("unable to lock database: pacman database is locked")
            paclock.parent.mkdir(parents=True, exist_ok=True)
            paclock.write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield
        finally:
            if paclock is not None:
                try:
                    paclock.unlink()
                except OSError:
                    pass
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        fd.close()


def _log(cfg: Config, line: str) -> None:
    try:
        cfg.logfile.parent.mkdir(parents=True, exist_ok=True)
        with open(cfg.logfile, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M')}] {line}\n")
    except OSError:
        pass


def human_size(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(n) < 1024 or unit == "GiB":
            if unit == "B":
                return f"{int(n)} {unit}"
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} GiB"


def _servers_for(cfg: Config, repo_name: str) -> list[str]:
    for repo in cfg.repos:
        if repo.name == repo_name:
            return [substitute_server(s, repo.name, cfg.arch) for s in repo.servers]
    return []


def download_package(cfg: Config, meta: PkgMeta, *, local_file: Path | None = None) -> Path:
    if local_file is not None:
        if not local_file.is_file():
            raise TransactionError(f"package file not found: {local_file}")
        return local_file
    cfg.cachedir.mkdir(parents=True, exist_ok=True)
    dest = cfg.cachedir / meta.filename
    if dest.is_file():
        if not meta.sha256 or sha256_file(dest) == meta.sha256:
            print(f" {meta.name}: using cached {meta.filename}")
            return dest
        dest.unlink(missing_ok=True)
    servers = _servers_for(cfg, meta.repo)
    if not servers:
        raise TransactionError(f"no server configured for repository '{meta.repo}'")
    last_error: Exception | None = None
    print(f" downloading {meta.name}-{meta.version} ({human_size(meta.csize)})...")
    for server in servers:
        url = f"{server.rstrip('/')}/{meta.filename}"
        try:
            fetch_to_file(url, dest, timeout=180.0)
            if meta.sha256 and sha256_file(dest) != meta.sha256:
                raise TransactionError("checksum mismatch")
            return dest
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            dest.unlink(missing_ok=True)
            continue
    raise TransactionError(f"failed to download {meta.filename}: {last_error}")


def run_scriptlet(
    cfg: Config,
    script: str,
    func: str,
    args: list[str],
    *,
    no_scripts: bool = False,
    label: str = "",
) -> bool:
    if no_scripts or not script:
        return True
    body = script.rstrip() + "\n"
    body += f"if command -v {func} >/dev/null 2>&1; then {func} {' '.join(shlex.quote(a) for a in args)}; fi\n"
    fd, tmp_name = tempfile.mkstemp(prefix="rpkg-script-", suffix=".sh")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        if cfg.root == Path("/"):
            cmd = ["/bin/sh", str(tmp)]
            r = subprocess.run(cmd, capture_output=True, text=True)
        else:
            if os.geteuid() != 0:
                print(f"warning: skipping {func} scriptlet for {label} (not root)", file=sys.stderr)
                return False
            target = cfg.root / "tmp" / f"rpkg-script-{os.getpid()}.sh"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tmp, target)
            try:
                r = subprocess.run(
                    ["chroot", str(cfg.root), "/bin/sh", f"/tmp/{target.name}"],
                    capture_output=True,
                    text=True,
                )
            except OSError:
                return False
            finally:
                target.unlink(missing_ok=True)
            if r.returncode == 127:
                return False
        if r.stdout:
            print(r.stdout.rstrip())
        if r.returncode != 0:
            if r.stderr:
                print(r.stderr.rstrip(), file=sys.stderr)
            print(
                f"warning: {func} scriptlet failed for {label} (exit {r.returncode})",
                file=sys.stderr,
            )
            return False
        return True
    finally:
        tmp.unlink(missing_ok=True)


def _md5_or_none(path: Path) -> str | None:
    try:
        if path.is_file() and not path.is_symlink():
            return md5_file(path)
    except OSError:
        pass
    return None


def install_package(
    cfg: Config,
    local: LocalDB,
    meta: PkgMeta,
    pkg_file: Path,
    *,
    explicit: bool,
    old_meta: PkgMeta | None,
    no_scripts: bool = False,
    source_repo: str = "",
) -> None:
    """Install or upgrade a single package and mirror it into pacman's DB."""
    pkginfo_text = read_package_member(pkg_file, ".PKGINFO") or ""
    info = parse_pkginfo(pkginfo_text)
    backup_paths = [normalize_rel(p) for p in info.get("backup", [])]
    script = meta.install_script or (read_package_member(pkg_file, ".INSTALL") or "")
    meta.install_script = script
    installed_size = info.get("installed_size") or meta.installed_size or 0

    stage = Path(tempfile.mkdtemp(prefix="rpkg-stage-"))
    try:
        extract_package(pkg_file, stage)
        pkg_files = list_tree(stage)

        # File conflicts with files owned by other packages.
        files_by_owner = local.file_owners()
        for entry in pkg_files:
            if entry.endswith("/"):
                continue
            owner = files_by_owner.get(entry)
            if owner is not None and owner.name != meta.name:
                raise TransactionError(
                    f"{entry}: exists in filesystem (owned by {owner.name})"
                )

        backup_hashes: dict[str, str] = {}
        backup_set = set(backup_paths)
        for rel in backup_paths:
            staged = stage / rel
            if not (staged.exists() or staged.is_symlink()):
                continue
            target = cfg.root / rel
            new_hash = _md5_or_none(staged) or ""
            old_hash = old_meta.backup.get(rel) if old_meta else None
            if new_hash:
                backup_hashes[rel] = new_hash
            if target.exists() or target.is_symlink():
                if new_hash and _md5_or_none(target) == new_hash:
                    staged.unlink(missing_ok=True)
                elif old_meta is not None and old_hash and _md5_or_none(target) == old_hash:
                    pass  # untouched configuration -> replace with new version
                else:
                    pacnew = staged.with_name(staged.name + ".pacnew")
                    if staged.is_dir():
                        continue
                    if pacnew.exists():
                        pacnew.unlink()
                    staged.rename(pacnew)
                    print(f"warning: {rel} installed as {rel}.pacnew")

        new_ver = meta.version
        if old_meta is None:
            run_scriptlet(cfg, script, "pre_install", [new_ver], no_scripts=no_scripts, label=meta.name)
        else:
            run_scriptlet(
                cfg, script, "pre_upgrade", [new_ver, old_meta.version],
                no_scripts=no_scripts, label=meta.name,
            )

        cfg.root.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["cp", "-a", f"{stage}/.", str(cfg.root)], capture_output=True, text=True)
        if r.returncode != 0:
            raise TransactionError(f"failed to copy files for {meta.name}: {r.stderr.strip()}")

        # Remove files that belonged to the old version but not to the new one.
        if old_meta is not None:
            new_set = {e.rstrip("/") for e in pkg_files}
            old_files = sorted(
                (e for e in old_meta.files if not e.endswith("/") and e.rstrip("/") not in new_set),
                key=len,
                reverse=True,
            )
            for rel in old_files:
                rel = normalize_rel(rel)
                other_owner = None
                for other in local.packages.values():
                    if other.name in (meta.name, old_meta.name):
                        continue
                    if any(e.rstrip("/") == rel for e in other.files):
                        other_owner = other
                        break
                if other_owner is not None:
                    continue
                target = cfg.root / rel
                if old_meta.backup.get(rel) and target.is_file():
                    if md5_file(target) != old_meta.backup[rel]:
                        os.replace(target, target.with_name(target.name + ".pacsave"))
                        print(f"warning: {rel} saved as {rel}.pacsave")
                        continue
                try:
                    if target.is_dir() and not target.is_symlink():
                        continue
                    target.unlink()
                except OSError:
                    pass

        installed = meta.copy()
        installed.files = pkg_files
        installed.backup = backup_hashes
        installed.install_date = int(time.time())
        installed.reason = 0 if explicit else 1
        installed.install_script = script
        installed.installed_size = installed_size
        installed.repo = source_repo or meta.repo
        installed.mirror = True

        local.add(installed, mirror=True)

        if old_meta is None:
            run_scriptlet(cfg, script, "post_install", [new_ver], no_scripts=no_scripts, label=meta.name)
        else:
            run_scriptlet(
                cfg, script, "post_upgrade", [new_ver, old_meta.version],
                no_scripts=no_scripts, label=meta.name,
            )
        verb = "installed" if old_meta is None else "upgraded"
        print(f":: {verb} {meta.name} {meta.version}")
        _log(cfg, f"[{'S' if old_meta is None else 'U'}] {meta.name} {meta.version}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def remove_package(
    cfg: Config,
    local: LocalDB,
    meta: PkgMeta,
    *,
    nosave: bool = False,
    no_scripts: bool = False,
) -> None:
    script = meta.install_script or ""
    run_scriptlet(
        cfg, script, "pre_remove", [meta.version], no_scripts=no_scripts, label=meta.name
    )
    other_owned: set[str] = set()
    for other in local.packages.values():
        if other.name == meta.name:
            continue
        for entry in other.files:
            other_owned.add(entry.rstrip("/"))

    files = [normalize_rel(e) for e in meta.files if not e.endswith("/")]
    dirs = [normalize_rel(e) for e in meta.files if e.endswith("/")]
    for rel in sorted(set(files), key=len, reverse=True):
        if rel in other_owned:
            continue
        target = cfg.root / rel
        if not (target.exists() or target.is_symlink()):
            continue
        if rel in meta.backup and target.is_file() and not target.is_symlink():
            if meta.backup[rel] and _md5_or_none(target) != meta.backup[rel] and not nosave:
                pacsave = target.with_name(target.name + ".pacsave")
                os.replace(target, pacsave)
                print(f"warning: {rel} saved as {rel}.pacsave")
                continue
        try:
            if target.is_dir() and not target.is_symlink():
                continue
            target.unlink()
        except OSError:
            pass

    for rel in sorted(set(dirs), key=len, reverse=True):
        if rel in other_owned:
            continue
        target = cfg.root / rel
        try:
            target.rmdir()
        except OSError:
            pass

    local.remove(meta.name)
    run_scriptlet(
        cfg, script, "post_remove", [meta.version], no_scripts=no_scripts, label=meta.name
    )
    print(f":: removed {meta.name} {meta.version}")
    _log(cfg, f"[R] {meta.name} {meta.version}")


def execute_install_plan(
    cfg: Config,
    local: LocalDB,
    plan: Plan,
    *,
    no_scripts: bool = False,
    download_only: bool = False,
) -> None:
    if not plan.items and not plan.replaced_removals:
        print(" there is nothing to do")
        return
    total_size = sum(m.csize for m in plan.items.values())
    print("\nPackages ({})".format(len(plan.items)))
    for meta in plan.ordered():
        flags = ""
        if meta.name in plan.upgrades:
            old = local.get(meta.name)
            flags = f"  [upgrade: {old.version} -> {meta.version}]" if old else "  [upgrade]"
        print(f"    {meta.name} {meta.version}{flags}")

    files_to_download: dict[str, Path] = {}
    for meta in plan.items.values():
        lf = plan.local_files.get(meta.name)
        files_to_download[meta.name] = download_package(cfg, meta, local_file=lf)
    if download_only:
        print(f"\nDownloaded {len(files_to_download)} package(s) to {cfg.cachedir}")
        return
    print(f"\nTotal download size: {human_size(total_size)}")

    for old in plan.replaced_removals:
        if local.get(old.name) is not None:
            remove_package(cfg, local, local.get(old.name), no_scripts=no_scripts)

    for meta in plan.ordered():
        current = local.get(meta.name)
        old_meta = current if meta.name in plan.upgrades else None
        explicit = plan.explicit.get(meta.name, current.explicit if current else True)
        if old_meta is not None:
            explicit = plan.explicit.get(meta.name, old_meta.explicit)
        install_package(
            cfg,
            local,
            meta,
            files_to_download[meta.name],
            explicit=explicit,
            old_meta=old_meta,
            no_scripts=no_scripts,
            source_repo=meta.repo,
        )
