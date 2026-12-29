"""XFCE4 theme application, backup and restore logic.

This is the XFCE4 port of Athena's ``theme-switcher``. It keeps the same
design mapping (GTK theme, icon theme, cursor, wallpaper, Everblush xfwm4
theme, colorbase menu icons and optional kitty/tmux/VSCodium settings), but
adds safer backups, desktop wallpaper creation for fresh XFCE profiles and
idempotent apply/restore support.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from .catalog import DESIGNS, Design
from . import util

Log = Callable[[str], None]


class ThemeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# xfconf helpers
# ---------------------------------------------------------------------------


def _xfconf(*args: str):
    return subprocess.run(
        ["xfconf-query", *args], capture_output=True, text=True
    )


def xfconf_available() -> bool:
    if not shutil.which("xfconf-query"):
        return False
    try:
        return _xfconf("-c", "xsettings", "-l").returncode == 0
    except OSError:
        return False


def get_prop(channel: str, prop: str) -> str | None:
    r = _xfconf("-c", channel, "-p", prop)
    if r.returncode != 0:
        return None
    return r.stdout.rstrip("\n")


def set_prop(
    channel: str, prop: str, value: object, prop_type: str = "string"
) -> None:
    if get_prop(channel, prop) is None:
        args = [
            "-c",
            channel,
            "-p",
            prop,
            "-n",
            "-t",
            prop_type,
            "-s",
            str(value),
        ]
    else:
        args = ["-c", channel, "-p", prop, "-s", str(value)]
    r = _xfconf(*args)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip()
        raise ThemeError(f"xfconf-query {' '.join(args)} failed: {detail}")


def delete_prop(channel: str, prop: str, recursive: bool = False) -> None:
    args = ["-c", channel, "-p", prop, "-r"]
    if recursive:
        args.append("-R")
    _xfconf(*args)


def list_props(channel: str) -> dict[str, str]:
    r = _xfconf("-c", channel, "-lv")
    if r.returncode != 0:
        return {}
    props: dict[str, str] = {}
    for line in r.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            props[parts[0]] = parts[1]
        else:
            props[parts[0]] = ""
    return props


def infer_prop_type(prop: str, value: str) -> str:
    leaf = prop.rsplit("/", 1)[-1]
    if leaf in {"image-style", "color-style", "backdrop-cycle-timer"}:
        return "int"
    if str(value).lower() in {"true", "false"}:
        return "bool"
    return "string"


def monitor_connectors() -> list[str]:
    connectors: list[str] = []
    if shutil.which("xrandr"):
        r = subprocess.run(
            ["xrandr", "--query"], capture_output=True, text=True
        )
        if r.returncode == 0:
            for line in r.stdout.splitlines():
                m = re.match(r"^(\S+)\s+connected\b", line)
                if m:
                    connectors.append(m.group(1))
    if not connectors:
        for prop in list_props("displays"):
            m = re.match(r"^/Default/([^/]+)$", prop)
            if m:
                connectors.append(m.group(1))
    # keep order, remove duplicates
    return list(dict.fromkeys(connectors))


def backdrop_bases() -> list[str]:
    """Property bases (without /last-image) for the desktop backdrop."""
    props = list_props("xfce4-desktop")
    existing = sorted(
        p[: -len("/last-image")]
        for p in props
        if p.startswith("/backdrop/") and p.endswith("/last-image")
    )
    if existing:
        return existing

    try:
        workspace_count = int(get_prop("xfwm4", "/general/workspace_count") or 4)
    except (TypeError, ValueError):
        workspace_count = 4
    workspace_count = max(1, workspace_count)

    connectors = monitor_connectors() or ["0"]
    monitors = [f"monitor{c}" for c in connectors]
    # Legacy xfdesktop profiles use monitor0; keep it as a harmless fallback.
    if "monitor0" not in monitors:
        monitors.append("monitor0")

    bases: list[str] = []
    for monitor in monitors:
        for workspace in range(workspace_count):
            bases.append(
                f"/backdrop/screen0/{monitor}/workspace{workspace}"
            )
    return bases


def current_xfce_settings() -> dict[str, str | None]:
    return {
        "gtk_theme": get_prop("xsettings", "/Net/ThemeName"),
        "icon_theme": get_prop("xsettings", "/Net/IconThemeName"),
        "cursor_theme": get_prop("xsettings", "/Gtk/CursorThemeName"),
        "xfwm_theme": get_prop("xfwm4", "/general/theme"),
    }


def _read_state() -> dict:
    try:
        return json.loads(util.state_file().read_text())
    except (OSError, ValueError):
        return {}


def active_design() -> Design | None:
    """Return the Athena design currently applied to XFCE, if any."""
    settings = current_xfce_settings()
    state = _read_state()
    state_id = state.get("design")
    for design in DESIGNS:
        if (
            design.gtk_theme == settings["gtk_theme"]
            and design.icon_theme == settings["icon_theme"]
            and design.cursor_theme == settings["cursor_theme"]
        ):
            # If several designs share the same three values, trust state.
            if not state_id or design.id == state_id:
                return design
    if state_id:
        for design in DESIGNS:
            if design.id == state_id and design.gtk_theme == settings["gtk_theme"]:
                return design
    return None


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------


class Backup:
    """First-apply snapshot of the user's XFCE settings and touched files."""

    TRACKED_XFCONF = {
        "xsettings": [
            "/Net/ThemeName",
            "/Net/IconThemeName",
            "/Gtk/CursorThemeName",
        ],
        "xfwm4": ["/general/theme"],
    }

    def __init__(self) -> None:
        self.dir = util.backup_dir()
        self.files_dir = self.dir / "files"
        self.path = self.dir / "backup.json"
        self.manifest: dict = {}

    @classmethod
    def ensure(cls) -> "Backup":
        backup = cls()
        if backup.path.exists():
            try:
                backup.manifest = json.loads(backup.path.read_text())
                backup.files_dir.mkdir(parents=True, exist_ok=True)
                return backup
            except (OSError, ValueError):
                pass
        backup.dir.mkdir(parents=True, exist_ok=True)
        backup.files_dir.mkdir(parents=True, exist_ok=True)
        manifest: dict = {
            "created_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "xfconf": {},
            "desktop_props": {},
            "files": {},
        }
        for channel, props in cls.TRACKED_XFCONF.items():
            manifest["xfconf"][channel] = {}
            for prop in props:
                value = get_prop(channel, prop)
                manifest["xfconf"][channel][prop] = {
                    "exists": value is not None,
                    "value": value,
                }
        for prop, value in list_props("xfce4-desktop").items():
            if prop.startswith("/backdrop/"):
                manifest["desktop_props"][prop] = {
                    "value": value,
                    "type": infer_prop_type(prop, value),
                }
        backup.manifest = manifest
        backup.save()
        return backup

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.manifest, indent=2) + "\n")
        tmp.replace(self.path)

    @property
    def exists(self) -> bool:
        return self.path.exists()

    def track(self, path: str | Path) -> None:
        """Record a path before this tool modifies or replaces it."""
        key = str(Path(path).expanduser())
        files = self.manifest.setdefault("files", {})
        if key in files:
            return
        p = Path(key)
        entry: dict = {"existed": False}
        if p.exists() or p.is_symlink():
            entry["existed"] = True
            if p.is_symlink():
                entry["kind"] = "symlink"
                entry["link_target"] = os.readlink(p)
            elif p.is_dir():
                dest = self.files_dir / f"{len(files):04d}"
                shutil.copytree(p, dest, symlinks=True)
                entry["kind"] = "dir"
                entry["backup"] = dest.name
            else:
                dest = self.files_dir / f"{len(files):04d}"
                shutil.copy2(p, dest, follow_symlinks=False)
                entry["kind"] = "file"
                entry["backup"] = dest.name
        files[key] = entry
        self.save()

    def restore(self, log: Log = print) -> bool:
        for channel, props in self.manifest.get("xfconf", {}).items():
            for prop, data in props.items():
                if data.get("exists"):
                    set_prop(channel, prop, data.get("value", ""))
                else:
                    delete_prop(channel, prop)

        delete_prop("xfce4-desktop", "/backdrop", recursive=True)
        for prop, data in self.manifest.get("desktop_props", {}).items():
            set_prop(
                "xfce4-desktop",
                prop,
                data.get("value", ""),
                data.get("type", "string"),
            )

        for path, data in self.manifest.get("files", {}).items():
            p = Path(path)
            if data.get("existed"):
                backup_file = (
                    self.files_dir / data["backup"]
                    if data.get("backup")
                    else None
                )
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                elif p.exists() or p.is_symlink():
                    p.unlink()
                kind = data.get("kind")
                if kind == "symlink":
                    p.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(data["link_target"], p)
                elif kind == "dir":
                    assert backup_file is not None
                    shutil.copytree(backup_file, p, symlinks=True)
                else:
                    assert backup_file is not None
                    p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup_file, p)
            else:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                elif p.exists() or p.is_symlink():
                    p.unlink()

        shutil.rmtree(self.dir, ignore_errors=True)
        state = util.state_file()
        if state.exists():
            state.unlink()
        _reload_desktop()
        _update_icon_cache()
        log("Restored the previous XFCE4 theme.")
        return True


