"""reichosctl: command line client for reichos-agentd."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .protocol import AgentError, request


def _add_pkg(sub: argparse._SubParsersAction) -> None:
    pkg = sub.add_parser("pkg", help="package operations (rpkg)")
    p = pkg.add_subparsers(dest="pkg_cmd", required=True)
    s = p.add_parser("search", help="search repositories")
    s.add_argument("query", nargs="*")
    s = p.add_parser("info", help="show repository package info")
    s.add_argument("name")
    p.add_parser("list", help="list installed packages")
    p.add_parser("sync", help="refresh package databases")
    s = p.add_parser("install", help="install packages")
    s.add_argument("packages", nargs="+")
    s = p.add_parser("remove", help="remove packages")
    s.add_argument("packages", nargs="+")
    s.add_argument("--keep-deps", action="store_true", help="do not autoremove unneeded dependencies")
    s.add_argument("--nosave", action="store_true", help="do not save modified configs")
    s.add_argument("--cascade", action="store_true", help="also remove dependent packages")
    s = p.add_parser("upgrade", help="upgrade installed packages")
    s.add_argument("--no-sync", action="store_true")


def _add_service(sub: argparse._SubParsersAction) -> None:
    svc = sub.add_parser("service", help="systemd service operations")
    p = svc.add_subparsers(dest="service_cmd", required=True)
    p.add_parser("list")
    for name in ("status", "start", "stop", "restart", "enable", "disable"):
        sp = p.add_parser(name)
        sp.add_argument("unit")
    sp = p.add_parser("logs")
    sp.add_argument("unit")
    sp.add_argument("-n", "--lines", type=int, default=100)


def _add_sysctl(sub: argparse._SubParsersAction) -> None:
    sc = sub.add_parser("sysctl", help="kernel parameters")
    p = sc.add_subparsers(dest="sysctl_cmd", required=True)
    sp = p.add_parser("get")
    sp.add_argument("key")
    sp = p.add_parser("set")
    sp.add_argument("key")
    sp.add_argument("value")
    sp.add_argument("--persist", action="store_true")


def _add_file(sub: argparse._SubParsersAction) -> None:
    f = sub.add_parser("file", help="file operations")
    p = f.add_subparsers(dest="file_cmd", required=True)
    sp = p.add_parser("read")
    sp.add_argument("path")
    sp.add_argument("--max-bytes", type=int, default=65536)
    sp = p.add_parser("write")
    sp.add_argument("path")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("-c", "--content")
    g.add_argument("--from-file")
    sp.add_argument("--mode")
    sp.add_argument("--no-backup", action="store_true")
    sp = p.add_parser("list")
    sp.add_argument("path", nargs="?", default="/")
    sp = p.add_parser("delete")
    sp.add_argument("path")
    sp.add_argument("--recursive", action="store_true")
    sp.add_argument("--no-backup", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reichosctl", description="Control the ReichOS system agent")
    parser.add_argument("--socket", default=None, help="agent socket path")
    parser.add_argument("--json", action="store_true", help="print raw JSON results")
    parser.add_argument("--version", action="version", version=f"reichosctl {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ping")
    sub.add_parser("status", help="show agent status")
    sub.add_parser("info", help="show system information")
    sub.add_parser("lock", help="block mutating actions")
    sub.add_parser("unlock", help="allow mutating actions again")

    sh = sub.add_parser("sh", help="run a shell command as root through the agent")
    sh.add_argument("command", nargs=argparse.REMAINDER)

    _add_pkg(sub)
    _add_service(sub)
    _add_sysctl(sub)
    _add_file(sub)

    net = sub.add_parser("net", help="network information")
    net.add_argument("net_cmd", choices=["info"], nargs="?", default="info")

    user = sub.add_parser("user", help="user information")
    user.add_argument("user_cmd", choices=["list"], nargs="?", default="list")

    backup = sub.add_parser("backup", help="manage automatic file backups")
    bp = backup.add_subparsers(dest="backup_cmd", required=True)
    bp.add_parser("list")
    br = bp.add_parser("restore")
    br.add_argument("id")

    audit = sub.add_parser("audit", help="show the agent audit log")
    audit.add_argument("-n", "--lines", type=int, default=50)
    return parser


def _build_request(args: argparse.Namespace) -> tuple[str, dict] | None:
    cmd = args.cmd
    if cmd in ("ping", "status", "lock", "unlock"):
        action = {"ping": "ping", "status": "agent.status", "lock": "agent.lock", "unlock": "agent.unlock"}[cmd]
        return action, {}
    if cmd == "info":
        return "system.info", {}
    if cmd == "sh":
        parts = list(args.command)
        if parts and parts[0] == "--":
            parts = parts[1:]
        command = " ".join(parts).strip()
        if not command:
            raise SystemExit("error: no command given (usage: reichosctl sh -- <command>)")
        return "shell.run", {"command": command}
    if cmd == "pkg":
        c = args.pkg_cmd
        if c == "search":
            return "pkg.search", {"query": " ".join(args.query)}
        if c == "info":
            return "pkg.info", {"name": args.name}
        if c == "list":
            return "pkg.list", {}
        if c == "sync":
            return "pkg.sync", {}
        if c == "install":
            return "pkg.install", {"packages": args.packages}
        if c == "remove":
            return "pkg.remove", {
                "packages": args.packages,
                "recursive": not args.keep_deps,
                "nosave": args.nosave,
                "cascade": args.cascade,
            }
        if c == "upgrade":
            return "pkg.upgrade", {"sync": not args.no_sync}
    if cmd == "service":
        c = args.service_cmd
        if c == "list":
            return "service.list", {}
        if c == "logs":
            return "service.logs", {"unit": args.unit, "lines": args.lines}
        return f"service.{c}", {"unit": args.unit}
    if cmd == "sysctl":
        if args.sysctl_cmd == "get":
            return "sysctl.get", {"key": args.key}
        return "sysctl.set", {"key": args.key, "value": args.value, "persist": args.persist}
    if cmd == "file":
        c = args.file_cmd
        if c == "read":
            return "file.read", {"path": args.path, "max_bytes": args.max_bytes}
        if c == "write":
            content = args.content
            if args.from_file is not None:
                content = Path(args.from_file).read_text(encoding="utf-8")
            params: dict = {"path": args.path, "content": content, "backup": not args.no_backup}
            if args.mode is not None:
                params["mode"] = args.mode
            return "file.write", params
        if c == "list":
            return "file.list", {"path": args.path}
        if c == "delete":
            return "file.delete", {"path": args.path, "recursive": args.recursive, "backup": not args.no_backup}
    if cmd == "net":
        return "net.info", {}
    if cmd == "user":
        return "user.list", {}
    if cmd == "backup":
        if args.backup_cmd == "list":
            return "backup.list", {}
        return "backup.restore", {"id": args.id}
    if cmd == "audit":
        return "audit.tail", {"lines": args.lines}
    raise SystemExit(f"error: unsupported command {cmd}")


def _print_result(result, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if isinstance(result, dict):
        if "exit_code" in result and "stdout" in result:
            if result.get("stdout"):
                print(result["stdout"], end="" if result["stdout"].endswith("\n") else "\n")
            if result.get("stderr"):
                print(result["stderr"], end="" if result["stderr"].endswith("\n") else "\n", file=sys.stderr)
            rc = int(result.get("exit_code") or 0)
            if result.get("timed_out"):
                print("error: command timed out", file=sys.stderr)
                return rc or 124
            return rc
        if "value" in result and "exit_code" in result:
            print(result["value"])
            return 0
        if "path" in result and "content" in result and "size" in result:
            print(result["content"], end="")
            return 0
        if "lines" in result and "path" in result and isinstance(result["lines"], list):
            for item in result["lines"]:
                if isinstance(item, dict) and "raw" not in item:
                    print(json.dumps(item, ensure_ascii=False))
                else:
                    print(item.get("raw", item) if isinstance(item, dict) else item)
            return 0
        if "backups" in result:
            for b in result["backups"]:
                print(f"{b.get('id')}  {b.get('action'):12}  {b.get('path')}")
            return 0
        if "users" in result:
            for u in result["users"]:
                print(f"{u['name']:<20} uid={u['uid']:<6} gid={u['gid']:<6} {u['home']:<20} {u['shell']}")
            return 0
        if "entries" in result and "count" in result:
            for e in result["entries"]:
                suffix = f" -> {e.get('target')}" if e.get("type") == "symlink" else ""
                print(f"{e['type']:<7} {e['mode']:>6} {e['size']:>10} {e['name']}{suffix}")
            return 0
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        action, params = _build_request(args)  # type: ignore[misc]
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
            return 1
        return int(exc.code or 0)
    try:
        result = request(action, params, socket_path=args.socket)
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _print_result(result, args.json)


if __name__ == "__main__":
    sys.exit(main())
