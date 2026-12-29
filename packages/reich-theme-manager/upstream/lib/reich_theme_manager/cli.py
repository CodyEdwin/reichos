"""Command line interface for Reich Theme Manager."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, packages, xfce
from .catalog import DESIGNS, DESIGNS_BY_ID, resolve_design


def _log(message: str) -> None:
    print(message, flush=True)


def _status_for(design, active_id: str | None, repo_ok: bool) -> dict:
    status = packages.design_status(design)
    status["active"] = design.id == active_id
    status["repo_configured"] = repo_ok
    return status


def _list_command(args) -> int:
    repo_ok = packages.repo_configured()
    active = xfce.active_design() if xfce.xfconf_available() else None
    active_id = active.id if active else None
    rows = []
    for design in DESIGNS:
        status = _status_for(design, active_id, repo_ok)
        if status["active"]:
            label = "active"
        elif status["installed"]:
            label = f"installed ({status['installed_version']})"
        elif status["available"]:
            if status["missing_deps"]:
                label = (
                    "available; AUR deps: "
                    + ", ".join(status["missing_deps"])
                )
            else:
                label = f"available ({status['repo_version']})"
        else:
            label = "unavailable"
            if not repo_ok:
                label += " (Athena repo not enabled)"
            elif status["error"]:
                label += f" ({status['error']})"
        rows.append(
            {
                "id": design.id,
                "name": design.name,
                "package": design.package,
                "status": label,
                "active": status["active"],
                "installed": status["installed"],
                "available": status["available"],
                "missing_deps": status["missing_deps"],
            }
        )
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    headers = ("ID", "NAME", "PACKAGE", "STATUS")
    widths = [
        max(len(headers[i]), *(len(str(r[key])) for r in rows))
        for i, key in enumerate(("id", "name", "package"))
    ]
    print(
        f"{headers[0]:<{widths[0]}}  {headers[1]:<{widths[1]}}  "
        f"{headers[2]:<{widths[2]}}  {headers[3]}"
    )
    for row in rows:
        print(
            f"{row['id']:<{widths[0]}}  {row['name']:<{widths[1]}}  "
            f"{row['package']:<{widths[2]}}  {row['status']}"
        )
    if not repo_ok:
        print(
            "\nAthena repository is not enabled. Run scripts/setup-athena-repo.sh."
        )
    return 0


def _status_command(args) -> int:
    repo_ok = packages.repo_configured()
    print(f"Athena repository configured: {'yes' if repo_ok else 'no'}")
    if xfce.xfconf_available():
        settings = xfce.current_xfce_settings()
        active = xfce.active_design()
        print(f"Desktop session: XFCE4")
        print(f"Active Athena design: {active.name if active else 'none'}")
        print(f"  GTK theme:    {settings['gtk_theme']}")
        print(f"  Icon theme:   {settings['icon_theme']}")
        print(f"  Cursor theme: {settings['cursor_theme']}")
        print(f"  xfwm4 theme:  {settings['xfwm_theme']}")
    else:
        print("Desktop session: not an XFCE4 xfconf session")
    print(f"Backup available for restore: {'yes' if xfce.has_backup() else 'no'}")
    return 0


def _install_command(args) -> int:
    design = resolve_design(args.design)
    packages.install_design(design, log=_log)
    if getattr(args, "apply", False):
        xfce.apply_design(design, log=_log)
    return 0


def _apply_command(args) -> int:
    if args.auto:
        installed = [d for d in DESIGNS if packages.is_installed(d.package)]
        if not installed:
            raise xfce.ThemeError(
                "No Athena design package is installed. Install one with: reich-theme use <design>"
            )
        state = xfce._read_state()
        chosen = None
        if state.get("design") in DESIGNS_BY_ID:
            candidate = DESIGNS_BY_ID[state["design"]]
            if candidate in installed:
                chosen = candidate
        if chosen is None:
            chosen = installed[0]
        if len(installed) > 1:
            _log(
                "Multiple designs installed; applying "
                f"{chosen.name}. Use 'reich-theme apply <design>' to pick another."
            )
        design = chosen
    else:
        if not args.design:
            raise xfce.ThemeError(
                "Specify a design, e.g. 'reich-theme apply temple', or use --auto"
            )
        design = resolve_design(args.design)
    xfce.apply_design(design, log=_log)
    return 0


def _use_command(args) -> int:
    design = resolve_design(args.design)
    if not packages.is_installed(design.package):
        packages.install_design(design, log=_log)
    xfce.apply_design(design, log=_log)
    return 0


def _restore_command(args) -> int:
    if not xfce.has_backup():
        _log("No Reich theme backup was found.")
        return 1
    xfce.restore_backup(log=_log)
    return 0


def _gui_command(args) -> int:
    from . import gui

    return gui.main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reich-theme",
        description="Install and apply Athena OS themes on XFCE4.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("list", help="list Athena designs and their status")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=_list_command)

    p = sub.add_parser("status", help="show current XFCE4 theme and backup state")
    p.set_defaults(func=_status_command)

    p = sub.add_parser(
        "install", help="install a design package from the Athena repository"
    )
    p.add_argument("design")
    p.add_argument(
        "--apply", action="store_true", help="apply the design after installing"
    )
    p.set_defaults(func=_install_command)

    p = sub.add_parser("apply", help="apply an installed design to XFCE4")
    p.add_argument("design", nargs="?")
    p.add_argument(
        "-a",
        "--auto",
        action="store_true",
        help="apply the installed design (theme-switcher -a compatibility)",
    )
    p.set_defaults(func=_apply_command)

    p = sub.add_parser(
        "use", help="install the design if needed, then apply it to XFCE4"
    )
    p.add_argument("design")
    p.set_defaults(func=_use_command)

    p = sub.add_parser(
        "restore", help="restore the XFCE4 theme saved before the first apply"
    )
    p.set_defaults(func=_restore_command)

    p = sub.add_parser(
        "gui", aliases=["manager"], help="open the graphical theme manager"
    )
    p.set_defaults(func=_gui_command)
    return parser


KNOWN_COMMANDS = {"list", "status", "install", "apply", "use", "restore", "gui", "manager"}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return _gui_command([])
        build_parser().print_help()
        return 0

    # Allow `reich-theme temple` as shorthand for `reich-theme use temple`.
    if argv and not argv[0].startswith("-") and argv[0] not in KNOWN_COMMANDS:
        try:
            design = resolve_design(argv[0])
            argv = ["use", design.id, *argv[1:]]
        except ValueError:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (packages.PackageError, xfce.ThemeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
