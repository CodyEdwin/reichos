"""Low-level system helpers for the ReichOS installer (disks, chroot, commands)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Callable


class InstallError(RuntimeError):
    pass


Log = Callable[[str], None]


def output_log(line: str) -> None:
    print(line, flush=True)


def run(
    cmd: list[str],
    *,
    log: Log | None = None,
    check: bool = True,
    capture: bool = True,
    input_text: str | None = None,
    cwd: str | None = None,
    env: dict | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    if log is not None:
        log("$ " + " ".join(cmd))
    proc = subprocess.run(
        cmd,
        input=input_text,
        capture_output=capture,
        text=True,
        cwd=cwd,
        env=env,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise InstallError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{err}")
    return proc


def is_efi() -> bool:
    return os.path.isdir("/sys/firmware/efi")


def list_disks(include_loops: bool = False) -> list[dict]:
    """List block devices that look like installable disks."""
    exe = shutil.which("lsblk")
    if not exe:
        return []
    proc = subprocess.run(
        [exe, "-J", "-b", "-d", "-o", "NAME,PATH,SIZE,MODEL,TYPE,TRAN,RM"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return []
    disks = []
    for dev in data.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue
        if not include_loops and str(dev.get("name", "")).startswith(("loop", "ram", "zram", "sr")):
            continue
        try:
            size = int(dev.get("size", 0))
        except (TypeError, ValueError):
            size = 0
        disks.append({
            "name": dev.get("name", ""),
            "path": dev.get("path") or f"/dev/{dev.get('name', '')}",
            "size": size,
            "model": (dev.get("model") or "").strip(),
            "transport": dev.get("tran") or "",
            "removable": bool(dev.get("rm")),
            "type": dev.get("type"),
        })
    return disks


def partition_path(disk: str, number: int) -> str:
    """Return the kernel device path for partition number on disk."""
    name = os.path.basename(disk.rstrip("/"))
    if name.startswith(("nvme", "mmcblk", "loop", "md")):
        return f"{disk}p{number}"
    return f"{disk}{number}"


def wait_for_paths(paths: list[str], timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if all(Path(p).exists() for p in paths):
            return True
        time.sleep(0.2)
    return all(Path(p).exists() for p in paths)


def reread_partitions(disk: str) -> None:
    for cmd in (["partprobe", disk], ["partx", "-u", disk]):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, capture_output=True, text=True)


def assert_block_device(disk: str) -> None:
    try:
        st = os.stat(disk)
    except OSError as exc:
        raise InstallError(f"disk does not exist: {disk}") from exc
    if not stat.S_ISBLK(st.st_mode):
        raise InstallError(f"not a block device: {disk}")
    if os.path.basename(disk).startswith(("loop", "ram", "zram", "sr")):
        # Loop devices are allowed for testing, but never RAM/sr devices.
        if not os.path.basename(disk).startswith("loop"):
            raise InstallError(f"refusing to install to special device: {disk}")


class Chroot:
    """Context manager that bind-mounts pseudo filesystems and runs chroot commands."""

    def __init__(self, root: Path, *, log: Log | None = None, enabled: bool = True):
        self.root = Path(root)
        self.log = log or output_log
        self.enabled = enabled
        self._mounted: list[Path] = []

    def _mounts(self) -> list[tuple[str, str]]:
        return [
            ("/dev", "dev"),
            ("/dev/pts", "dev/pts"),
            ("/proc", "proc"),
            ("/sys", "sys"),
            ("/run", "run"),
        ]

    def __enter__(self) -> "Chroot":
        if not self.enabled:
            return self
        for src, rel in self._mounts():
            target = self.root / rel
            if not os.path.exists(src):
                continue
            target.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["mount", "--bind", src, str(target)], capture_output=True, text=True)
            if r.returncode == 0:
                self._mounted.append(target)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self.enabled:
            return
        for target in reversed(self._mounted):
            subprocess.run(["umount", str(target)], capture_output=True, text=True)
        self._mounted.clear()

    def run(
        self,
        cmd: list[str],
        *,
        check: bool = True,
        capture: bool = True,
        input_text: str | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess:
        if not self.enabled:
            self.log(f"[dry-chroot] {' '.join(cmd)}")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return run(
            ["chroot", str(self.root), *cmd],
            log=self.log,
            check=check,
            capture=capture,
            input_text=input_text,
            timeout=timeout,
        )
