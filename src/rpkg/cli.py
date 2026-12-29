"""Command line interface for rpkg (pacman-style operations)."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from . import __version__
from .config import DEFAULT_CONFIG, Config, ConfigError, load_config
from .db import LocalDB
from .models import PackageError, PkgMeta, is_package_file
from .repo import RepoError, load_sync_dbs, repo_add, repo_remove, sync_all
from .resolver import (
    ResolveError,
    Universe,
    resolve_install,
    resolve_remove,
    resolve_upgrade,
)
from .transaction import (
    LockError,
    TransactionError,
    download_package,
    execute_install_plan,
    human_size,
    remove_package,
    transaction_lock,
)

HELP = """\
usage: rpkg <operation> [options] [targets]

operations:
  -S, --sync [targets]     install packages from repositories
      -y                   refresh package databases (-Syu / -Sy)
      -u                   upgrade installed packages
      -s                   search repositories (-Ss <regex>)
      -i                   show repository package info (-Si <pkg>)
      -w                   download only (-Sw)
  -U, --upgrade <files>    install local package files
  -R, --remove <targets>   remove installed packages
      -s                   also remove unneeded dependencies
      -n                   do not save modified config files as .pacsave
      -c                   cascade removal of dependent packages
  -Q, --query [targets]    query the local package database
      -i                   package info (-Qi)
      -l                   list files owned by package (-Ql)
      -o                   find owner of a file (-Qo <path>)
      -s                   search installed packages (-Qs <regex>)
      -e                   only explicitly installed packages
      -d                   only dependencies
  repo-add <db> <pkg...>   add packages to a repository database
  repo-remove <db> <name...> remove packages from a repository database

options:
  --root <dir>             operate on an alternate root filesystem
  --config <file>          alternate configuration (default /etc/rpkg/rpkg.conf)
  --noconfirm              do not ask for confirmation
  --needed                 skip reinstallation of up-to-date packages
  --no-scripts             do not run package install scriptlets
  -h, --help               show this help
  -V, --version            show version