def restore_backup(log: Log = print) -> bool:
    backup = Backup()
    if not backup.exists:
        log("No Reich theme backup was found.")
        return False
    try:
        backup.manifest = json.loads(backup.path.read_text())
    except (OSError, ValueError) as exc:
        raise ThemeError(f"cannot read theme backup: {exc}") from exc
    return backup.restore(log)


def has_backup() -> bool:
    return (util.backup_dir() / "backup.json").exists()


# ---------------------------------------------------------------------------
# Asset lookup
# ---------------------------------------------------------------------------


def _find_theme_dir(name: str) -> Path | None:
    bases = [
        Path.home() / ".themes",
        Path.home() / ".local" / "share" / "themes",
        Path("/usr/local/share/themes"),
        Path("/usr/share/themes"),
    ]
    for base in bases:
        candidate = base / name
        if candidate.is_dir():
            return candidate
    return None


def _find_icon_dir(name: str) -> Path | None:
    bases = [
        Path.home() / ".icons",
        Path.home() / ".local" / "share" / "icons",
        Path("/usr/local/share/icons"),
        Path("/usr/share/icons"),
    ]
    for base in bases:
        candidate = base / name
        if candidate.is_dir():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Apply helpers
# ---------------------------------------------------------------------------


def update_settings_ini(text: str, values: dict[str, str]) -> str:
    """Update keys in a GTK settings.ini style file, preserving other lines."""
    lines = text.splitlines() if text else []
    start: int | None = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if stripped[1:-1].strip() == "Settings":
                start = i
                break
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[Settings]")
        start = len(lines) - 1
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = i
            break

    seen: set[str] = set()
    for i in range(start + 1, end):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key in values:
            lines[i] = f"{key}={values[key]}"
            seen.add(key)

    insert_at = end
    for key, value in values.items():
        if key not in seen:
            lines.insert(insert_at, f"{key}={value}")
            insert_at += 1
    return "\n".join(lines).rstrip("\n") + "\n"


