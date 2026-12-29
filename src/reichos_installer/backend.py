"""Backend engine for reichos-installer."""

from __future__ import annotations

import glob
import json
import os
import shutil
import stat
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable

from . import __version__
from .catalog import (
    DESKTOPS,
    DISPLAY_MANAGERS,
    find_session_file,
    plan_desktop_packages,
    render_lightdm_session,
)
from .config import InstallConfig
from .system import (
    Chroot,
    InstallError,
    assert_block_device,
    is_efi,
    partition_path,
    reread_partitions,
    run,
    wait_for_paths,
)

Log = Callable[[str], None]

GPT_EFI_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
GPT_BIOS_BOOT_TYPE = "21686148-6449-6E6F-744E-656564454649"
GPT_LINUX_TYPE = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"

LIVE_ARTIFACTS = [
    "etc/systemd/system/getty@tty1.service.d/autologin.conf",
    "etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf",
    "etc/systemd/system/getty@tty1.service.d/10-reichos-live.conf",
    "etc/systemd/system/multi-user.target.wants/reichos-live-setup.service",
    "etc/lightdm/lightdm.conf.d/50-reichos-live.conf",
    "etc/reichos/live",
    "etc/sudoers.d/10-reichos-live",
    "usr/lib/sysusers.d/reichos-live.conf",
    "usr/lib/tmpfiles.d/reichos-live.conf",
    "etc/mkinitcpio.conf.d/archiso.conf",
    "etc/systemd/system/multi-user.target.wants/reichos-live-setup.service",
    "usr/lib/systemd/system/reichos-live-setup.service",
    "usr/bin/reichos-live-setup",
]

INSTALLER_SUDOERS = """\
# ReichOS: members of wheel may administer the system (password required).
%wheel ALL=(ALL:ALL) ALL
Defaults:%wheel timestamp_timeout=15
"""

GREETD_CONFIG = """\
[terminal]
vt = 1

[default_session]
command = "tuigreet --time --remember"
user = "greetd"
"""


