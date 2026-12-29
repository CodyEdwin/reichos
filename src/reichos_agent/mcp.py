"""reichos-mcp: MCP stdio server exposing ReichOS system control to OpenCode."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable

from . import __version__
from .protocol import AgentError, request

INSTRUCTIONS = (
    "You are connected to ReichOS through the 'reichos' system bridge. Its tools run with "
    "root privileges on this machine via reichos-agentd. Prefer the structured tools "
    "(pkg_install, service_restart, file_write, sysctl_set, ...) over run_command so actions "
    "are audited and file edits are backed up. Inspect before changing state (pkg_search, "
    "file_read, service_status, audit_tail), keep changes reversible, and use run_command for "
    "anything the structured tools do not cover. The agent uses rpkg (pacman-compatible) and "
    "can also manage services, files, users, sysctl and networking. Destructive commands "
    "matching deny patterns are rejected by the daemon's policy. File writes/deletes keep "
    "automatic backups restorable with backup_restore. If the agent is locked or in read-only "
    "mode, mutating tools will return a policy error explaining why."
)


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


def _str(desc: str) -> dict:
    return {"type": "string", "description": desc}


def _int(desc: str) -> dict:
    return {"type": "integer", "description": desc}


def _bool(desc: str) -> dict:
    return {"type": "boolean", "description": desc}


def _str_arr(desc: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": desc}


# Each tool spec: name, description, inputSchema, build(args)->(action, params), timeout
TOOL_SPECS: list[dict] = [
    {
        "name": "system_info",
        "description": "Show hostname, ReichOS version, kernel, uptime, load, memory, disk usage and installed package counts.",
        "inputSchema": _obj({}),
        "build": lambda a: ("system.info", {}),
    },
    {
        "name": "run_command",
        "description": "Run an arbitrary shell command as root through reichos-agentd (audited, timeout, output truncated). Use for operations not covered by structured tools. Dangerous patterns are denied by policy.",
        "inputSchema": _obj({
            "command": _str("Shell command to run with /bin/sh as root"),
            "timeout": _int("Timeout in seconds (default 120, max 3600)"),
            "cwd": _str("Working directory (default /)"),
        }, ["command"]),
        "build": lambda a: ("shell.run", {k: a[k] for k in ("command", "timeout", "cwd") if k in a}),
        "timeout": 3700,
    },
    {
        "name": "pkg_search",
        "description": "Search configured repositories (Arch + Athena + ReichOS) for packages via rpkg.",
        "inputSchema": _obj({"query": _str("Regex or package name to search for")}, ["query"]),
        "build": lambda a: ("pkg.search", {"query": a.get("query", "")}),
    },
    {
        "name": "pkg_info",
        "description": "Show repository metadata for a package (version, dependencies, provides, conflicts, size).",
        "inputSchema": _obj({"name": _str("Exact package name")}, ["name"]),
        "build": lambda a: ("pkg.info", {"name": a["name"]}),
    },
    {
        "name": "pkg_list",
        "description": "List all installed packages (name and version).",
        "inputSchema": _obj({}),
        "build": lambda a: ("pkg.list", {}),
    },
    {
        "name": "pkg_sync",
        "description": "Refresh package databases (rpkg -Sy).",
        "inputSchema": _obj({}),
        "build": lambda a: ("pkg.sync", {}),
        "timeout": 1000,
    },
    {
        "name": "pkg_install",
        "description": "Install packages from repositories with rpkg (-S --noconfirm). Dependencies are resolved automatically; installed packages are mirrored to pacman's local database.",
        "inputSchema": _obj({"packages": _str_arr("Package names to install")}, ["packages"]),
        "build": lambda a: ("pkg.install", {"packages": a["packages"]}),
        "timeout": 3700,
    },
    {
        "name": "pkg_remove",
        "description": "Remove installed packages with rpkg. Recursive autoremoves unneeded dependencies by default; cascade also removes dependent packages.",
        "inputSchema": _obj({
            "packages": _str_arr("Installed package names to remove"),
            "recursive": _bool("Autoremove unneeded dependencies (default true)"),
            "nosave": _bool("Do not save modified config files as .pacsave (default false)"),
            "cascade": _bool("Also remove packages that depend on the targets (default false)"),
        }, ["packages"]),
        "build": lambda a: ("pkg.remove", {k: a[k] for k in ("packages", "recursive", "nosave", "cascade") if k in a}),
        "timeout": 1900,
    },
    {
        "name": "pkg_upgrade",
        "description": "Upgrade installed packages with rpkg (-Syu, or -Su when sync=false).",
        "inputSchema": _obj({"sync": _bool("Refresh databases first (default true)")}),
        "build": lambda a: ("pkg.upgrade", {"sync": a.get("sync", True)}),
        "timeout": 3700,
    },
    {
        "name": "service_list",
        "description": "List systemd services and their load/active/sub states.",
        "inputSchema": _obj({}),
        "build": lambda a: ("service.list", {}),
    },
    {
        "name": "service_status",
        "description": "Show detailed systemd status for one unit.",
        "inputSchema": _obj({"unit": _str("Unit name, e.g. lightdm.service")}, ["unit"]),
        "build": lambda a: ("service.status", {"unit": a["unit"]}),
    },
    {
        "name": "service_start",
        "description": "Start a systemd unit now.",
        "inputSchema": _obj({"unit": _str("Unit name")}, ["unit"]),
        "build": lambda a: ("service.start", {"unit": a["unit"]}),
    },
    {
        "name": "service_stop",
        "description": "Stop a systemd unit now.",
        "inputSchema": _obj({"unit": _str("Unit name")}, ["unit"]),
        "build": lambda a: ("service.stop", {"unit": a["unit"]}),
    },
    {
        "name": "service_restart",
        "description": "Restart a systemd unit.",
        "inputSchema": _obj({"unit": _str("Unit name")}, ["unit"]),
        "build": lambda a: ("service.restart", {"unit": a["unit"]}),
    },
    {
        "name": "service_enable",
        "description": "Enable a systemd unit at boot.",
        "inputSchema": _obj({"unit": _str("Unit name")}, ["unit"]),
        "build": lambda a: ("service.enable", {"unit": a["unit"]}),
    },
    {
        "name": "service_disable",
        "description": "Disable a systemd unit at boot.",
        "inputSchema": _obj({"unit": _str("Unit name")}, ["unit"]),
        "build": lambda a: ("service.disable", {"unit": a["unit"]}),
    },
    {
        "name": "service_logs",
        "description": "Read recent journal logs for a systemd unit.",
        "inputSchema": _obj({"unit": _str("Unit name"), "lines": _int("Number of lines (default 100)")}, ["unit"]),
        "build": lambda a: ("service.logs", {"unit": a["unit"], "lines": a.get("lines", 100)}),
    },
    {
        "name": "sysctl_get",
        "description": "Read a kernel sysctl parameter (e.g. net.ipv4.ip_forward).",
        "inputSchema": _obj({"key": _str("Sysctl key")}, ["key"]),
        "build": lambda a: ("sysctl.get", {"key": a["key"]}),
    },
    {
        "name": "sysctl_set",
        "description": "Set a sysctl parameter at runtime, optionally persisting it to /etc/sysctl.d/99-reichos.conf (with backup).",
        "inputSchema": _obj({
            "key": _str("Sysctl key"), "value": _str("New value"),
            "persist": _bool("Persist across reboots (default false)"),
        }, ["key", "value"]),
        "build": lambda a: ("sysctl.set", {"key": a["key"], "value": a["value"], "persist": a.get("persist", False)}),
    },
    {
        "name": "file_read",
        "description": "Read a file from the filesystem (UTF-8 text; binary files return base64). Output is size-limited.",
        "inputSchema": _obj({"path": _str("Absolute path"), "max_bytes": _int("Maximum bytes to return (default 65536)")}, ["path"]),
        "build": lambda a: ("file.read", {k: a[k] for k in ("path", "max_bytes") if k in a}),
    },
    {
        "name": "file_list",
        "description": "List directory entries with type, mode, size, owner and mtime.",
        "inputSchema": _obj({"path": _str("Directory path (default /)")}),
        "build": lambda a: ("file.list", {"path": a.get("path", "/")}),
    },
    {
        "name": "file_write",
        "description": "Write a text file as root. Creates parent directories, preserves existing mode unless 'mode' is given, and backs up the previous file automatically (restorable via backup_restore).",
        "inputSchema": _obj({
            "path": _str("Absolute path"), "content": _str("Complete new file content"),
            "mode": _str("Optional octal mode such as '0644'"),
        }, ["path", "content"]),
        "build": lambda a: ("file.write", {k: a[k] for k in ("path", "content", "mode") if k in a}),
    },
    {
        "name": "file_delete",
        "description": "Delete a file, symlink or (with recursive=true) directory. Regular files are backed up first; top-level system directories and virtual filesystems are protected.",
        "inputSchema": _obj({
            "path": _str("Absolute path"), "recursive": _bool("Delete directories recursively (default false)"),
        }, ["path"]),
        "build": lambda a: ("file.delete", {k: a[k] for k in ("path", "recursive") if k in a}),
    },
    {
        "name": "backup_list",
        "description": "List automatic backups made by file_write/file_delete/sysctl_set.",
        "inputSchema": _obj({}),
        "build": lambda a: ("backup.list", {}),
    },
    {
        "name": "backup_restore",
        "description": "Restore a previous file version from a backup id (or remove a file created after the backup).",
        "inputSchema": _obj({"id": _str("Backup id from backup_list")}, ["id"]),
        "build": lambda a: ("backup.restore", {"id": a["id"]}),
    },
    {
        "name": "network_info",
        "description": "Show network interfaces/addresses, routes and DNS servers.",
        "inputSchema": _obj({}),
        "build": lambda a: ("net.info", {}),
    },
    {
        "name": "user_list",
        "description": "List local user accounts with uid, gid, home, shell and groups.",
        "inputSchema": _obj({}),
        "build": lambda a: ("user.list", {}),
    },
    {
        "name": "audit_tail",
        "description": "Show the most recent entries of the agent audit log (every privileged action is recorded).",
        "inputSchema": _obj({"lines": _int("Number of lines (default 50)")}),
        "build": lambda a: ("audit.tail", {"lines": a.get("lines", 50)}),
    },
    {
        "name": "agent_status",
        "description": "Show the agent version, policy mode, lock state and paths.",
        "inputSchema": _obj({}),
        "build": lambda a: ("agent.status", {}),
    },
    {
        "name": "agent_lock",
        "description": "Engage the kill switch: block all mutating agent actions until agent_unlock is called.",
        "inputSchema": _obj({}),
        "build": lambda a: ("agent.lock", {}),
    },
    {
        "name": "agent_unlock",
        "description": "Release the agent kill switch so mutating actions are allowed again.",
        "inputSchema": _obj({}),
        "build": lambda a: ("agent.unlock", {}),
    },
]

TOOLS_BY_NAME = {spec["name"]: spec for spec in TOOL_SPECS}


def _format_result(result: Any) -> tuple[str, bool]:
    if isinstance(result, dict):
        if "exit_code" in result and "stdout" in result:
            text = result.get("stdout", "")
            if result.get("stderr"):
                text += ("\n" if text and not text.endswith("\n") else "") + "[stderr]\n" + result["stderr"]
            rc = int(result.get("exit_code") or 0)
            if rc != 0 or result.get("timed_out"):
                text = (text + "\n" if text and not text.endswith("\n") else text) + f"[exit code: {rc}]"
                return text, True
            return text, False
        if "value" in result and "exit_code" in result:
            if result["exit_code"] == 0:
                return str(result["value"]), False
            return f"error: sysctl exited {result['exit_code']}: {result.get('stderr', '')}", True
        if "path" in result and "content" in result and "size" in result:
            return result["content"], False
        return json.dumps(result, indent=2, ensure_ascii=False), False
    return str(result), False


def _handle_message(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    is_notification = "id" not in msg

    def ok(result: Any) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        params = msg.get("params") or {}
        version = params.get("protocolVersion") or "2025-11-25"
        return ok({
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "reichos", "version": __version__},
            "instructions": INSTRUCTIONS,
        })
    if is_notification:
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [
            {"name": s["name"], "description": s["description"], "inputSchema": s["inputSchema"]}
            for s in TOOL_SPECS
        ]})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        spec = TOOLS_BY_NAME.get(name)
        if spec is None:
            return ok({
                "content": [{"type": "text", "text": f"error: unknown tool {name!r}"}],
                "isError": True,
            })
        if not isinstance(arguments, dict):
            return ok({
                "content": [{"type": "text", "text": "error: tool arguments must be an object"}],
                "isError": True,
            })
        try:
            action, action_params = spec["build"](arguments)
            result = request(action, action_params, timeout=float(spec.get("timeout", 300)))
            text, is_error = _format_result(result)
        except AgentError as exc:
            text, is_error = f"error: {exc}", True
        except (KeyError, TypeError, ValueError) as exc:
            text, is_error = f"error: invalid arguments for {name}: {exc}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    if method in ("resources/list",):
        return ok({"resources": []})
    if method in ("prompts/list",):
        return ok({"prompts": []})
    return err(-32601, f"method not found: {method}")


def main(argv: list[str] | None = None) -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {exc}"}}
        else:
            if not isinstance(msg, dict):
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
            else:
                resp = _handle_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
