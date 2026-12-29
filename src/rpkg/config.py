"""Configuration handling for rpkg (pacman.conf-style INI)."""

from __future__ import annotations

import platform
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = "/etc/rpkg/rpkg.conf"


class ConfigError(RuntimeError):
    pass


@dataclass
class RepoConfig:
    name: str
    servers: list[str] = field(default_factory=list)


@dataclass
class Config:
    config_path: Path
    root: Path
    dbpath: Path
    cachedir: Path
    logfile: Path
    pacman_local: Path | None
    arch: str
    repos: list[RepoConfig] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)

    def resolve(self, value: str, *, under_root: bool = True) -> Path:
        """Turn a config path into a host path, applying RootDir if needed."""
        p = Path(value)
        if not p.is_absolute():
            p = Path("/") / p
        if under_root and self.root != Path("/"):
            return self.root / p.relative_to("/")
        return p

    @property
    def sync_dir(self) -> Path:
        return self.dbpath / "sync"

    @property
    def local_dir(self) -> Path:
        return self.dbpath / "local"


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc


def _parse_servers(path: Path, lines: list[str], seen: set[Path] | None = None) -> list[str]:
    """Parse ``Server =`` / ``Include =`` directives from a mirrorlist."""
    seen = seen or set()
    servers: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        key = key.lower()
        if key == "server" and value:
            servers.append(value)
        elif key == "include" and value:
            inc = Path(value)
            candidates = [inc]
            if not inc.is_absolute():
                candidates = [path.parent / inc, inc]
            for cand in candidates:
                if cand.is_file() and cand not in seen:
                    seen.add(cand)
                    servers.extend(_parse_servers(cand, _read_lines(cand), seen))
                    break
    return servers


def load_config(
    config_path: str | Path = DEFAULT_CONFIG,
    root_override: str | Path | None = None,
    arch_override: str | None = None,
) -> Config:
    path = Path(config_path)
    lines = _read_lines(path)
    options: dict[str, str] = {}
    repos: list[RepoConfig] = []
    current: RepoConfig | None = None
    in_options = False

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if name == "options":
                in_options = True
                current = None
            else:
                in_options = False
                current = RepoConfig(name=name)
                repos.append(current)
            continue
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        lkey = key.lower()
        if in_options:
            options[lkey] = value
        elif current is not None:
            if lkey == "server" and value:
                current.servers.append(value)
            elif lkey == "include" and value:
                inc = Path(value)
                candidates = [inc]
                if not inc.is_absolute():
                    candidates = [path.parent / inc, inc]
                # With a RootDir, prefer the include under the root.
                if root_override and Path(root_override) != Path("/") and inc.is_absolute():
                    candidates.insert(0, Path(root_override) / inc.relative_to("/"))
                for cand in candidates:
                    if cand.is_file():
                        current.servers.extend(_parse_servers(cand, _read_lines(cand)))
                        break

    root_raw = root_override if root_override is not None else options.get("rootdir", "/")
    root = Path(root_raw).expanduser().resolve()

    def opt_path(name: str, default: str, under_root: bool = True) -> Path:
        value = options.get(name, default)
        p = Path(value).expanduser()
        if not p.is_absolute():
            p = Path("/") / p
        if under_root and root != Path("/"):
            p = root / p.relative_to("/")
        return p

    arch = arch_override or options.get("architecture") or platform.machine()
    if arch in ("auto", ""):
        arch = platform.machine()

    pacman_raw = options.get("pacmandb", "/var/lib/pacman/local")
    pacman_local: Path | None
    if pacman_raw.lower() in ("", "none", "no", "off", "false", "disabled"):
        pacman_local = None
    else:
        p = Path(pacman_raw).expanduser()
        if not p.is_absolute():
            p = Path("/") / p
        if root != Path("/") and not str(pacman_raw).startswith(str(root)):
            p = root / p.relative_to("/")
        pacman_local = p

    cfg = Config(
        config_path=path,
        root=root,
        dbpath=opt_path("dbpath", "/var/lib/rpkg"),
        cachedir=opt_path("cachedir", "/var/cache/rpkg/pkg"),
        logfile=opt_path("logfile", "/var/log/rpkg.log"),
        pacman_local=pacman_local,
        arch=arch,
        repos=repos,
        options=options,
    )
    return cfg


def substitute_server(server: str, repo: str, arch: str) -> str:
    return server.replace("$repo", repo).replace("$arch", arch)