class Installer:
    def __init__(self, cfg: InstallConfig, log: Log | None = None, dry_chroot: bool = False):
        self.cfg = cfg
        self.log = log or (lambda line: print(line, flush=True))
        self.dry_chroot = dry_chroot
        self.efi = cfg.efi if cfg.efi is not None else is_efi()
        self.root: Path | None = None
        self.mode = "dir" if cfg.target_dir else "disk"
        self.root_part: str | None = None
        self.efi_part: str | None = None
        self._mounts: list[tuple[str, Path]] = []
        self.session_file: str | None = None
        self._temp_root: Path | None = None

    # ------------------------------------------------------------------ utils
    def run(self, cmd: list[str], **kwargs):
        kwargs.setdefault("log", self.log)
        return run(cmd, **kwargs)

    def _write(self, rel: str, content: str, mode: int = 0o644) -> None:
        assert self.root is not None
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        path.write_text(content, encoding="utf-8")
        try:
            os.chmod(path, mode)
        except OSError:
            pass

    def _read(self, rel: str, default: str = "") -> str:
        assert self.root is not None
        try:
            return (self.root / rel).read_text(encoding="utf-8")
        except OSError:
            return default

    # ------------------------------------------------------------ disk setup
    def _partition_script(self) -> str:
        if self.efi:
            first = f'start=2048, size=512M, type={GPT_EFI_TYPE}, name="EFI system"'
        else:
            first = f'start=2048, size=8M, type={GPT_BIOS_BOOT_TYPE}, name="BIOS boot"'
        return (
            "label: gpt\n"
            f"{first}\n"
            f'type={GPT_LINUX_TYPE}, name="ReichOS root"\n'
        )

    def _prepare_disk(self) -> None:
        cfg = self.cfg
        assert_block_device(cfg.disk)
        self.log(f":: Preparing disk {cfg.disk} ({'UEFI' if self.efi else 'BIOS'} / GPT)")
        self.run(["wipefs", "-a", cfg.disk], check=False)
        self.run(
            ["sfdisk", "--wipe", "always", "--wipe-partitions", "always", cfg.disk],
            input_text=self._partition_script(),
        )
        reread_partitions(cfg.disk)
        boot_num = 1
        root_num = 2
        self.root_part = partition_path(cfg.disk, root_num)
        self.efi_part = partition_path(cfg.disk, boot_num) if self.efi else None
        expected = [self.root_part] + ([self.efi_part] if self.efi_part else [])
        if not wait_for_paths(expected):
            reread_partitions(cfg.disk)
            if not wait_for_paths(expected, timeout=10):
                raise InstallError(f"partitions did not appear: {', '.join(expected)}")
        if self.efi_part:
            self.run(["mkfs.vfat", "-F32", "-n", "REICHOSEFI", self.efi_part])
        self.run(["mkfs.ext4", "-F", "-L", "REICHOS_ROOT", self.root_part])

    def _mount_root(self) -> None:
        assert self.root is not None and self.root_part is not None
        self.run(["mount", self.root_part, str(self.root)])
        self._mounts.append((self.root_part, self.root))

    def _mount_efi(self) -> None:
        assert self.root is not None and self.efi_part is not None
        efi_dir = self.root / "boot" / "efi"
        efi_dir.mkdir(parents=True, exist_ok=True)
        self.run(["mount", self.efi_part, str(efi_dir)])
        self._mounts.append((self.efi_part, efi_dir))

    def _cleanup_mounts(self) -> None:
        for _dev, target in reversed(self._mounts):
            r = run(["umount", str(target)], log=None, check=False)
            if r.returncode != 0:
                run(["umount", "-l", str(target)], log=None, check=False)
        self._mounts.clear()
        if self._temp_root is not None:
            shutil.rmtree(self._temp_root, ignore_errors=True)
            self._temp_root = None

    # ---------------------------------------------------------------- unpack
    def _find_source(self) -> tuple[str, Path]:
        cfg = self.cfg
        if cfg.source_dir:
            p = Path(cfg.source_dir)
            if not p.is_dir():
                raise InstallError(f"source_dir does not exist: {p}")
            return "dir", p
        env_source = os.environ.get("REICHOS_AIROOTFS_SFS")
        candidates: list[Path] = []
        if cfg.source:
            candidates.append(Path(cfg.source))
        if env_source:
            candidates.append(Path(env_source))
        candidates.append(Path("/run/archiso/bootmnt/arch/x86_64/airootfs.sfs"))
        candidates.extend(Path(p) for p in glob.glob("/run/archiso/bootmnt/arch/*/airootfs.sfs"))
        for cand in candidates:
            if cand.is_file():
                return "squashfs", cand
        raise InstallError(
            "could not find the live root filesystem (airootfs.sfs); "
            "pass --source or run from the ReichOS live image"
        )

    def _unpack(self) -> None:
        assert self.root is not None
        kind, source = self._find_source()
        self.log(f":: Unpacking live system from {source}")
        if kind == "dir":
            self.run(["cp", "-a", f"{source}/.", str(self.root)])
        else:
            self.run(["unsquashfs", "-f", "-no-xattrs", "-no-progress", "-d", str(self.root), str(source)])

    # ---------------------------------------------------------- system config
    def _prepare_resolv(self) -> None:
        assert self.root is not None
        target = self.root / "etc" / "resolv.conf"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = Path("/etc/resolv.conf").read_bytes()
        except OSError:
            return
        if target.is_symlink():
            target.unlink()
        target.write_bytes(data)

    def _remove_live_artifacts(self) -> None:
        assert self.root is not None
        cfg = self.cfg
        for rel in LIVE_ARTIFACTS:
            p = self.root / rel
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            parent = p.parent
            if parent != self.root:
                try:
                    parent.rmdir()
                except OSError:
                    pass
        live_home = self.root / "home" / "reich"
        if live_home.exists():
            shutil.rmtree(live_home, ignore_errors=True)
        # Strip the live account from account databases even if it was created
        # dynamically by the live image's sysusers configuration. Also remove
        # 'reich' from supplementary group member lists (wheel, audio, ...).
        for rel in ("etc/passwd", "etc/group", "etc/shadow", "etc/gshadow"):
            path = self.root / rel
            if not path.is_file() or path.is_symlink():
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            kept: list[str] = []
            for line in lines:
                parts = line.split(":")
                if parts[0] in ("reich", cfg.username):
                    continue
                if rel == "etc/group" and len(parts) >= 4 and parts[3]:
                    members = [m for m in parts[3].split(",") if m and m != "reich"]
                    parts[3] = ",".join(members)
                    line = ":".join(parts)
                elif rel == "etc/gshadow" and len(parts) >= 4:
                    changed = False
                    for idx in (2, 3):
                        if parts[idx]:
                            members = [m for m in parts[idx].split(",") if m and m != "reich"]
                            new_value = ",".join(members)
                            if new_value != parts[idx]:
                                parts[idx] = new_value
                                changed = True
                    if changed:
                        line = ":".join(parts)
                kept.append(line)
            path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        for rel in ("etc/systemd/system/getty@tty1.service.d", "etc/lightdm/lightdm.conf.d"):
            d = self.root / rel
            if d.is_dir():
                try:
                    d.rmdir()
                except OSError:
                    pass
        # Remove supplementary records for the live account.
        for rel in ("etc/subuid", "etc/subgid"):
            path = self.root / rel
            if path.is_file():
                lines = [l for l in path.read_text(encoding="utf-8").splitlines()
                         if not l.startswith("reich:")]
                path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def _configure_system(self, ch: Chroot) -> None:
        assert self.root is not None
        cfg = self.cfg
        self.log(":: Configuring system")
        self._write("etc/hostname", cfg.hostname + "\n")
        self._write(
            "etc/hosts",
            "127.0.0.1\tlocalhost\n"
            "::1\t\tlocalhost\n"
            f"127.0.1.1\t{cfg.hostname}.localdomain\t{cfg.hostname}\n",
        )
        zone = self.root / "usr/share/zoneinfo" / cfg.timezone
        if not zone.is_file():
            raise InstallError(f"unknown timezone: {cfg.timezone}")
        localtime = self.root / "etc" / "localtime"
        if localtime.exists() or localtime.is_symlink():
            localtime.unlink()
        localtime.symlink_to(f"/usr/share/zoneinfo/{cfg.timezone}")
        self._write("etc/timezone", cfg.timezone + "\n")

        # Locale
        locale = cfg.locale
        locale_gen = self._read("etc/locale.gen")
        lines = locale_gen.splitlines()
        entry = f"{locale} UTF-8"
        found = False
        out_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#") and stripped[1:].strip().startswith(locale + " "):
                out_lines.append(entry)
                found = True
            elif stripped.startswith(locale + " "):
                out_lines.append(entry)
                found = True
            else:
                out_lines.append(line)
        if not found:
            out_lines.append(entry)
        self._write("etc/locale.gen", "\n".join(out_lines) + "\n")
        ch.run(["locale-gen"])
        self._write("etc/locale.conf", f"LANG={locale}\n")
        self._write("etc/vconsole.conf", f"KEYMAP={cfg.keymap}\n")
        ch.run(["hwclock", "--systohc", "--utc"], check=False)

    # ---------------------------------------------------------- desktop/DM
    def _install_desktop(self, ch: Chroot) -> None:
        assert self.root is not None
        cfg = self.cfg
        desktop = DESKTOPS[cfg.desktop]
        dm = DISPLAY_MANAGERS[cfg.display_manager]
        packages = plan_desktop_packages(cfg.desktop, cfg.display_manager, cfg.extra_packages)
        if packages:
            if cfg.offline:
                raise InstallError(
                    "the selected desktop/display manager needs extra packages "
                    f"({', '.join(packages)}) which cannot be installed offline; "
                    "choose XFCE 4 + LightDM for an offline install"
                )
            self.log(
                f":: Installing {desktop.name} + {dm.name} packages (network): "
                + " ".join(packages)
            )
            ch.run(["pacman", "-Sy", "--noconfirm"])
            ch.run(["pacman", "-S", "--needed", "--noconfirm", *packages])

        if cfg.display_manager == "lightdm":
            self._write(
                "etc/lightdm/lightdm.conf.d/60-reichos.conf",
                render_lightdm_session(self.root, cfg.desktop),
            )
        elif cfg.display_manager == "greetd":
            self._write("etc/greetd/config.toml", GREETD_CONFIG)
        elif cfg.display_manager == "sddm":
            self._write(
                "etc/sddm.conf.d/10-reichos.conf",
                "[General]\nNumlock=on\nHaltCommand=/usr/bin/systemctl poweroff\n"
                "RebootCommand=/usr/bin/systemctl reboot\n",
            )
        self.session_file = find_session_file(self.root, cfg.desktop)

        # Ensure polkit agent for pkexec-based GUI helpers (Reich Theme Manager).
        if (self.root / "usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1").is_file():
            self._write(
                "etc/xdg/autostart/polkit-gnome-authentication-agent-1.desktop",
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=PolicyKit Authentication Agent\n"
                "Comment=PolicyKit Authentication Agent\n"
                "Exec=/usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1\n"
                "Terminal=false\n"
                "NoDisplay=true\n"
                "X-GNOME-Autostart-enabled=true\n",
            )

    # --------------------------------------------------------------- account
    def _create_user(self, ch: Chroot) -> None:
        assert self.root is not None
        cfg = self.cfg
        self.log(f":: Creating user {cfg.username}")
        ch.run(["groupadd", "-f", "reichos-agent"], check=False)
        existing: set[str] = set()
        try:
            for line in (self.root / "etc/group").read_text(encoding="utf-8").splitlines():
                if ":" in line:
                    existing.add(line.split(":", 1)[0])
        except OSError:
            pass
        wanted = ["wheel", "reichos-agent", "audio", "video", "storage", "optical",
                  "network", "rfkill", "users"]
        groups = [g for g in wanted if g in existing or g in ("wheel", "reichos-agent")]
        ch.run([
            "useradd", "-m", "-G", ",".join(groups), "-s", "/bin/bash",
            "-c", cfg.fullname or cfg.username, cfg.username,
        ])
        ch.run(["chown", "-R", f"{cfg.username}:{cfg.username}", f"/home/{cfg.username}"])
        ch.run(["chpasswd"], input_text=f"{cfg.username}:{cfg.password}\n")
        if cfg.root_password:
            ch.run(["chpasswd"], input_text=f"root:{cfg.root_password}\n")
        else:
            ch.run(["passwd", "-l", "root"], check=False)
        self._write("etc/sudoers.d/10-reichos", INSTALLER_SUDOERS, mode=0o440)
        os.chmod(self.root / "etc/sudoers.d/10-reichos", 0o440)

    # -------------------------------------------------------------- services
    def _enable_services(self, ch: Chroot) -> None:
        assert self.root is not None
        cfg = self.cfg
        dm = DISPLAY_MANAGERS[cfg.display_manager]
        self.log(":: Enabling services")
        for other in DISPLAY_MANAGERS.values():
            ch.run(["systemctl", "disable", other.service], check=False)
        for unit in (dm.service, "NetworkManager.service", "reichos-agentd.service"):
            ch.run(["systemctl", "enable", unit])
        ch.run(["systemctl", "enable", "bluetooth.service"], check=False)
        ch.run(["systemctl", "enable", "fstrim.timer"], check=False)
        ch.run(["systemctl", "enable", "serial-getty@ttyS0.service"], check=False)
        ch.run(["systemctl", "set-default", "graphical.target"], check=False)

    # ------------------------------------------------------------ bootloader
    def _prepare_kernel(self, ch: Chroot) -> None:
        """Install the kernel image into /boot and generate a real initramfs.

        The live airootfs has no kernel in /boot (archiso keeps it in the ISO's
        boot directory and cleans the pacstrap /boot), so without this step
        GRUB would have no kernel to boot. The kernel image lives in
        /usr/lib/modules/<release>/vmlinuz in the installed target.
        """
        assert self.root is not None
        boot = self.root / "boot"
        boot.mkdir(parents=True, exist_ok=True)
        modules = sorted((self.root / "usr/lib/modules").glob("*/vmlinuz"))
        if modules:
            shutil.copy2(modules[-1], boot / "vmlinuz-linux")
        else:
            candidates: list[Path] = []
            iso_boot = Path("/run/archiso/bootmnt/arch/boot")
            if iso_boot.is_dir():
                candidates.extend(sorted(iso_boot.glob("*/vmlinuz-linux")))
                candidates.extend(sorted(iso_boot.glob("*/vmlinuz")))
            if not candidates:
                raise InstallError("could not find a Linux kernel image (vmlinuz) to install in /boot")
            shutil.copy2(candidates[0], boot / "vmlinuz-linux")
        self.log(":: Generating initramfs (mkinitcpio -P)")
        ch.run(["mkinitcpio", "-P"])
        for name in ("initramfs-linux.img",):
            if not (boot / name).is_file() and not self.dry_chroot:
                raise InstallError(f"mkinitcpio did not produce /boot/{name}")

    def _install_bootloader(self, ch: Chroot) -> None:
        if self.cfg.skip_bootloader:
            self.log(":: Skipping bootloader (disabled by configuration)")
            return
        assert self.root is not None
        self.log(f":: Installing GRUB ({'UEFI' if self.efi else 'BIOS'})")
        self._prepare_kernel(ch)
        default_grub = self._read("etc/default/grub")
        if default_grub:
            lines = default_grub.splitlines()
            replaced = False
            for i, line in enumerate(lines):
                if line.startswith("GRUB_DISTRIBUTOR="):
                    lines[i] = 'GRUB_DISTRIBUTOR="ReichOS"'
                    replaced = True
            if not replaced:
                lines.append('GRUB_DISTRIBUTOR="ReichOS"')
            self._write("etc/default/grub", "\n".join(lines) + "\n")

        if self.efi:
            (self.root / "boot" / "efi").mkdir(parents=True, exist_ok=True)
            primary = ch.run(
                ["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi",
                 "--bootloader-id=ReichOS", "--recheck"],
                check=False,
            )
            removable = ch.run(
                ["grub-install", "--target=x86_64-efi", "--efi-directory=/boot/efi",
                 "--removable", "--no-nvram", "--recheck"],
                check=False,
            )
            if primary.returncode != 0 and removable.returncode != 0:
                raise InstallError(
                    "grub-install (UEFI) failed:\n" + (primary.stderr or removable.stderr or "")
                )
        else:
            ch.run(["grub-install", "--target=i386-pc", "--recheck", self.cfg.disk])
        ch.run(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"])

    # ----------------------------------------------------------------- fstab
    def _write_fstab(self) -> None:
        assert self.root is not None
        if self.mode != "disk" or self.root_part is None:
            fstab = self.root / "etc" / "fstab"
            if not fstab.exists():
                self._write("etc/fstab", "# /etc/fstab: static file system information\n")
            return
        self.log(":: Generating /etc/fstab")
        if shutil.which("genfstab"):
            proc = run(["genfstab", "-U", str(self.root)], log=None, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                self._write("etc/fstab", proc.stdout)
                return
        root_uuid = run(["blkid", "-s", "UUID", "-o", "value", self.root_part], log=None).stdout.strip()
        lines = [
            "# /etc/fstab: static file system information (generated by reichos-installer)",
            f"UUID={root_uuid}\t/\text4\trw,relatime\t0 1",
        ]
        if self.efi_part:
            efi_uuid = run(["blkid", "-s", "UUID", "-o", "value", self.efi_part], log=None).stdout.strip()
            lines.append(
                f"UUID={efi_uuid}\t/boot/efi\tvfat\trw,relatime,fmask=0022,dmask=0022,codepage=437,"
                "iocharset=ascii,shortname=mixed,utf8,errors=remount-ro\t0 2"
            )
        self._write("etc/fstab", "\n".join(lines) + "\n")

    # --------------------------------------------------------------- finalize
    def _rewrite_rpkg_conf(self) -> None:
        assert self.root is not None
        conf = self.root / "etc" / "rpkg" / "rpkg.conf"
        if not conf.is_file():
            return
        text = conf.read_text(encoding="utf-8", errors="replace")
        sections: list[tuple[str | None, list[str]]] = []
        current_name: str | None = None
        current_lines: list[str] = []
        for line in text.splitlines():
            if line.strip().startswith("[") and line.strip().endswith("]"):
                sections.append((current_name, current_lines))
                current_name = line.strip()[1:-1]
                current_lines = [line]
            else:
                current_lines.append(line)
        sections.append((current_name, current_lines))
        out: list[str] = []
        for name, lines in sections:
            block = "\n".join(lines)
            if name == "reichos" and "/opt/reichos/repo" in block:
                out.append("# [reichos] local live repository is not available after installation")
                continue
            out.append(block)
        conf.write_text("\n\n".join(s.strip("\n") for s in out) + "\n", encoding="utf-8")

    def _finalize(self) -> None:
        assert self.root is not None
        cfg = self.cfg
        self.log(":: Finalizing installed system")
        # Machine identity.
        machine_id = uuid.uuid4().hex
        self._write("etc/machine-id", machine_id + "\n", mode=0o444)
        self._write("var/lib/dbus/machine-id", machine_id + "\n", mode=0o444)
        # Preserve the pre-seeded pacman sync databases (needed by the Reich
        # Theme Manager to list/install other Athena designs without an
        # immediate `pacman -Sy`), then drop the live-only repository tree.
        live_sync = self.root / "opt" / "reichos" / "pacman-sync"
        if live_sync.is_dir():
            target_sync = self.root / "var" / "lib" / "pacman" / "sync"
            target_sync.mkdir(parents=True, exist_ok=True)
            for db in live_sync.glob("*.db"):
                shutil.copy2(db, target_sync / db.name)
        live_opt = self.root / "opt" / "reichos"
        if live_opt.exists():
            shutil.rmtree(live_opt, ignore_errors=True)
        for rel in ("var/lib/rpkg/local/db.json", "var/log/reichos/agent.log",
                    "var/lib/pacman/db.lck", "var/lib/rpkg/rpkg.lock"):
            try:
                (self.root / rel).unlink()
            except FileNotFoundError:
                pass
        for rel in ("var/lib/rpkg/sync", "var/lib/reichos/backups", "var/cache/rpkg/pkg"):
            d = self.root / rel
            if d.is_dir():
                for child in d.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
        self._rewrite_rpkg_conf()
        # Remove live-only autologin and any remaining live config.
        for rel in LIVE_ARTIFACTS:
            (self.root / rel).unlink(missing_ok=True)
        # Record install metadata for users and diagnostics.
        self._write(
            "etc/reichos/installed.json",
            json.dumps({
                "distro": "ReichOS",
                "version": __version__,
                "desktop": cfg.desktop,
                "display_manager": cfg.display_manager,
                "session": self.session_file,
                "efi": self.efi,
                "installed_at": int(time.time()),
            }, indent=2) + "\n",
        )
        for rel in ("var/log/reichos/agent.log",):
            (self.root / rel).unlink(missing_ok=True)
        # Directories that packages own should exist even on minimal trees.
        for rel in ("etc/reichos", "var/lib/reichos/backups"):
            (self.root / rel).mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------- main
    def install(self) -> dict:
        cfg = self.cfg
        errors = cfg.validate()
        if errors:
            raise InstallError("invalid configuration: " + "; ".join(errors))
        if not self.dry_chroot and os.geteuid() != 0:
            raise InstallError("reichos-installer must be run as root (use sudo)")
        started = time.time()
        self.log(f":: ReichOS installer {__version__}: desktop={cfg.desktop}, dm={cfg.display_manager}, "
                 f"boot={'UEFI' if self.efi else 'BIOS'}, mode={self.mode}")
        try:
            if self.mode == "disk":
                if self.dry_chroot:
                    raise InstallError("disk mode requires root; dry_chroot only works with target_dir")
                self._temp_root = Path(tempfile.mkdtemp(prefix="reichos-target-", dir="/tmp"))
                self.root = self._temp_root
                self._prepare_disk()
                self._mount_root()
            else:
                assert cfg.target_dir is not None
                self.root = Path(cfg.target_dir)
                self.root.mkdir(parents=True, exist_ok=True)

            self._unpack()
            if self.efi_part is not None:
                self._mount_efi()
            self._prepare_resolv()
            with Chroot(self.root, log=self.log, enabled=not self.dry_chroot) as ch:
                self._remove_live_artifacts()
                self._configure_system(ch)
                self._install_desktop(ch)
                self._create_user(ch)
                self._enable_services(ch)
                self._install_bootloader(ch)
            self._write_fstab()
            self._finalize()
            self.log(f":: Installation finished in {time.time() - started:.1f}s")
            return {
                "ok": True,
                "root": str(self.root) if self.mode == "dir" else "unmounted",
                "disk": cfg.disk or None,
                "efi": self.efi,
                "desktop": cfg.desktop,
                "display_manager": cfg.display_manager,
                "session": self.session_file,
                "username": cfg.username,
            }
        except Exception as exc:
            if isinstance(exc, InstallError):
                raise
            raise InstallError(f"installation failed: {exc}") from exc
        finally:
            if self.mode == "disk":
                self._cleanup_mounts()
