"""Install configuration and validation for reichos-installer."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

from .catalog import DESKTOPS, DISPLAY_MANAGERS

RESERVED_USERS = {
    "root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news",
    "uucp", "proxy", "www-data", "backup", "list", "irc", "gnats", "nobody",
    "systemd-network", "systemd-resolve", "systemd-timesync", "systemd-coredump",
    "dbus", "avahi", "colord", "polkitd", "rtkit", "usbmux", "sddm", "lightdm",
    "gdm", "geoclue", "flatpak", "tss", "uuidd", "greetd", "nm-openconnect",
    "nvidia-persistenced", "tor", "git", "http", "postgres", "redis", "reich",
}

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
HOSTNAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(_[A-Za-z]{2})?(\.[A-Za-z0-9-]+)?(@[A-Za-z0-9]+)?$")
TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*$")
KEYMAP_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


@dataclass
class InstallConfig:
    disk: str = ""
    username: str = ""
    password: str = ""
    fullname: str = ""
    hostname: str = "reichos"
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    keymap: str = "us"
    desktop: str = "xfce"
    display_manager: str = "lightdm"
    efi: bool | None = None
    filesystem: str = "ext4"
    root_password: str | None = None
    extra_packages: list[str] = field(default_factory=list)
    source: str | None = None
    source_dir: str | None = None
    target_dir: str | None = None
    offline: bool = False
    skip_bootloader: bool = False

    @classmethod
    def fields(cls) -> set[str]:
        return {f.name for f in fields(cls)}

    @classmethod
    def from_dict(cls, data: dict) -> "InstallConfig":
        unknown = set(data) - cls.fields()
        if unknown:
            raise ValueError(f"unknown config fields: {', '.join(sorted(unknown))}")
        return cls(**data)

    @classmethod
    def from_json_file(cls, path: str | Path) -> "InstallConfig":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("installer config must be a JSON object")
        return cls.from_dict(data)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.desktop not in DESKTOPS:
            errors.append(f"unknown desktop '{self.desktop}' (choose from {', '.join(DESKTOPS)})")
        if self.display_manager not in DISPLAY_MANAGERS:
            errors.append(
                f"unknown display manager '{self.display_manager}' "
                f"(choose from {', '.join(DISPLAY_MANAGERS)})"
            )
        if not self.target_dir and not self.disk:
            errors.append("a target disk is required (or target_dir for testing)")
        if not self.skip_bootloader and not self.target_dir:
            if self.efi is None and not self.disk:
                errors.append("cannot detect boot mode without a disk or efi flag")
        if not self.username:
            errors.append("username is required")
        elif not USERNAME_RE.match(self.username):
            errors.append("username must match ^[a-z_][a-z0-9_-]{0,31}$")
        elif self.username in RESERVED_USERS:
            errors.append(f"username '{self.username}' is reserved")
        if not self.password:
            errors.append("password is required")
        elif len(self.password) < 1:
            errors.append("password must not be empty")
        if not HOSTNAME_RE.match(self.hostname or ""):
            errors.append(f"invalid hostname '{self.hostname}'")
        if not LOCALE_RE.match(self.locale or ""):
            errors.append(f"invalid locale '{self.locale}'")
        if not TIMEZONE_RE.match(self.timezone or "") or ".." in (self.timezone or ""):
            errors.append(f"invalid timezone '{self.timezone}'")
        if not KEYMAP_RE.match(self.keymap or ""):
            errors.append(f"invalid keymap '{self.keymap}'")
        if self.filesystem != "ext4":
            errors.append("only the ext4 root filesystem is supported in 0.1")
        for pkg in self.extra_packages:
            if not re.match(r"^[A-Za-z0-9@_][A-Za-z0-9@._+:-]*$", pkg):
                errors.append(f"invalid extra package name '{pkg}'")
        return errors

    def to_public_dict(self) -> dict:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["password"] = "***" if self.password else ""
        data["root_password"] = "***" if self.root_password else None
        return data