"""


class Options:
    def __init__(self) -> None:
        self.op: str | None = None
        self.flags: set[str] = set()
        self.targets: list[str] = []
        self.noconfirm = False
        self.needed = False
        self.no_scripts = False
        self.root: str | None = None
        self.config: str | None = None


def parse_args(argv: list[str]) -> Options:
    opts = Options()
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            opts.targets.extend(argv[i + 1:])
            break
        if arg in ("-h", "--help"):
            print(HELP)
            raise SystemExit(0)
        if arg in ("-V", "--version"):
            print(f"rpkg {__version__}")
            raise SystemExit(0)
        if arg == "--noconfirm":
            opts.noconfirm = True
        elif arg == "--needed":
            opts.needed = True
        elif arg == "--no-scripts":
            opts.no_scripts = True
        elif arg == "--root":
            i += 1
            if i >= len(argv):
                raise SystemExit("error: --root requires an argument")
            opts.root = argv[i]
        elif arg.startswith("--root="):
            opts.root = arg.split("=", 1)[1]
        elif arg == "--config":
            i += 1
            if i >= len(argv):
                raise SystemExit("error: --config requires an argument")
            opts.config = argv[i]
        elif arg.startswith("--config="):
            opts.config = arg.split("=", 1)[1]
        elif arg == "--sync":
            opts.op = "S"
        elif arg == "--remove":
            opts.op = "R"
        elif arg == "--query":
            opts.op = "Q"
        elif arg == "--upgrade":
            opts.op = "U"
        elif arg.startswith("--"):
            raise SystemExit(f"error: unknown option {arg}")
        elif arg.startswith("-") and len(arg) > 1:
            chars = arg[1:]
            first = chars[0]
            if opts.op is None and first in "SRQU":
                opts.op = first
                opts.flags.update(chars[1:])
            else:
                opts.flags.update(chars)
        else:
            opts.targets.append(arg)
        i += 1
    return opts


def _fmt_date(ts: int) -> str:
    if not ts:
        return "None"
    return time.strftime("%a %d %b %Y %I:%M:%S %p %Z", time.localtime(ts))


def _joined(values: list[str] | None) -> str:
    return "  ".join(values) if values else "None"


def print_info(meta: PkgMeta, *, local: bool = False) -> None:
    rows: list[tuple[str, str]] = [
        ("Name", meta.name),
        ("Version", meta.version),
        ("Description", meta.desc or "None"),
        ("Architecture", meta.arch or "any"),
        ("URL", meta.url or "None"),
        ("Licenses", _joined(meta.license)),
        ("Groups", _joined(meta.groups)),
        ("Provides", _joined(meta.provides)),
        ("Depends On", _joined(meta.depends)),
        ("Conflicts With", _joined(meta.conflicts)),
        ("Replaces", _joined(meta.replaces)),
    ]
    if local:
        rows.extend([
            ("Installed Size", human_size(meta.installed_size)),
            ("Install Date", _fmt_date(meta.install_date)),
            ("Install Reason", "Explicitly installed" if meta.explicit else "Installed as a dependency"),
            ("Install Script", "Yes" if meta.install_script else "No"),
        ])
    else:
        rows.extend([
            ("Download Size", human_size(meta.csize)),
            ("Installed Size", human_size(meta.installed_size)),
            ("Packager", meta.packager or "None"),
            ("Build Date", _fmt_date(meta.builddate)),
            ("Repository", meta.repo or "None"),
            ("SHA-256 Sum", meta.sha256 or "None"),
        ])
    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        print(f"{key:<{width}} : {value}")


def _search_sync(universe: Universe, local: LocalDB, pattern: str) -> int:
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        print(f"error: invalid regular expression: {exc}", file=sys.stderr)
        return 1
    hits = 0
    for repo_name in universe.repo_order:
        for meta in sorted(universe.repos[repo_name], key=lambda m: m.name):
            if pattern in (meta.name, meta.desc) or rx.search(meta.name) or rx.search(meta.desc or ""):
                inst = local.get(meta.name)
                suffix = ""
                if inst is not None:
                    suffix = " [installed]" if inst.version == meta.version else f" [installed: {inst.version}]"
                print(f"{meta.repo}/{meta.name} {meta.version}{suffix}")
                print(f"    {meta.desc}")
                hits += 1
    return 0 if hits else 1


def _prompt(noconfirm: bool, question: str) -> bool:
    if noconfirm or not sys.stdin.isatty():
        return True
    try:
        answer = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes")


def _load_cfg(opts: Options) -> Config:
    return load_config(
        opts.config or os.environ.get("RPKG_CONFIG", DEFAULT_CONFIG),
        root_override=opts.root,
    )


def _op_sync(cfg: Config, opts: Options) -> int:
    flags = opts.flags
    mutating = bool(flags & {"y", "u", "w"}) or (bool(opts.targets) and "i" not in flags and "s" not in flags)
    universe: Universe | None = None
    local: LocalDB | None = None

    def prepare() -> tuple[Universe, LocalDB]:
        nonlocal universe, local
        if universe is None:
            universe = Universe(load_sync_dbs(cfg), arch=cfg.arch)
        if local is None:
            local = LocalDB(cfg)
        return universe, local

    def run() -> int:
        if "y" in flags:
            failures, _ = sync_all(cfg)
            if failures and not opts.targets and "u" not in flags and "s" not in flags and "i" not in flags:
                return 1

        if "s" in flags:
            universe, local = prepare()
            pattern = " ".join(opts.targets) if opts.targets else ".*"
            return _search_sync(universe, local, pattern)

        if "i" in flags:
            universe, local = prepare()
            if not opts.targets:
                print("error: no targets specified (use -h for help)", file=sys.stderr)
                return 1
            rc = 0
            for target in opts.targets:
                meta = universe.find_exact(target) or universe.find_provider(target)
                if meta is None:
                    print(f"error: package '{target}' was not found", file=sys.stderr)
                    rc = 1
                    continue
                print_info(meta)
                if len(opts.targets) > 1:
                    print()
            return rc

        universe, local = prepare()
        if opts.targets:
            plan = resolve_install(
                universe, local, opts.targets, needed=opts.needed, arch=cfg.arch
            )
        elif "u" in flags:
            plan = resolve_upgrade(universe, local)
        else:
            if "y" in flags:
                return 0
            print("error: no targets specified (use -h for help)", file=sys.stderr)
            return 1

        if not plan.items and not plan.replaced_removals:
            print(" there is nothing to do")
            return 0
        if not _prompt(opts.noconfirm, ":: Proceed with installation?"):
            print(" cancelled")
            return 1
        execute_install_plan(
            cfg,
            local,
            plan,
            no_scripts=opts.no_scripts,
            download_only="w" in flags,
        )
        return 0

    if mutating:
        with transaction_lock(cfg):
            return run()
    return run()


def _op_upgrade_local(cfg: Config, opts: Options) -> int:
    if not opts.targets:
        print("error: no targets specified (use -h for help)", file=sys.stderr)
        return 1
    with transaction_lock(cfg):
        local = LocalDB(cfg)
        sync = load_sync_dbs(cfg)
        universe = Universe(sync, arch=cfg.arch)
        plan = resolve_install(
            universe, local, opts.targets, needed=opts.needed, arch=cfg.arch
        )
        if not plan.items:
            print(" there is nothing to do")
            return 0
        if not _prompt(opts.noconfirm, ":: Proceed with installation?"):
            print(" cancelled")
            return 1
        execute_install_plan(cfg, local, plan, no_scripts=opts.no_scripts)
    return 0


def _op_remove(cfg: Config, opts: Options) -> int:
    if not opts.targets:
        print("error: no targets specified (use -h for help)", file=sys.stderr)
        return 1
    flags = opts.flags
    with transaction_lock(cfg):
        local = LocalDB(cfg)
        remove = resolve_remove(
            local,
            opts.targets,
            recursive="s" in flags,
            cascade="c" in flags,
        )
        print("\nPackages ({})".format(len(remove)))
        for meta in remove:
            print(f"    {meta.name} {meta.version}")
        print()
        if not _prompt(opts.noconfirm, ":: Do you want to remove these packages?"):
            print(" cancelled")
            return 1
        for meta in remove:
            current = local.get(meta.name)
            if current is None:
                continue
            remove_package(
                cfg,
                local,
                current,
                nosave="n" in flags,
                no_scripts=opts.no_scripts,
            )
    return 0


def _op_query(cfg: Config, opts: Options) -> int:
    local = LocalDB(cfg)
    flags = opts.flags
    packages = local.all()

    if "o" in flags:
        if not opts.targets:
            print("error: no file was specified", file=sys.stderr)
            return 1
        rc = 0
        for target in opts.targets:
            p = Path(target)
            if p.is_absolute():
                try:
                    rel = str(p.relative_to(cfg.root))
                except ValueError:
                    rel = str(p)
            else:
                candidate = Path(target).resolve()
                try:
                    rel = str(candidate.relative_to(cfg.root))
                except ValueError:
                    rel = target
            owner = local.owner_of(rel)
            if owner is None:
                print(f"error: No package owns {target}", file=sys.stderr)
                rc = 1
            else:
                print(f"{target} is owned by {owner.name} {owner.version}")
        return rc

    if "i" in flags:
        targets = opts.targets or [m.name for m in packages]
        rc = 0
        for idx, target in enumerate(targets):
            meta = local.get(target)
            if meta is None:
                print(f"error: package '{target}' was not found", file=sys.stderr)
                rc = 1
                continue
            print_info(meta, local=True)
            if idx != len(targets) - 1:
                print()
        return rc

    if "l" in flags:
        if not opts.targets:
            print("error: no targets specified (use -h for help)", file=sys.stderr)
            return 1
        rc = 0
        for target in opts.targets:
            meta = local.get(target)
            if meta is None:
                print(f"error: package '{target}' was not found", file=sys.stderr)
                rc = 1
                continue
            prefix = str(cfg.root) if cfg.root != Path("/") else ""
            for entry in meta.files:
                print(f"{meta.name} {prefix}/{entry}")
        return rc

    if "s" in flags:
        pattern = " ".join(opts.targets) if opts.targets else ".*"
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            print(f"error: invalid regular expression: {exc}", file=sys.stderr)
            return 1
        hits = 0
        for meta in packages:
            if rx.search(meta.name) or rx.search(meta.desc or ""):
                if "e" in flags and not meta.explicit:
                    continue
                if "d" in flags and meta.explicit:
                    continue
                print(f"local/{meta.name} {meta.version}")
                print(f"    {meta.desc}")
                hits += 1
        return 0 if hits else 1

    selected = packages
    if "e" in flags:
        selected = [m for m in selected if m.explicit]
    if "d" in flags:
        selected = [m for m in selected if not m.explicit]

    if opts.targets:
        rc = 0
        for target in opts.targets:
            meta = local.get(target)
            if meta is None:
                print(f"error: package '{target}' was not found", file=sys.stderr)
                rc = 1
            else:
                print(f"{meta.name} {meta.version}")
        return rc
    for meta in selected:
        print(f"{meta.name} {meta.version}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(HELP, end="")
        return 1
    if argv[0] in ("repo-add", "repo-remove"):
        cmd, args = argv[0], argv[1:]
        if len(args) < 2:
            print(f"error: usage: rpkg {cmd} <db> <pkg|name>...", file=sys.stderr)
            return 1
        try:
            if cmd == "repo-add":
                repo_add(args[0], args[1:])
            else:
                repo_remove(args[0], args[1:])
        except (PackageError, RepoError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0

    try:
        opts = parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, str):
            print(code, file=sys.stderr)
            return 1
        return int(code or 0)

    if opts.op is None:
        print("error: no operation specified (use -h for help)", file=sys.stderr)
        return 1

    try:
        cfg = _load_cfg(opts)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        if opts.op == "S":
            return _op_sync(cfg, opts)
        if opts.op == "U":
            return _op_upgrade_local(cfg, opts)
        if opts.op == "R":
            return _op_remove(cfg, opts)
        if opts.op == "Q":
            return _op_query(cfg, opts)
        print(f"error: unsupported operation {opts.op}", file=sys.stderr)
        return 1
    except (ResolveError, TransactionError, LockError, PackageError, RepoError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
