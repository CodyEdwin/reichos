"""Catalog of Athena OS designs and their XFCE4 settings.

The values mirror Athena's upstream ``theme-switcher`` script, with a few
XFCE4-specific additions (previews, descriptions and accents for placeholders).
"""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Design:
    id: str
    name: str
    package: str
    gtk_theme: str
    icon_theme: str
    cursor_theme: str
    background: str
    colorbase: str
    xfwm_theme: str
    summary: str
    accent: str
    preview: str | None
    codium_theme: str
    kitty_theme: str
    tmux_theme: str

    @property
    def colorbase_icons_dir(self) -> str:
        return f"/usr/share/athena-{self.colorbase}-base/icons"

    @property
    def background_name(self) -> str:
        return self.background.rsplit("/", 1)[-1]


DESIGNS: tuple[Design, ...] = (
    Design(
        id="cyborg",
        name="Cyborg",
        package="athena-cyborg-design",
        gtk_theme="Gruvbox-Dark",
        icon_theme="Material-Black-Mango-Suru",
        cursor_theme="Fuchsia-Pop",
        background="/usr/share/backgrounds/athena/cyborg-gruv.png",
        colorbase="gruvbox",
        xfwm_theme="Everblush-xfwm",
        summary="Gruvbox cyberpunk palette with warm accents and Material Suru icons.",
        accent="#fabd2f",
        preview="cyborg.jpg",
        codium_theme="Gruvbox Material Dark",
        kitty_theme="gruvbox_dark.conf",
        tmux_theme="gold",
    ),
    Design(
        id="frost",
        name="Frost",
        package="athena-frost-design",
        gtk_theme="Tokyonight-Dark",
        icon_theme="FairyWren_Dark",
        cursor_theme="oreo_blue_cursors",
        background="/usr/share/backgrounds/athena/frost-daughter.png",
        colorbase="cyan",
        xfwm_theme="Everblush-xfwm",
        summary="Icy cyan Tokyo Night look paired with FairyWren dark icons.",
        accent="#7dcfff",
        preview=None,
        codium_theme="Tokyo Night Storm",
        kitty_theme="Tokyo_Night_Storm.conf",
        tmux_theme="sky",
    ),
    Design(
        id="graphite",
        name="Graphite",
        package="athena-graphite-design",
        gtk_theme="Graphite-Rimless-Dark",
        icon_theme="Tela-circle-black-dark",
        cursor_theme="Bibata-Modern-Ice",
        background="/usr/share/backgrounds/athena/arch-ascii.png",
        colorbase="blue",
        xfwm_theme="Everblush-xfwm",
        summary="Minimal rimless Graphite dark theme with Tela circle icons.",
        accent="#a6adc8",
        preview="graphite.jpg",
        codium_theme="Just Black",
        kitty_theme="Atom.conf",
        tmux_theme="snow",
    ),
    Design(
        id="hackthebox",
        name="Hack The Box",
        package="athena-htb-design",
        gtk_theme="Matrix-Dark",
        icon_theme="Matrix-Sweet",
        cursor_theme="Afterglow-Dracula-Green",
        background="/usr/share/backgrounds/athena/hackthebox.png",
        colorbase="green",
        xfwm_theme="Everblush-xfwm",
        summary="Green-on-black Matrix theme with Hack The Box branding.",
        accent="#9fef00",
        preview="hackthebox.jpg",
        codium_theme="Hack The Box",
        kitty_theme="Box.conf",
        tmux_theme="forest",
    ),
    Design(
        id="redmoon",
        name="Red Moon",
        package="athena-redmoon-design",
        gtk_theme="Nightfox-Dark",
        icon_theme="Material-Black-Cherry-Suru",
        cursor_theme="Bibata-Modern-DarkRed",
        background="/usr/share/backgrounds/athena/redmoon.png",
        colorbase="red",
        xfwm_theme="Everblush-xfwm",
        summary="Dark crimson Nightfox palette with cherry Suru icons.",
        accent="#e05a6d",
        preview="redmoon.jpg",
        codium_theme="red-blood",
        kitty_theme="CrayonPonyFish.conf",
        tmux_theme="redwine",
    ),
    Design(
        id="samurai",
        name="Samurai",
        package="athena-samurai-design",
        gtk_theme="Tokyonight-Dark",
        icon_theme="Tokyonight-Dark",
        cursor_theme="oreo_blue_cursors",
        background="/usr/share/backgrounds/athena/samurai-girl.png",
        colorbase="cyan",
        xfwm_theme="Everblush-xfwm",
        summary="Cold blue Tokyo Night design with matching Tokyonight icons.",
        accent="#7aa2f7",
        preview="samurai.jpg",
        codium_theme="Tokyo Night Storm",
        kitty_theme="Tokyo_Night_Storm.conf",
        tmux_theme="sky",
    ),
    Design(
        id="sweet",
        name="Sweet",
        package="athena-sweetdark-design",
        gtk_theme="Sweet-Dark-v40",
        icon_theme="candy-icons",
        cursor_theme="oreo_spark_purple_cursors",
        background="/usr/share/backgrounds/athena/neon-circle.png",
        colorbase="purple",
        xfwm_theme="Everblush-xfwm",
        summary="Neon purple Sweet Dark theme with candy icons. Needs two AUR icon packages on plain Arch.",
        accent="#d57bff",
        preview="sweet.jpg",
        codium_theme="Radical",
        kitty_theme="AdventureTime.conf",
        tmux_theme="violet",
    ),
    Design(
        id="temple",
        name="Temple",
        package="athena-temple-design",
        gtk_theme="Tokyonight-Dark",
        icon_theme="FairyWren_Dark",
        cursor_theme="oreo_blue_cursors",
        background="/usr/share/backgrounds/athena/temple.png",
        colorbase="cyan",
        xfwm_theme="Everblush-xfwm",
        summary="Athena's default cyan Temple theme with FairyWren icons.",
        accent="#56b6c2",
        preview="temple.jpg",
        codium_theme="Tokyo Night Storm",
        kitty_theme="Tokyo_Night_Storm.conf",
        tmux_theme="sky",
    ),
)

DESIGNS_BY_ID: dict[str, Design] = {d.id: d for d in DESIGNS}


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def resolve_design(value: str) -> Design:
    """Resolve an id, display name, package name or alias to a Design."""
    if not value:
        raise ValueError("empty design name")
    norm = _normalize(value)
    for design in DESIGNS:
        candidates = {
            design.id,
            design.name,
            design.package,
            design.package.removesuffix("-design"),
            design.gtk_theme,
        }
        if norm in {_normalize(c) for c in candidates}:
            return design
    # A few friendly aliases.
    aliases = {
        "htb": "hackthebox",
        "sweetdark": "sweet",
        "sweetdarkv40": "sweet",
        "red": "redmoon",
    }
    if norm in aliases:
        return DESIGNS_BY_ID[aliases[norm]]
    raise ValueError(
        f"unknown design {value!r}; available: " + ", ".join(d.id for d in DESIGNS)
    )
