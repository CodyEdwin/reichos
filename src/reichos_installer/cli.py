"""Command line front-end for reichos-installer (non-interactive installs)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .backend import Installer
from .catalog import DESKTOPS, DISPLAY_MANAGERS
from .config import InstallConfig
from .system import InstallError, is_efi, list_disks


def _human_size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TiB"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reichos-installer",
        description="Install ReichOS to a disk. Run without arguments on a live desktop to open the GUI.",
    )
    parser.add_argument("--gui", action="store_true", help="force the GTK 3 graphical installer")
    parser.add_argument("--cli", action="store_true", help="force the non-interactive command line installer")
    parser.add_argument("--config", help="JSON install configuration file")
    parser.add_argument("--disk", help="target disk to erase and install to (e.g. /dev/sda)")
    parser.add_argument("--target-dir", help="install into an existing directory (testing)")
    parser.add_argument("--source", help="path to airootfs.sfs (default: auto-detect live image)")
    parser.add_argument("--source-dir", help="copy the root filesystem from a directory (testing)")
    parser.add_argument("--username", help="name of the first user")
    parser.add_argument("--fullname", help="full name for the first user")
    parser.add_argument("--password", help="password for the first user")
    parser.add_argument("--password-file", help="read the user password from a file")
    parser.add_argument("--root-password", help="root password (default: root account stays locked)")
    parser.add_argument("--hostname", help="hostname (default: reichos)")
    parser.add_argument("--timezone", help="timezone, e.g. Europe/Berlin (default: UTC)")
    parser.add_argument("--locale", help="locale, e.g. en_US.UTF-8 (default: en_US.UTF-8)")
    parser.add_argument("--keymap", help="console keymap (default: us)")
    parser.add_argument("--desktop", choices=list(DESKTOPS), help="desktop environment (default: xfce)")
    parser.add_argument("--display-manager", choices=list(DISPLAY_MANAGERS), help="display manager (default: lightdm)")
    parser.add_argument("--extra-package", action="append", default=[], help="additional package to install (repeatable)")
    parser.add_argument("--efi", dest="efi", action="store_true", default=None, help="force UEFI boot mode")
    parser.add_argument("--bios", dest="efi", action="store_false", help="force BIOS boot mode")
    parser.add_argument("--offline", action="store_true", help="refuse any network package installation")
    parser.add_argument("--skip-bootloader", action="store_true", help="do not install GRUB (testing)")
    parser.add_argument("--yes", action="store_true", help="confirm destructive installation without prompting")
    parser.add_argument("--dry-chroot", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help="print the final result as JSON")
    parser.add_argument("--list-disks", action="store_true", help="list candidate disks and exit")
    parser.add_argument("--list-desktops", action="store_true", help="list available desktops and exit")
    parser.add_argument("--list-dms", action="store_true", help="list available display managers and exit")
    parser.add_argument("--version", action="version", version=f"reichos-installer {__version__}")
    return parser


def _print_desktops() -> None:
    print("Desktop environments:")
    for d in DESKTOPS.values():
        mark = " (included offline)" if d.included else " (download required)"
        print(f"  {d.id:<10} {d.name}{mark}")
        print(f"             {d.description}")
    print("\nDisplay managers:")
    for m in DISPLAY_MANAGERS.values():
        mark = " (included offline)" if m.included else " (download required)"
        print(f"  {m.id:<10} {m.name}{mark}")
        print(f"             {m.description}")


def _read_password_file(path: str) -> str:
    data = Path(path).read_text(encoding="utf-8")
    return data.rstrip("\n")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_disks:
        for d in list_disks(include_loops=True):
            print(f"{d['path']:<16} {_human_size(d['size']):>10}  {d['model']} {d['transport']}".rstrip())
        return 0
    if args.list_desktops or args.list_dms:
        _print_desktops()
        return 0

    # Launch the GUI when asked, or when invoked with no arguments on a desktop.
    config_flags = any([
        args.config, args.disk, args.target_dir, args.username, args.password,
        args.password_file, args.gui, args.cli,
    ])
    graphical = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if args.gui or (not config_flags and graphical):
        from .gui import run as gui_run

        return gui_run()
    if not config_flags:
        parser.print_help()
        return 2

    try:
        if args.config:
            cfg = InstallConfig.from_json_file(args.config)
        else:
            cfg = InstallConfig()
        overrides = {
            "disk": args.disk,
            "target_dir": args.target_dir,
            "source": args.source,
            "source_dir": args.source_dir,
            "username": args.username,
            "fullname": args.fullname,
            "hostname": args.hostname,
            "timezone": args.timezone,
            "locale": args.locale,
            "keymap": args.keymap,
            "desktop": args.desktop,
            "display_manager": args.display_manager,
            "root_password": args.root_password,
            "offline": args.offline if args.offline else None,
            "skip_bootloader": args.skip_bootloader if args.skip_bootloader else None,
            "efi": args.efi,
        }
        for key, value in overrides.items():
            if value is not None:
                setattr(cfg, key, value)
        if args.password_file:
            cfg.password = _read_password_file(args.password_file)
        if args.password is not None:
            cfg.password = args.password
        if args.extra_package:
            cfg.extra_packages = list(cfg.extra_packages) + list(args.extra_package)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    errors = cfg.validate()
    if errors:
        for err in errors:
            print(f"error: {err}", file=sys.stderr)
        return 1

    if not args.yes:
        print("Refusing to modify disks without --yes. Planned configuration:")
        print(json.dumps(cfg.to_public_dict(), indent=2))
        return 2

    def log(line: str) -> None:
        print(line, flush=True)

    installer = Installer(cfg, log=log, dry_chroot=args.dry_chroot)
    try:
        result = installer.install()
    except InstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        log(f"ReichOS installed successfully ({result['desktop']} + {result['display_manager']}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
