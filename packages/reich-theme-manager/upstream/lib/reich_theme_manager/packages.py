"""Pacman/AUR interaction for Athena design packages."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .catalog import Design

Log = Callable[[str], None]

_PRIV_PREFIX: list[str] | None = None


class PackageError(RuntimeError):
    pass


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def _run(cmd: list[str], cwd: str | Path | None = None, env: dict[str, str] | None = None):
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env or _env(),
        capture_output=True,
        text=True,
    )


def package_version(package: str) -> str | None:
    r = _run(["pacman", "-Q", package])
    if r.returncode != 0:
        return None
    parts = r.stdout.strip().split(None, 1)
    return parts[1] if len(parts) == 2 else ""


def is_installed(package: str) -> bool:
    return package_version(package) is not None


def installed_version(package: str) -> str | None:
    return package_version(package)


def repo_info(package: str) -> dict[str, str] | None:
    """Return pacman -Si fields for a package, or None if not in any repo."""
    r = _run(["pacman", "-Si", package])
    if r.returncode != 0:
        return None
    fields: dict[str, str] = {}
    for line in r.stdout.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key and key not in fields:
            fields[key] = value.strip()
    return fields or None


def repo_configured() -> bool:
    """True when the Athena repo is enabled and its sync database exists."""
    r = _run(["pacman-conf", "--repo-list"])
    if r.returncode == 0:
        if "athena" not in r.stdout.split():
            return False
    else:
        conf = Path("/etc/pacman.conf")
        if not conf.is_file():
            return False
        enabled = False
        for line in conf.read_text(errors="replace").splitlines():
            stripped = line.strip()
            if stripped == "[athena]":
                enabled = True
            elif stripped.startswith("[") and stripped.endswith("]"):
                enabled = False
        if not enabled:
            return False
    return Path("/var/lib/pacman/sync/athena.db").exists()


def dependency_plan(package: str) -> tuple[list[str], list[str]]:
    """Return (packages_to_install, missing_dependency_names).

    Uses `pacman -Sp` with a name-only format so nothing is downloaded.
    Raises PackageError for unrelated resolver failures.
    """
    r = _run(["pacman", "-Sp", "--print-format", "%n", package])
    if r.returncode == 0:
        pkgs = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        return pkgs, []
    combined = (r.stderr or "") + "\n" + (r.stdout or "")
    missing = sorted(
        set(
            re.findall(
                r"unable to satisfy dependency '([^']+)' required by", combined
            )
        )
    )
    if missing:
        return [], missing
    detail = combined.strip().splitlines()
    raise PackageError(detail[-1] if detail else f"could not resolve {package}")


def transaction_download_size(package: str) -> tuple[int, int] | None:
    """Return (total_download_bytes, package_count) for a dry-run transaction."""
    r = _run(["pacman", "-Sp", "--print-format", "%n|%s", package])
    if r.returncode != 0:
        return None
    total = 0
    count = 0
    for line in r.stdout.splitlines():
        _name, sep, size = line.rpartition("|")
        if not sep:
            continue
        try:
            total += int(size)
        except ValueError:
            continue
        count += 1
    return (total, count) if count else None


def privileged_prefix() -> list[str]:
    """Choose a non-interactive root escalation mechanism when possible."""
    global _PRIV_PREFIX
    if _PRIV_PREFIX is not None:
        return list(_PRIV_PREFIX)
    if os.geteuid() == 0:
        _PRIV_PREFIX = []
        return []
    if shutil.which("sudo"):
        probe = subprocess.run(
            ["sudo", "-n", "true"], capture_output=True, text=True, env=_env()
        )
        if probe.returncode == 0:
            _PRIV_PREFIX = ["sudo", "-n"]
            return list(_PRIV_PREFIX)
    if shutil.which("pkexec") and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        _PRIV_PREFIX = ["pkexec"]
        return list(_PRIV_PREFIX)
    _PRIV_PREFIX = ["sudo"] if shutil.which("sudo") else []
    return list(_PRIV_PREFIX)


def run_streaming(
    cmd: list[str],
    log: Log,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> int:
    process = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env or _env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None
    for line in process.stdout:
        text = line.rstrip("\n")
        if text:
            log(text)
    return process.wait()


def _find_aur_helper() -> str | None:
    for name in ("paru", "yay"):
        found = shutil.which(name)
        if found:
            return found
    return None


def aur_build(package: str, log: Log = print) -> None:
    """Build and install a missing AUR dependency without an AUR helper."""
    helper = _find_aur_helper()
    if helper and os.geteuid() != 0:
        log(f"Installing {package} from the AUR with {Path(helper).name}…")
        rc = run_streaming([helper, "-S", "--needed", "--noconfirm", package], log)
        if rc != 0 or not is_installed(package):
            raise PackageError(f"{Path(helper).name} failed to install {package}")
        return

    if os.geteuid() == 0:
        raise PackageError(
            f"{package} is an AUR package and must be built as a regular user"
        )
    if not shutil.which("makepkg") or not shutil.which("git"):
        raise PackageError(
            f"{package} is an AUR package; install base-devel and git, or enable an AUR helper"
        )

    tmpdir = Path(tempfile.mkdtemp(prefix=f"athena-aur-{package}-"))
    repo_dir = tmpdir / package
    log(f"Building missing AUR dependency {package}…")
    rc = run_streaming(
        [
            "git",
            "clone",
            "--depth",
            "1",
            f"https://aur.archlinux.org/{package}.git",
            str(repo_dir),
        ],
        log,
    )
    if rc != 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise PackageError(f"could not clone the AUR package {package}")

    rc = run_streaming(
        ["makepkg", "-f", "--noconfirm", "--nodeps"],
        log,
        cwd=repo_dir,
    )
    if rc != 0:
        raise PackageError(
            f"makepkg failed for {package}; build directory kept at {repo_dir}"
        )

    built = sorted(
        str(p)
        for p in repo_dir.glob("*.pkg.tar.zst")
        if not p.name.endswith(".sig")
    )
    if not built:
        raise PackageError(f"makepkg produced no package for {package}")

    log(f"Installing built AUR package {package}…")
    cmd = privileged_prefix() + ["pacman", "-U", "--noconfirm", "--needed", *built]
    rc = run_streaming(cmd, log)
    if rc != 0:
        raise PackageError(f"pacman failed to install the built package {package}")
    shutil.rmtree(tmpdir, ignore_errors=True)


def install_design(design: Design, log: Log = print) -> bool:
    """Install a design package (and deps) from the Athena repo."""
    if is_installed(design.package):
        log(f"{design.package} is already installed.")
        return True

    info = repo_info(design.package)
    if not info or info.get("Repository") != "athena":
        raise PackageError(
            f"{design.package} was not found in the Athena repository. "
            "Enable the repo first (scripts/setup-athena-repo.sh)."
        )

    for _ in range(4):
        _, missing = dependency_plan(design.package)
        if not missing:
            break
        for dep in missing:
            log(f"Missing dependency {dep}; fetching it from the AUR…")
            aur_build(dep, log)
    else:
        raise PackageError(f"dependencies for {design.package} are still unresolved")

    cmd = privileged_prefix() + [
        "pacman",
        "-S",
        "--needed",
        "--noconfirm",
        design.package,
    ]
    log("$ " + " ".join(cmd))
    rc = run_streaming(cmd, log)
    if rc != 0:
        raise PackageError(
            f"pacman failed to install {design.package} (exit code {rc})"
        )
    if not is_installed(design.package):
        raise PackageError(f"{design.package} is still not installed after pacman")
    log(f"Installed {design.package}.")
    return True


def design_status(design: Design) -> dict:
    """Collect install/repo info for a design for display in the GUI/CLI."""
    result: dict = {
        "installed": False,
        "installed_version": None,
        "available": False,
        "repo": None,
        "repo_version": None,
        "download_size": None,
        "installed_size": None,
        "download_total": None,
        "package_count": None,
        "missing_deps": [],
        "error": None,
    }
    try:
        version = installed_version(design.package)
        if version is not None:
            result["installed"] = True
            result["installed_version"] = version
            result["available"] = True
            return result

        info = repo_info(design.package)
        if not info:
            result["error"] = "package not found in configured repositories"
            return result
        result["repo"] = info.get("Repository")
        result["repo_version"] = info.get("Version")
        result["download_size"] = info.get("Download Size")
        result["installed_size"] = info.get("Installed Size")
        if info.get("Repository") != "athena":
            result["error"] = f"found in repo '{info.get('Repository')}', not athena"
            return result
        result["available"] = True
        try:
            _, missing = dependency_plan(design.package)
            result["missing_deps"] = missing
            if not missing:
                sizes = transaction_download_size(design.package)
                if sizes is not None:
                    result["download_total"], result["package_count"] = sizes
        except PackageError as exc:
            result["error"] = str(exc)
            result["available"] = False
    except PackageError as exc:
        result["error"] = str(exc)
    return result