def _update_gtk3(design: Design, backup: Backup, log: Log) -> None:
    path = util.config_home() / "gtk-3.0" / "settings.ini"
    backup.track(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(errors="replace") if path.exists() else ""
    updated = update_settings_ini(
        existing,
        {
            "gtk-theme-name": design.gtk_theme,
            "gtk-icon-theme-name": design.icon_theme,
            "gtk-cursor-theme-name": design.cursor_theme,
        },
    )
    path.write_text(updated)
    log(f"Updated {path}")


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _update_gtk4(design: Design, backup: Backup, log: Log) -> None:
    cfg = util.config_home()
    gtk4_dir = cfg / "gtk-4.0"
    assets_link = cfg / "assets"
    theme_dir = _find_theme_dir(design.gtk_theme)
    if theme_dir is None:
        return

    backup.track(gtk4_dir)
    backup.track(assets_link)
    _remove_path(gtk4_dir)
    gtk4_dir.mkdir(parents=True, exist_ok=True)

    theme_gtk4 = theme_dir / "gtk-4.0"
    if theme_gtk4.is_dir():
        for name in ("assets", "gtk.css", "gtk-dark.css"):
            source = theme_gtk4 / name
            if source.exists():
                os.symlink(source, gtk4_dir / name)

    _remove_path(assets_link)
    theme_assets = theme_dir / "assets"
    if theme_assets.is_dir():
        os.symlink(theme_assets, assets_link)
    log(f"Linked GTK4 assets for {design.gtk_theme}")


def _copy_tree_tracked(
    source: Path, dest_dir: Path, backup: Backup, suffix: str = "*.svg"
) -> int:
    count = 0
    if not source.is_dir():
        return 0
    dest_dir.mkdir(parents=True, exist_ok=True)
    for file in sorted(source.glob(suffix)):
        if not file.is_file():
            continue
        dest = dest_dir / file.name
        backup.track(dest)
        shutil.copy2(file, dest)
        count += 1
    return count


def _apply_colorbase_icons(design: Design, backup: Backup, log: Log) -> None:
    base = Path(design.colorbase_icons_dir)
    if not base.is_dir():
        log(
            f"Colorbase icons not found at {base}; skipping Athena menu icons."
        )
        return
    hicolor = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable"
    count = 0
    for kind in ("apps", "categories"):
        count += _copy_tree_tracked(base / kind, hicolor / kind, backup)
    kando_root = util.config_home() / "kando"
    if kando_root.is_dir():
        kando = kando_root / "icon-themes" / "reich-theme"
        for kind in ("apps", "categories"):
            _copy_tree_tracked(base / kind, kando, backup)
    log(f"Copied {count} Athena menu icons into hicolor.")


def _normalize_theme_filename(name: str) -> str:
    return name.lower().replace("-", "").replace("_", "")


def _find_kitty_theme(design: Design) -> Path | None:
    search_dirs = [
        util.config_home() / "kitty" / "kitty-themes" / "themes",
        Path("/etc/skel/.config/kitty"),
    ]
    wanted = _normalize_theme_filename(design.kitty_theme)
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for file in sorted(directory.iterdir()):
            if not file.is_file() or file.suffix != ".conf":
                continue
            if _normalize_theme_filename(file.name) == wanted:
                return file
    return None


def _apply_optional_apps(design: Design, backup: Backup, log: Log) -> None:
    # kitty: only touch configs when the user already has a kitty directory.
    kitty_dir = util.config_home() / "kitty"
    if kitty_dir.is_dir():
        source = _find_kitty_theme(design)
        if source is not None:
            target = kitty_dir / "current-theme.conf"
            backup.track(target)
            shutil.copy2(source, target)
            log(f"Updated kitty theme from {source.name}")

    # tmux: mirror upstream's @tmux_power_theme replacement.
    tmux_conf = Path.home() / ".tmux.conf"
    if tmux_conf.is_file():
        text = tmux_conf.read_text(errors="replace")
        new_text, count = re.subn(
            r"set -g @tmux_power_theme.*",
            f"set -g @tmux_power_theme '{design.tmux_theme}'",
            text,
        )
        if count and new_text != text:
            backup.track(tmux_conf)
            tmux_conf.write_text(new_text)
            log(f"Updated tmux theme to {design.tmux_theme}")

    # VSCodium: only when the user already has a settings.json.
    vscodium = (
        util.config_home() / "VSCodium" / "User" / "settings.json"
    )
    if vscodium.is_file():
        text = vscodium.read_text(errors="replace")
        pattern = r'("workbench\.colorTheme"\s*:\s*)"[^"]*"'
        new_text, count = re.subn(
            pattern, rf'\1"{design.codium_theme}"', text
        )
        if count and new_text != text:
            backup.track(vscodium)
            vscodium.write_text(new_text)
            log(f"Updated VSCodium theme to {design.codium_theme}")


def _reload_desktop() -> None:
    if shutil.which("xfdesktop"):
        subprocess.run(
            ["xfdesktop", "--reload"], capture_output=True, text=True
        )


def _update_icon_cache() -> None:
    cache_tool = shutil.which("gtk-update-icon-cache")
    hicolor = Path.home() / ".local" / "share" / "icons" / "hicolor"
    if cache_tool and hicolor.is_dir():
        subprocess.run(
            [cache_tool, "-f", "-t", str(hicolor)],
            capture_output=True,
            text=True,
        )


def validate_design_assets(design: Design) -> None:
    missing: list[str] = []
    if _find_theme_dir(design.gtk_theme) is None:
        missing.append(f"GTK theme '{design.gtk_theme}'")
    if _find_icon_dir(design.icon_theme) is None:
        missing.append(f"icon theme '{design.icon_theme}'")
    if _find_icon_dir(design.cursor_theme) is None:
        missing.append(f"cursor theme '{design.cursor_theme}'")
    if not Path(design.background).is_file():
        missing.append(f"wallpaper '{design.background}'")
    if missing:
        raise ThemeError(
            f"{design.name} needs {'; '.join(missing)}. "
            f"Install its package first: reich-theme install {design.id}"
        )


def _apply_xfconf(design: Design, log: Log) -> None:
    log(f"Applying GTK theme: {design.gtk_theme}")
    set_prop("xsettings", "/Net/ThemeName", design.gtk_theme)
    log(f"Applying icon theme: {design.icon_theme}")
    set_prop("xsettings", "/Net/IconThemeName", design.icon_theme)
    log(f"Applying cursor theme: {design.cursor_theme}")
    set_prop("xsettings", "/Gtk/CursorThemeName", design.cursor_theme)

    if _find_theme_dir(design.xfwm_theme) is not None:
        set_prop("xfwm4", "/general/theme", design.xfwm_theme)
        log(f"Applying xfwm4 theme: {design.xfwm_theme}")
    else:
        log(
            f"xfwm4 theme '{design.xfwm_theme}' not found; leaving window decorations alone."
        )

    bases = backdrop_bases()
    for base in bases:
        set_prop(
            "xfce4-desktop", f"{base}/last-image", design.background
        )
        set_prop(
            "xfce4-desktop", f"{base}/image-style", 5, "int"
        )
    if bases:
        log(f"Applying wallpaper: {design.background_name}")


def apply_design(design: Design, log: Log = print) -> None:
    if not xfconf_available():
        raise ThemeError(
            "Could not reach the XFCE4 xfconf session. "
            "Run this inside an XFCE4 desktop session."
        )
    validate_design_assets(design)

    backup = Backup.ensure()
    _apply_xfconf(design, log)
    _update_gtk3(design, backup, log)
    _update_gtk4(design, backup, log)
    _apply_colorbase_icons(design, backup, log)
    _apply_optional_apps(design, backup, log)

    state = {
        "design": design.id,
        "name": design.name,
        "package": design.package,
        "applied_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    util.config_dir().mkdir(parents=True, exist_ok=True)
    util.state_file().write_text(json.dumps(state, indent=2) + "\n")

    _reload_desktop()
    _update_icon_cache()
    log(
        f"Applied Athena design '{design.name}' "
        f"(GTK: {design.gtk_theme}, icons: {design.icon_theme}, cursor: {design.cursor_theme})."
    )
