"""Desktops and display managers that reichos-installer can install."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class DesktopOption:
    id: str
    name: str
    description: str
    packages: list[str] = field(default_factory=list)
    session_candidates: list[str] = field(default_factory=list)
    default_dm: str = "lightdm"
    start_command: str = "startxfce4"
    included: bool = False


@dataclass(frozen=True)
class DisplayManagerOption:
    id: str
    name: str
    description: str
    packages: list[str] = field(default_factory=list)
    service: str = "lightdm.service"
    included: bool = False


DESKTOPS: dict[str, DesktopOption] = {
    "xfce": DesktopOption(
        id="xfce",
        name="XFCE 4",
        description="Lightweight GTK desktop included on the live image, with the Athena Sweet theme and Reich Theme Manager preinstalled.",
        packages=[],
        session_candidates=["xfce"],
        default_dm="lightdm",
        start_command="startxfce4",
        included=True,
    ),
    "plasma": DesktopOption(
        id="plasma",
        name="KDE Plasma",
        description="Modern Qt/KDE desktop (plasma-meta + Dolphin, Konsole, Kate). Download required.",
        packages=["plasma-meta", "dolphin", "konsole", "kate"],
        session_candidates=["plasma", "plasmax11", "plasma-x11"],
        default_dm="sddm",
        start_command="startplasma-x11",
    ),
    "gnome": DesktopOption(
        id="gnome",
        name="GNOME",
        description="GNOME desktop (gnome group). Download required.",
        packages=["gnome", "gnome-tweaks"],
        session_candidates=["gnome-xorg", "gnome"],
        default_dm="gdm",
        start_command="gnome-session",
    ),
    "cinnamon": DesktopOption(
        id="cinnamon",
        name="Cinnamon",
        description="Traditional Cinnamon desktop with Nemo and GNOME Terminal. Download required.",
        packages=["cinnamon", "gnome-terminal", "nemo-fileroller", "gnome-system-monitor"],
        session_candidates=["cinnamon"],
        default_dm="lightdm",
        start_command="cinnamon-session-cinnamon",
    ),
    "mate": DesktopOption(
        id="mate",
        name="MATE",
        description="Classic GNOME 2 lineage desktop (mate + mate-extra groups). Download required.",
        packages=["mate", "mate-extra"],
        session_candidates=["mate"],
        default_dm="lightdm",
        start_command="mate-session",
    ),
    "lxqt": DesktopOption(
        id="lxqt",
        name="LXQt",
        description="Lightweight Qt desktop (lxqt group + QTerminal). Download required.",
        packages=["lxqt", "qterminal", "oxygen-icons"],
        session_candidates=["lxqt"],
        default_dm="sddm",
        start_command="startlxqt",
    ),
    "budgie": DesktopOption(
        id="budgie",
        name="Budgie",
        description="Modern desktop built on GNOME technologies. Download required.",
        packages=["budgie", "gnome-terminal", "nemo"],
        session_candidates=["budgie-desktop", "budgie"],
        default_dm="lightdm",
        start_command="budgie-desktop",
    ),
    "i3": DesktopOption(
        id="i3",
        name="i3 (tiling)",
        description="Minimal tiling window manager with i3status, dmenu and XTerm. Download required, keyboard driven.",
        packages=["i3-wm", "i3status", "i3lock", "dmenu", "xterm", "feh", "xfce4-terminal"],
        session_candidates=["i3"],
        default_dm="lightdm",
        start_command="i3",
    ),
}

DISPLAY_MANAGERS: dict[str, DisplayManagerOption] = {
    "lightdm": DisplayManagerOption(
        id="lightdm",
        name="LightDM",
        description="Included on the live image with the GTK greeter. Lightweight and works with every desktop.",
        packages=[],
        service="lightdm.service",
        included=True,
    ),
    "sddm": DisplayManagerOption(
        id="sddm",
        name="SDDM",
        description="Qt-based display manager with Wayland and X11 session support. Download required.",
        packages=["sddm"],
        service="sddm.service",
    ),
    "gdm": DisplayManagerOption(
        id="gdm",
        name="GDM",
        description="GNOME display manager (best with GNOME, works with other sessions). Download required.",
        packages=["gdm"],
        service="gdm.service",
    ),
    "lxdm": DisplayManagerOption(
        id="lxdm",
        name="LXDM",
        description="Very small GTK display manager. Download required.",
        packages=["lxdm"],
        service="lxdm.service",
    ),
    "greetd": DisplayManagerOption(
        id="greetd",
        name="greetd + tuigreet",
        description="Minimal console/TUI login manager; configure sessions with tuigreet. Download required.",
        packages=["greetd", "greetd-tuigreet"],
        service="greetd.service",
    ),
}


def plan_desktop_packages(desktop_id: str, dm_id: str, extra: list[str] | None = None) -> list[str]:
    """Return the ordered, de-duplicated package list for a desktop + DM choice."""
    if desktop_id not in DESKTOPS:
        raise ValueError(f"unknown desktop: {desktop_id}")
    if dm_id not in DISPLAY_MANAGERS:
        raise ValueError(f"unknown display manager: {dm_id}")
    result: list[str] = []
    seen: set[str] = set()
    for pkg in [*DESKTOPS[desktop_id].packages, *DISPLAY_MANAGERS[dm_id].packages, *(extra or [])]:
        if pkg and pkg not in seen:
            seen.add(pkg)
            result.append(pkg)
    return result


def find_session_file(root: str | Path, desktop_id: str) -> str | None:
    """Find the .desktop session file for a desktop under root; return its stem."""
    desktop = DESKTOPS.get(desktop_id)
    if desktop is None:
        return None
    root = Path(root)
    dirs = [root / "usr/share/xsessions", root / "usr/share/wayland-sessions",
            root / "usr/local/share/xsessions"]
    for cand in desktop.session_candidates:
        for d in dirs:
            if (d / f"{cand}.desktop").is_file():
                return cand
    # Any xsession whose name starts with the desktop id is a reasonable guess.
    for d in dirs:
        if d.is_dir():
            for f in sorted(d.glob("*.desktop")):
                if f.stem == desktop_id or f.stem.startswith(desktop_id + "-"):
                    return f.stem
    return None


def render_lightdm_session(root: str | Path, desktop_id: str) -> str:
    session = find_session_file(root, desktop_id) or DESKTOPS[desktop_id].session_candidates[0]
    return f"[Seat:*]\nuser-session={session}\n"
