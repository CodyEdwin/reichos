"""System actions exposed by reichos-agentd."""

from __future__ import annotations

import grp
import json
import os
import pwd
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import __version__
from .policy import ActionMeta

PKG_RE = re.compile(r"^[A-Za-z0-9@_][A-Za-z0-9@._+:-]*$")
UNIT_RE = re.compile(r"^[A-Za-z0-9@._:][A-Za-z0-9@._:\\-]*$")
SYSCTL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_-]+)+$")
BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
PROTECTED_PATHS = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt",
    "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var",
}
VIRTUAL_PREFIXES = ("/proc", "/sys", "/dev")


class ActionError(RuntimeError):
    pass


def _truncate(text: bytes, limit: int) -> tuple[str, bool]:
    truncated = len(text) > limit
    data = text[:limit]
    out = data.decode("utf-8", "replace")
    if truncated:
        out += f"\n...[truncated at {limit} bytes]"
    return out, truncated


def run_command(
    cfg: dict,
    argv: list[str],
    *,
    timeout: float | None = None,
    cwd: str | None = None,
    env_extra: dict | None = None,
    shell: bool = False,
) -> dict:
    """Run a subprocess with timeout, process-group kill and output limits."""
    limit = int(cfg.get("max_output_bytes", 1024 * 1024))
    timeout = float(timeout if timeout is not None else cfg.get("default_timeout", 120))
    timeout = max(0.5, min(timeout, 3600.0))
    run_cwd = cwd or "/"
    if not Path(run_cwd).is_dir():
        run_cwd = "/"
    env = os.environ.copy()
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    if env_extra:
        for key, value in env_extra.items():
            if isinstance(key, str) and isinstance(value, (str, int, float)):
                env[key] = str(value)
    executable = argv[2] if shell and len(argv) >= 3 else argv[0]
    if not shell and not (Path(executable).is_file() or shutil.which(executable)):
        return {
            "exit_code": 127,
            "stdout": "",
            "stderr": f"command not found: {executable}",
            "timed_out": False,
            "truncated": False,
        }
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=run_cwd,
        env=env,
        start_new_session=True,
        shell=shell,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out_b, err_b = proc.communicate()
    stdout, t1 = _truncate(out_b or b"", limit)
    stderr, t2 = _truncate(err_b or b"", limit)
    result = {
        "exit_code": proc.returncode if proc.returncode is not None else -1,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "truncated": t1 or t2,
    }
    if timed_out:
        result["exit_code"] = -9
        result["stderr"] = (stderr + f"\ncommand timed out after {timeout:g}s").strip()
    return result


def _rpkg(cfg: dict, args: list[str], timeout: float = 120) -> dict:
    rpkg = cfg.get("rpkg", "/usr/bin/rpkg")
    argv = [rpkg, *args]
    if rpkg.endswith(".py") and not os.access(rpkg, os.X_OK):
        argv = ["python3", rpkg, *args]
    return run_command(cfg, argv, timeout=timeout)


def _validate_packages(packages) -> list[str]:
    if not isinstance(packages, list) or not packages:
        raise ActionError("'packages' must be a non-empty list of package names")
    result: list[str] = []
    for name in packages:
        if not isinstance(name, str) or not PKG_RE.match(name):
            raise ActionError(f"invalid package name: {name!r}")
        result.append(name)
    return result


def _validate_unit(unit) -> str:
    if not isinstance(unit, str) or not unit or len(unit) > 256 or not UNIT_RE.match(unit):
        raise ActionError(f"invalid systemd unit name: {unit!r}")
    return unit


# ---------------------------------------------------------------------------
# backups
# ---------------------------------------------------------------------------


def _backup_root(cfg: dict) -> Path:
    return Path(cfg.get("backup_dir", "/var/lib/reichos/backups"))


