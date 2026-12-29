"""Small path helpers shared by the CLI, GUI and apply logic."""

from __future__ import annotations

import os
from pathlib import Path

from .catalog import Design


def config_home() -> Path:
    value = os.environ.get("XDG_CONFIG_HOME")
    if value:
        return Path(value)
    return Path.home() / ".config"


def config_dir() -> Path:
    """Directory where Reich Theme Manager keeps state and its backup."""
    return config_home() / "reich-theme"


def state_file() -> Path:
    return config_dir() / "state.json"


def backup_dir() -> Path:
    return config_dir() / "backup"


def share_dir() -> Path:
    """Locate this project's share directory in a repo or installed tree."""
    override = os.environ.get("REICH_THEME_MANAGER_SHARE")
    if override:
        return Path(override)

    here = Path(__file__).resolve()
    candidates = [
        # Source checkout: <repo>/lib/reich_theme_manager/util.py
        here.parents[2] / "share",
        # Installed with PREFIX=/usr/local:
        # <prefix>/lib/reich-theme-manager/reich_theme_manager/util.py
        here.parents[3] / "share" / "reich-theme-manager",
        Path("/usr/local/share/reich-theme-manager"),
        Path("/usr/share/reich-theme-manager"),
    ]
    for candidate in candidates:
        if (candidate / "previews").is_dir() or (candidate / "themes").is_dir():
            return candidate
    # Fall back to the first candidate so error messages are sensible.
    return candidates[0]


def preview_file(design: Design) -> Path | None:
    if not design.preview:
        return None
    candidate = share_dir() / "previews" / design.preview
    return candidate if candidate.is_file() else None


def human_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"