def _make_backup(cfg: dict, path: Path, action: str, existed: bool, kind: str) -> str | None:
    root = _backup_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    backup_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    bdir = root / backup_id
    (bdir / "data").mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": backup_id,
        "created": int(time.time()),
        "action": action,
        "path": str(path),
        "existed": existed,
        "kind": kind,
    }
    if existed and kind == "file":
        rel = str(path).lstrip("/")
        dest = bdir / "data" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    elif existed and kind == "symlink":
        manifest["link_target"] = os.readlink(path)
    (bdir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return backup_id


def _write_file(cfg: dict, path_s: str, content: str, mode: int | None = 0o644,
                backup: bool = True) -> dict:
    if not isinstance(path_s, str) or not path_s.startswith("/"):
        raise ActionError("'path' must be an absolute path")
    path = Path(os.path.normpath(path_s))
    pstr = str(path)
    if pstr.startswith(VIRTUAL_PREFIXES):
        raise ActionError(f"refusing to write virtual filesystem path: {pstr}")
    if pstr == cfg.get("socket"):
        raise ActionError("refusing to overwrite the agent socket")
    if not isinstance(content, str):
        raise ActionError("'content' must be a string")
    if path.exists() and path.is_dir():
        raise ActionError(f"{pstr} is a directory")
    existed = path.exists() or path.is_symlink()
    kind = "file"
    if path.is_symlink():
        kind = "symlink"
    backup_id = None
    if existed and kind == "file" and backup:
        backup_id = _make_backup(cfg, path, "file.write", True, "file")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    tmp_dir = path.parent
    import tempfile

    fd, tmp_name = tempfile.mkstemp(prefix=".reichos-tmp-", dir=tmp_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        final_mode = mode
        if final_mode is None:
            if existed and kind == "file":
                final_mode = path.stat().st_mode & 0o7777
            else:
                final_mode = 0o644
        os.chmod(tmp_name, final_mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {"path": pstr, "bytes_written": len(data), "created": not existed, "backup_id": backup_id}


# ---------------------------------------------------------------------------
# action handlers
# ---------------------------------------------------------------------------


def action_ping(cfg: dict, params: dict) -> dict:
    return {"pong": True, "version": __version__, "pid": os.getpid()}


def action_agent_status(cfg: dict, params: dict) -> dict:
    return {
        "version": __version__,
        "mode": cfg.get("mode"),
        "locked": Path(cfg.get("lock_file", "/run/reichos/agent.lock")).exists(),
        "socket": cfg.get("socket"),
        "audit_log": cfg.get("audit_log"),
        "backup_dir": cfg.get("backup_dir"),
        "euid": os.geteuid(),
    }


def action_agent_lock(cfg: dict, params: dict) -> dict:
    lock = Path(cfg.get("lock_file", "/run/reichos/agent.lock"))
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(int(time.time())), encoding="utf-8")
    return {"locked": True, "lock_file": str(lock)}


def action_agent_unlock(cfg: dict, params: dict) -> dict:
    lock = Path(cfg.get("lock_file", "/run/reichos/agent.lock"))
    try:
        lock.unlink()
    except FileNotFoundError:
        pass
    return {"locked": False, "lock_file": str(lock)}


def action_system_info(cfg: dict, params: dict) -> dict:
    os_release: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                os_release[k] = v.strip().strip('"')
    except OSError:
        pass
    meminfo: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                try:
                    meminfo[parts[0][:-1]] = int(parts[1]) * 1024
                except ValueError:
                    pass
    except OSError:
        pass
    uptime = 0.0
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    disk = {}
    try:
        st = os.statvfs("/")
        disk = {"total_bytes": st.f_frsize * st.f_blocks, "free_bytes": st.f_frsize * st.f_bavail}
    except OSError:
        pass
    pacman_count = 0
    pacman_dir = Path("/var/lib/pacman/local")
    if pacman_dir.is_dir():
        pacman_count = sum(1 for p in pacman_dir.iterdir() if p.is_dir() and (p / "desc").is_file())
    rpkg_count = 0
    rpkg_db = Path("/var/lib/rpkg/local/db.json")
    if rpkg_db.is_file():
        try:
            rpkg_count = len(json.loads(rpkg_db.read_text()).get("packages", {}))
        except (OSError, ValueError):
            pass
    return {
        "hostname": os.uname().nodename,
        "os_release": os_release,
        "kernel": {"release": os.uname().release, "version": os.uname().version, "machine": os.uname().machine},
        "uptime_seconds": uptime,
        "loadavg": list(os.getloadavg()),
        "cpu_count": os.cpu_count(),
        "memory": meminfo,
        "disk_root": disk,
        "packages": {"pacman_installed": pacman_count, "rpkg_installed": rpkg_count},
        "agent_version": __version__,
    }


def action_shell_run(cfg: dict, params: dict) -> dict:
    command = params.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ActionError("'command' must be a non-empty string")
    timeout = params.get("timeout", cfg.get("default_timeout", 120))
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ActionError("'timeout' must be a positive number")
    cwd = params.get("cwd", "/")
    if not isinstance(cwd, str):
        raise ActionError("'cwd' must be a string")
    env_extra = params.get("env")
    if env_extra is not None and not isinstance(env_extra, dict):
        raise ActionError("'env' must be an object")
    return run_command(cfg, ["/bin/sh", "-c", command], timeout=timeout, cwd=cwd, env_extra=env_extra)


def action_pkg_search(cfg: dict, params: dict) -> dict:
    query = params.get("query", "")
    if not isinstance(query, str):
        raise ActionError("'query' must be a string")
    return _rpkg(cfg, ["-Ss", "--", query or ".*"], timeout=120)


def action_pkg_info(cfg: dict, params: dict) -> dict:
    name = params.get("name")
    if not isinstance(name, str) or not PKG_RE.match(name):
        raise ActionError(f"invalid package name: {name!r}")
    return _rpkg(cfg, ["-Si", "--", name], timeout=120)


def action_pkg_list(cfg: dict, params: dict) -> dict:
    return _rpkg(cfg, ["-Q"], timeout=120)


def action_pkg_sync(cfg: dict, params: dict) -> dict:
    return _rpkg(cfg, ["-Sy"], timeout=900)


def action_pkg_install(cfg: dict, params: dict) -> dict:
    packages = _validate_packages(params.get("packages"))
    return _rpkg(cfg, ["-S", "--noconfirm", *packages], timeout=3600)


def action_pkg_remove(cfg: dict, params: dict) -> dict:
    packages = _validate_packages(params.get("packages"))
    flags = "-R"
    if params.get("recursive", True):
        flags += "s"
    if params.get("nosave", False):
        flags += "n"
    if params.get("cascade", False):
        flags += "c"
    return _rpkg(cfg, [flags, "--noconfirm", *packages], timeout=1800)


def action_pkg_upgrade(cfg: dict, params: dict) -> dict:
    sync = params.get("sync", True)
    if not isinstance(sync, bool):
        raise ActionError("'sync' must be a boolean")
    return _rpkg(cfg, ["-Syu" if sync else "-Su", "--noconfirm"], timeout=3600)


def _systemctl(cfg: dict, args: list[str], timeout: float = 120) -> dict:
    exe = cfg.get("systemctl", "/usr/bin/systemctl")
    return run_command(cfg, [exe, *args], timeout=timeout)


def action_service_list(cfg: dict, params: dict) -> dict:
    return _systemctl(cfg, ["list-units", "--type=service", "--all", "--no-pager", "--no-legend", "--plain"])


def action_service_status(cfg: dict, params: dict) -> dict:
    unit = _validate_unit(params.get("unit"))
    return _systemctl(cfg, ["status", "--no-pager", "--", unit])


def _service_control(op: str):
    def handler(cfg: dict, params: dict) -> dict:
        unit = _validate_unit(params.get("unit"))
        return _systemctl(cfg, [op, "--", unit], timeout=180)

    return handler


def action_service_logs(cfg: dict, params: dict) -> dict:
    unit = _validate_unit(params.get("unit"))
    lines = params.get("lines", 100)
    if not isinstance(lines, int) or lines <= 0 or lines > 5000:
        raise ActionError("'lines' must be an integer between 1 and 5000")
    exe = cfg.get("journalctl", "/usr/bin/journalctl")
    return run_command(cfg, [exe, "-u", unit, "-n", str(lines), "--no-pager"], timeout=60)


def action_sysctl_get(cfg: dict, params: dict) -> dict:
    key = params.get("key")
    if not isinstance(key, str) or not SYSCTL_RE.match(key):
        raise ActionError(f"invalid sysctl key: {key!r}")
    exe = cfg.get("sysctl", "/usr/sbin/sysctl")
    res = run_command(cfg, [exe, "-n", key], timeout=30)
    if res["exit_code"] == 0:
        res["value"] = res["stdout"].strip()
    return res


def action_sysctl_set(cfg: dict, params: dict) -> dict:
    key = params.get("key")
    if not isinstance(key, str) or not SYSCTL_RE.match(key):
        raise ActionError(f"invalid sysctl key: {key!r}")
    value = params.get("value")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ActionError("'value' must be a string or integer")
    value_s = str(value)
    if "\n" in value_s or "\x00" in value_s:
        raise ActionError("invalid value")
    exe = cfg.get("sysctl", "/usr/sbin/sysctl")
    res = run_command(cfg, [exe, "-w", f"{key}={value_s}"], timeout=30)
    if res["exit_code"] != 0:
        return res
    result = {"runtime": res, "persisted": False}
    if params.get("persist", False):
        path = cfg.get("sysctl_persist_path", "/etc/sysctl.d/99-reichos.conf")
        try:
            existing = Path(path).read_text(encoding="utf-8")
        except OSError:
            existing = ""
        kept = [line for line in existing.splitlines()
                if not re.match(rf"^\s*{re.escape(key)}\s*=", line)]
        kept.append(f"{key} = {value_s}")
        write = _write_file(cfg, path, "\n".join(kept) + "\n", mode=0o644)
        result["persisted"] = True
        result["persist_path"] = path
        result["backup_id"] = write.get("backup_id")
    return result


def action_file_read(cfg: dict, params: dict) -> dict:
    path_s = params.get("path")
    if not isinstance(path_s, str) or not path_s.startswith("/"):
        raise ActionError("'path' must be an absolute path")
    max_bytes = params.get("max_bytes", 65536)
    if not isinstance(max_bytes, int) or max_bytes <= 0 or max_bytes > int(cfg.get("max_output_bytes", 1024 * 1024)):
        raise ActionError("'max_bytes' out of range")
    path = Path(os.path.normpath(path_s))
    if not path.exists():
        raise ActionError(f"path does not exist: {path_s}")
    if path.is_dir():
        raise ActionError(f"{path_s} is a directory")
    data = path.read_bytes()
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    binary = b"\x00" in data
    out = {
        "path": str(path),
        "size": path.stat().st_size,
        "truncated": truncated,
        "is_binary": binary,
    }
    if binary:
        import base64

        out["base64"] = base64.b64encode(data).decode("ascii")
    else:
        out["content"] = data.decode("utf-8", "replace")
    return out


def action_file_list(cfg: dict, params: dict) -> dict:
    path_s = params.get("path", "/")
    if not isinstance(path_s, str) or not path_s.startswith("/"):
        raise ActionError("'path' must be an absolute path")
    path = Path(os.path.normpath(path_s))
    if not path.exists():
        raise ActionError(f"path does not exist: {path_s}")
    if not path.is_dir():
        raise ActionError(f"{path_s} is not a directory")
    entries = []
    entries_iter = os.scandir(path)
    with entries_iter:
        for entry in entries_iter:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            kind = "file"
            if entry.is_symlink():
                kind = "symlink"
            elif entry.is_dir(follow_symlinks=False):
                kind = "dir"
            item = {
                "name": entry.name,
                "path": os.path.join(str(path), entry.name),
                "type": kind,
                "size": st.st_size,
                "mode": oct(st.st_mode & 0o7777),
                "uid": st.st_uid,
                "gid": st.st_gid,
                "mtime": int(st.st_mtime),
            }
            if kind == "symlink":
                try:
                    item["target"] = os.readlink(entry.path)
                except OSError:
                    pass
            entries.append(item)
            if len(entries) >= 1000:
                break
    entries.sort(key=lambda e: e["name"])
    return {"path": str(path), "count": len(entries), "entries": entries}


def action_file_write(cfg: dict, params: dict) -> dict:
    path = params.get("path")
    content = params.get("content")
    mode = params.get("mode")
    if mode is not None:
        if isinstance(mode, str):
            try:
                mode = int(mode, 8)
            except ValueError as exc:
                raise ActionError("'mode' must be an integer or octal string") from exc
        if not isinstance(mode, int) or mode < 0 or mode > 0o7777:
            raise ActionError("'mode' out of range")
    return _write_file(cfg, path, content, mode=mode, backup=bool(params.get("backup", True)))


def action_file_delete(cfg: dict, params: dict) -> dict:
    path_s = params.get("path")
    if not isinstance(path_s, str) or not path_s.startswith("/"):
        raise ActionError("'path' must be an absolute path")
    norm = os.path.normpath(path_s)
    path = Path(norm)
    if norm in PROTECTED_PATHS:
        raise ActionError(f"refusing to delete protected path: {norm}")
    if norm.startswith(VIRTUAL_PREFIXES):
        raise ActionError(f"refusing to delete virtual filesystem path: {norm}")
    if not (path.exists() or path.is_symlink()):
        raise ActionError(f"path does not exist: {norm}")
    recursive = bool(params.get("recursive", False))
    if path.is_dir() and not path.is_symlink():
        if not recursive:
            raise ActionError(f"{norm} is a directory; pass recursive=true to delete it")
        backup_id = None
        shutil.rmtree(path)
        return {"deleted": norm, "directory": True, "backup_id": backup_id}
    kind = "symlink" if path.is_symlink() else "file"
    backup_id = _make_backup(cfg, path, "file.delete", True, kind) if params.get("backup", True) else None
    path.unlink()
    return {"deleted": norm, "directory": False, "backup_id": backup_id}


def action_backup_list(cfg: dict, params: dict) -> dict:
    root = _backup_root(cfg)
    items = []
    if root.is_dir():
        for child in root.iterdir():
            manifest = child / "manifest.json"
            if not child.is_dir() or not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            data["data_path"] = str(child / "data")
            items.append(data)
    items.sort(key=lambda m: (m.get("created", 0), m.get("id", "")), reverse=True)
    return {"backup_dir": str(root), "count": len(items), "backups": items[:100]}


def action_backup_restore(cfg: dict, params: dict) -> dict:
    backup_id = params.get("id")
    if not isinstance(backup_id, str) or not BACKUP_ID_RE.match(backup_id):
        raise ActionError("invalid backup id")
    bdir = _backup_root(cfg) / backup_id
    manifest_path = bdir / "manifest.json"
    if not manifest_path.is_file():
        raise ActionError(f"backup not found: {backup_id}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    target = Path(manifest["path"])
    kind = manifest.get("kind", "file")
    if kind == "dir":
        raise ActionError("directory backups are not supported for restore")
    if not manifest.get("existed"):
        if target.is_dir() and not target.is_symlink():
            raise ActionError("target is now a directory; refusing to remove")
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return {"restored": str(target), "id": backup_id, "removed": True}
    if kind == "symlink":
        if target.exists() or target.is_symlink():
            target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(manifest.get("link_target", ""), target)
        return {"restored": str(target), "id": backup_id, "symlink": True}
    src = bdir / "data" / str(target).lstrip("/")
    if not src.is_file():
        raise ActionError(f"backup data missing for {backup_id}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".restore-{secrets.token_hex(3)}")
    shutil.copy2(src, tmp)
    os.replace(tmp, target)
    return {"restored": str(target), "id": backup_id}


def action_net_info(cfg: dict, params: dict) -> dict:
    result: dict = {"hostname": os.uname().nodename, "interfaces": [], "routes": [], "dns": []}
    ip_exe = cfg.get("ip", "/usr/bin/ip")
    if Path(ip_exe).is_file() or shutil.which(ip_exe):
        addr = run_command(cfg, [ip_exe, "-j", "addr", "show"], timeout=15)
        if addr["exit_code"] == 0:
            try:
                result["interfaces"] = json.loads(addr["stdout"])
            except ValueError:
                result["addresses_raw"] = addr["stdout"]
        route = run_command(cfg, [ip_exe, "-j", "route", "show"], timeout=15)
        if route["exit_code"] == 0:
            try:
                result["routes"] = json.loads(route["stdout"])
            except ValueError:
                result["routes_raw"] = route["stdout"]
    try:
        for line in Path("/etc/resolv.conf").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "nameserver":
                result["dns"].append(parts[1])
    except OSError:
        pass
    return result


def action_user_list(cfg: dict, params: dict) -> dict:
    groups_by_user: dict[str, list[str]] = {}
    try:
        for entry in grp.getgrall():
            for member in entry.gr_mem:
                groups_by_user.setdefault(member, []).append(entry.gr_name)
    except OSError:
        pass
    users = []
    for pw in pwd.getpwall():
        groups = groups_by_user.get(pw.pw_name, [])
        try:
            primary = grp.getgrgid(pw.pw_gid).gr_name
            if primary not in groups:
                groups = [primary] + groups
        except KeyError:
            pass
        users.append({
            "name": pw.pw_name, "uid": pw.pw_uid, "gid": pw.pw_gid,
            "home": pw.pw_dir, "shell": pw.pw_shell, "groups": groups,
        })
    return {"count": len(users), "users": users}


def action_audit_tail(cfg: dict, params: dict) -> dict:
    lines = params.get("lines", 50)
    if not isinstance(lines, int) or lines <= 0 or lines > 1000:
        raise ActionError("'lines' must be an integer between 1 and 1000")
    audit = Path(cfg.get("audit_log", "/var/log/reichos/agent.log"))
    if not audit.is_file():
        return {"path": str(audit), "lines": []}
    text = audit.read_text(encoding="utf-8", errors="replace").splitlines()
    out = []
    for line in text[-lines:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"raw": line})
    return {"path": str(audit), "lines": out}


# name -> (handler, mutating)
ACTIONS: dict[str, tuple] = {
    "ping": (action_ping, False),
    "agent.status": (action_agent_status, False),
    "agent.lock": (action_agent_lock, True),
    "agent.unlock": (action_agent_unlock, True),
    "system.info": (action_system_info, False),
    "shell.run": (action_shell_run, True),
    "pkg.search": (action_pkg_search, False),
    "pkg.info": (action_pkg_info, False),
    "pkg.list": (action_pkg_list, False),
    "pkg.sync": (action_pkg_sync, True),
    "pkg.install": (action_pkg_install, True),
    "pkg.remove": (action_pkg_remove, True),
    "pkg.upgrade": (action_pkg_upgrade, True),
    "service.list": (action_service_list, False),
    "service.status": (action_service_status, False),
    "service.start": (_service_control("start"), True),
    "service.stop": (_service_control("stop"), True),
    "service.restart": (_service_control("restart"), True),
    "service.enable": (_service_control("enable"), True),
    "service.disable": (_service_control("disable"), True),
    "service.logs": (action_service_logs, False),
    "sysctl.get": (action_sysctl_get, False),
    "sysctl.set": (action_sysctl_set, True),
    "file.read": (action_file_read, False),
    "file.list": (action_file_list, False),
    "file.write": (action_file_write, True),
    "file.delete": (action_file_delete, True),
    "backup.list": (action_backup_list, False),
    "backup.restore": (action_backup_restore, True),
    "net.info": (action_net_info, False),
    "user.list": (action_user_list, False),
    "audit.tail": (action_audit_tail, False),
}


def action_meta(name: str) -> ActionMeta:
    handler, mutating = ACTIONS[name]
    return ActionMeta(name=name, mutating=bool(mutating))
