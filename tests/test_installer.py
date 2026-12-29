"""Tests for reichos-installer (catalog, config, backend, CLI, GUI import)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reichos_installer.backend import Installer  # noqa: E402
from reichos_installer.catalog import (  # noqa: E402
    DESKTOPS,
    DISPLAY_MANAGERS,
    find_session_file,
    plan_desktop_packages,
    render_lightdm_session,
)
from reichos_installer.config import InstallConfig  # noqa: E402
from reichos_installer.system import InstallError, partition_path  # noqa: E402


def build_fake_source(base: Path) -> Path:
    """A miniature live-root filesystem for backend/CLI tests."""
    src = base / "source"
    files = {
        "etc/os-release": 'NAME="ReichOS"\nID=reichos\n',
        "etc/locale.gen": "#en_US.UTF-8 UTF-8\n#de_DE.UTF-8 UTF-8\n",
        "etc/passwd": (
            "root:x:0:0::/root:/bin/bash\n"
            "reich:x:1000:1000:ReichOS Live:/home/reich:/bin/bash\n"
        ),
        "etc/group": (
            "root:x:0:\nwheel:x:10:\nreich:x:1000:\naudio:x:999:\nvideo:x:998:\n"
            "storage:x:997:\noptical:x:996:\nnetwork:x:995:\nrfkill:x:994:\n"
        ),
        "etc/shadow": "root:!::0:99999:7:::\nreich:!::0:99999:7:::\n",
        "etc/gshadow": "root:!::\nreich:!::\n",
        "etc/subuid": "reich:100000:65536\n",
        "etc/subgid": "reich:100000:65536\n",
        "home/reich/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml": "<x/>\n",
        "home/reich/Desktop/opencode.desktop": "[Desktop Entry]\nName=OpenCode\n",
        "etc/systemd/system/getty@tty1.service.d/autologin.conf": "[Service]\nExecStart=x\n",
        "etc/lightdm/lightdm.conf.d/50-reichos-live.conf": "[Seat:*]\nautologin-user=reich\n",
        "etc/sudoers.d/10-reichos-live": "%wheel ALL=(ALL) NOPASSWD: ALL\n",
        "usr/lib/sysusers.d/reichos-live.conf": "u reich 1000\n",
        "etc/reichos/live": "1\n",
        "etc/reichos/agent.json": '{"mode":"full"}\n',
        "usr/share/zoneinfo/UTC": "TZif fake\n",
        "usr/share/xsessions/xfce.desktop": "[Desktop Entry]\nName=XFCE\n",
        "usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1": "#!/bin/sh\n",
        "etc/rpkg/rpkg.conf": (
            "[options]\nDBPath = /var/lib/rpkg\nPacmanDB = /var/lib/pacman/local\n"
            "\n[reichos]\nServer = file:///opt/reichos/repo/$arch\n"
            "\n[athena]\nServer = https://hub.athenaos.org/$repo/os/$arch\n"
            "\n[core]\nInclude = /etc/pacman.d/mirrorlist\n"
        ),
        "opt/reichos/repo/x86_64/reichos.db": "fake\n",
        "var/lib/pacman/sync/athena.db": "fake\n",
        "var/log/reichos/agent.log": "{}\n",
        "etc/machine-id": "old\n",
        "etc/fstab": "# old fstab\n",
        "etc/default/grub": 'GRUB_DEFAULT=0\nGRUB_DISTRIBUTOR="Arch"\n',
    }
    for rel, content in files.items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (src / "usr/share/zoneinfo/Europe").mkdir(parents=True, exist_ok=True)
    (src / "usr/share/zoneinfo/Europe/Berlin").write_text("TZif\n", encoding="utf-8")
    (src / "usr/share/polkit-gnome").mkdir(parents=True, exist_ok=True)
    return src


class CatalogTests(unittest.TestCase):
    def test_options_are_consistent(self):
        self.assertGreaterEqual(len(DESKTOPS), 7)
        self.assertGreaterEqual(len(DISPLAY_MANAGERS), 5)
        for desktop in DESKTOPS.values():
            self.assertIn(desktop.default_dm, DISPLAY_MANAGERS)
            self.assertTrue(desktop.session_candidates)
        self.assertTrue(DESKTOPS["xfce"].included)
        self.assertTrue(DISPLAY_MANAGERS["lightdm"].included)
        self.assertEqual(plan_desktop_packages("xfce", "lightdm"), [])
        plasma = plan_desktop_packages("plasma", "sddm", ["git", "sddm"])
        self.assertIn("plasma-meta", plasma)
        self.assertIn("sddm", plasma)
        self.assertEqual(plasma.count("sddm"), 1)
        self.assertEqual(plasma[-1], "git")
        with self.assertRaises(ValueError):
            plan_desktop_packages("nope", "lightdm")
        with self.assertRaises(ValueError):
            plan_desktop_packages("xfce", "nope")

    def test_session_helpers(self):
        tmp = Path(tempfile.mkdtemp(prefix="reichos-cat-"))
        try:
            xs = tmp / "usr/share/xsessions"
            xs.mkdir(parents=True)
            (xs / "xfce.desktop").write_text("[Desktop Entry]\n")
            (xs / "cinnamon.desktop").write_text("[Desktop Entry]\n")
            self.assertEqual(find_session_file(tmp, "xfce"), "xfce")
            self.assertEqual(find_session_file(tmp, "cinnamon"), "cinnamon")
            # Falls back to candidate when the file isn't present yet.
            self.assertEqual(render_lightdm_session(tmp, "plasma"),
                             "[Seat:*]\nuser-session=plasma\n")
            self.assertIn("user-session=xfce", render_lightdm_session(tmp, "xfce"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_partition_paths(self):
        self.assertEqual(partition_path("/dev/sda", 2), "/dev/sda2")
        self.assertEqual(partition_path("/dev/vda", 2), "/dev/vda2")
        self.assertEqual(partition_path("/dev/nvme0n1", 2), "/dev/nvme0n1p2")
        self.assertEqual(partition_path("/dev/loop5", 2), "/dev/loop5p2")
        self.assertEqual(partition_path("/dev/mmcblk0", 1), "/dev/mmcblk0p1")


class ConfigTests(unittest.TestCase):
    def test_validation(self):
        good = InstallConfig(disk="/dev/vda", username="alice", password="pw")
        self.assertEqual(good.validate(), [])
        self.assertTrue(InstallConfig(disk="/dev/vda", username="root", password="x").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="reich", password="x").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="Alice", password="x").validate())
        self.assertTrue(InstallConfig(disk="", username="alice", password="x").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", desktop="kde").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", display_manager="xdm").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", hostname="-bad-").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", timezone="../etc").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", filesystem="btrfs").validate())
        self.assertTrue(InstallConfig(disk="/dev/vda", username="alice", password="x", extra_packages=["--evil"]).validate())
        # target_dir removes the disk requirement
        self.assertEqual(InstallConfig(target_dir="/tmp/x", username="alice", password="x").validate(), [])

    def test_roundtrip_and_public_dict(self):
        tmp = Path(tempfile.mkdtemp(prefix="reichos-cfg-"))
        try:
            path = tmp / "install.json"
            path.write_text(json.dumps({
                "disk": "/dev/vdb", "username": "alice", "password": "secret",
                "desktop": "cinnamon", "display_manager": "sddm",
            }))
            cfg = InstallConfig.from_json_file(path)
            self.assertEqual(cfg.desktop, "cinnamon")
            self.assertEqual(cfg.display_manager, "sddm")
            public = cfg.to_public_dict()
            self.assertEqual(public["password"], "***")
            with self.assertRaises(ValueError):
                InstallConfig.from_dict({"bogus": 1})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class InstallerBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="reichos-inst-"))
        self.source = build_fake_source(self.tmp)
        self.target = self.tmp / "target"
        self.target.mkdir()
        self.logs: list[str] = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def log(self, line: str) -> None:
        self.logs.append(line)

    def make_cfg(self, **overrides) -> InstallConfig:
        data = dict(
            target_dir=str(self.target),
            source_dir=str(self.source),
            username="alice",
            password="secret",
            fullname="Alice Example",
            hostname="reichbox",
            timezone="UTC",
            locale="en_US.UTF-8",
            keymap="de",
            desktop="xfce",
            display_manager="lightdm",
            offline=True,
            skip_bootloader=True,
        )
        data.update(overrides)
        return InstallConfig(**data)

    def test_offline_xfce_lightdm_install(self):
        result = Installer(self.make_cfg(), log=self.log, dry_chroot=True).install()
        self.assertTrue(result["ok"])
        self.assertEqual(result["desktop"], "xfce")
        self.assertEqual(result["display_manager"], "lightdm")
        self.assertEqual(result["session"], "xfce")
        root = self.target

        # System identity and configuration.
        self.assertEqual((root / "etc/hostname").read_text(), "reichbox\n")
        self.assertIn("127.0.1.1", (root / "etc/hosts").read_text())
        self.assertEqual(os.readlink(root / "etc/localtime"), "/usr/share/zoneinfo/UTC")
        self.assertEqual((root / "etc/timezone").read_text().strip(), "UTC")
        locale_gen = (root / "etc/locale.gen").read_text()
        self.assertIn("en_US.UTF-8 UTF-8", locale_gen.splitlines())
        self.assertNotIn("#en_US.UTF-8 UTF-8", locale_gen)
        self.assertIn("#de_DE.UTF-8 UTF-8", locale_gen)
        self.assertIn("LANG=en_US.UTF-8", (root / "etc/locale.conf").read_text())
        self.assertIn("KEYMAP=de", (root / "etc/vconsole.conf").read_text())
        self.assertIn("user-session=xfce", (root / "etc/lightdm/lightdm.conf.d/60-reichos.conf").read_text())
        self.assertTrue((root / "etc/xdg/autostart/polkit-gnome-authentication-agent-1.desktop").is_file())

        # Live artifacts removed / account sanitized.
        self.assertFalse((root / "home/reich").exists())
        self.assertFalse((root / "etc/systemd/system/getty@tty1.service.d/autologin.conf").exists())
        self.assertFalse((root / "etc/lightdm/lightdm.conf.d/50-reichos-live.conf").exists())
        self.assertFalse((root / "etc/sudoers.d/10-reichos-live").exists())
        self.assertFalse((root / "etc/reichos/live").exists())
        self.assertFalse((root / "usr/lib/sysusers.d/reichos-live.conf").exists())
        passwd = (root / "etc/passwd").read_text()
        self.assertNotIn("reich:", passwd)
        self.assertNotIn("alice:", passwd)  # created via useradd in chroot (dry here)
        self.assertFalse(any(line.startswith("reich:") for line in (root / "etc/group").read_text().splitlines()))
        self.assertNotIn("reich:", (root / "etc/subuid").read_text())

        # User/account commands issued through chroot.
        joined = "\n".join(self.logs)
        self.assertIn("[dry-chroot] locale-gen", joined)
        self.assertIn("useradd -m -G", joined)
        self.assertIn("alice", joined)
        self.assertIn("chpasswd", joined)
        sudoers = root / "etc/sudoers.d/10-reichos"
        self.assertTrue(sudoers.is_file())
        self.assertEqual(stat.S_IMODE(sudoers.stat().st_mode), 0o440)
        self.assertIn("%wheel ALL=(ALL:ALL) ALL", sudoers.read_text())
        self.assertIn("systemctl enable lightdm.service", joined)
        self.assertIn("systemctl enable NetworkManager.service", joined)
        self.assertIn("systemctl enable reichos-agentd.service", joined)

        # Finalization.
        rpkg_conf = (root / "etc/rpkg/rpkg.conf").read_text()
        self.assertNotIn("file:///opt/reichos/repo", rpkg_conf)
        self.assertIn("[athena]", rpkg_conf)
        self.assertFalse((root / "opt/reichos/repo").exists())
        self.assertFalse((root / "var/log/reichos/agent.log").exists())
        self.assertTrue((root / "var/lib/pacman/sync/athena.db").is_file())
        machine_id = (root / "etc/machine-id").read_text().strip()
        self.assertEqual(len(machine_id), 32)
        self.assertNotEqual(machine_id, "old")
        info = json.loads((root / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["desktop"], "xfce")
        self.assertEqual(info["display_manager"], "lightdm")
        self.assertEqual(info["session"], "xfce")

    def test_other_desktop_requires_network(self):
        cfg = self.make_cfg(desktop="plasma", display_manager="sddm", offline=True)
        with self.assertRaises(InstallError) as ctx:
            Installer(cfg, log=self.log, dry_chroot=True).install()
        self.assertIn("offline", str(ctx.exception))
        self.assertIn("plasma-meta", str(ctx.exception))

    def test_cinnamon_with_sddm_online_dry_chroot(self):
        cfg = self.make_cfg(desktop="cinnamon", display_manager="sddm", offline=False)
        result = Installer(cfg, log=self.log, dry_chroot=True).install()
        self.assertEqual(result["desktop"], "cinnamon")
        self.assertEqual(result["display_manager"], "sddm")
        joined = "\n".join(self.logs)
        self.assertIn("pacman -S --needed --noconfirm cinnamon gnome-terminal nemo-fileroller gnome-system-monitor sddm", joined)
        self.assertIn("systemctl disable lightdm.service", joined)
        self.assertIn("systemctl enable sddm.service", joined)
        self.assertFalse((self.target / "etc/lightdm/lightdm.conf.d/60-reichos.conf").exists())
        self.assertTrue((self.target / "etc/sddm.conf.d/10-reichos.conf").is_file())
        info = json.loads((self.target / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["desktop"], "cinnamon")
        self.assertEqual(info["display_manager"], "sddm")

    def test_i3_with_greetd_writes_greetd_config(self):
        cfg = self.make_cfg(desktop="i3", display_manager="greetd", offline=False)
        Installer(cfg, log=self.log, dry_chroot=True).install()
        greetd = (self.target / "etc/greetd/config.toml").read_text()
        self.assertIn("tuigreet --time --remember", greetd)
        self.assertIn("greetd-tuigreet", "\n".join(self.logs))
        self.assertIn("systemctl enable greetd.service", "\n".join(self.logs))

    def test_desktop_session_preferred_when_installed(self):
        # If the target already has a GNOME session file, LightDM points at it.
        cfg = self.make_cfg(desktop="gnome", display_manager="lightdm", offline=False)
        (self.source / "usr/share/xsessions/gnome-xorg.desktop").write_text("[Desktop Entry]\n")
        result = Installer(cfg, log=self.log, dry_chroot=True).install()
        self.assertEqual(result["session"], "gnome-xorg")
        conf = (self.target / "etc/lightdm/lightdm.conf.d/60-reichos.conf").read_text()
        self.assertIn("user-session=gnome-xorg", conf)

    def test_invalid_configuration_rejected(self):
        cfg = self.make_cfg(username="bad user")
        with self.assertRaises(InstallError) as ctx:
            Installer(cfg, log=self.log, dry_chroot=True).install()
        self.assertIn("username", str(ctx.exception))


class InstallerCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="reichos-instcli-"))
        self.source = build_fake_source(self.tmp)
        self.target = self.tmp / "target"
        self.target.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args: str):
        return subprocess.run(
            [sys.executable, str(ROOT / "bin" / "reichos-installer"), *args],
            capture_output=True, text=True,
        )

    def base_args(self):
        return [
            "--target-dir", str(self.target), "--source-dir", str(self.source),
            "--username", "bob", "--password", "hunter2", "--hostname", "bobbox",
            "--desktop", "xfce", "--display-manager", "lightdm", "--offline",
            "--skip-bootloader", "--dry-chroot",
        ]

    def test_listing_commands(self):
        proc = self.run_cli("--list-desktops")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("KDE Plasma", proc.stdout)
        self.assertIn("LightDM", proc.stdout)

    def test_cli_requires_yes(self):
        proc = self.run_cli(*self.base_args())
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Refusing to modify disks without --yes", proc.stdout)
        self.assertFalse((self.target / "etc/hostname").exists())

    def test_cli_install_json(self):
        proc = self.run_cli(*self.base_args(), "--yes", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        json_start = proc.stdout.rfind("\n{")
        payload = json.loads(proc.stdout[json_start + 1:] if json_start != -1 else proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["desktop"], "xfce")
        self.assertEqual((self.target / "etc/hostname").read_text(), "bobbox\n")
        self.assertTrue((self.target / "etc/sudoers.d/10-reichos").is_file())

    def test_cli_config_file_and_errors(self):
        conf = self.tmp / "cfg.json"
        conf.write_text(json.dumps({
            "target_dir": str(self.target), "source_dir": str(self.source),
            "username": "carol", "password": "pw", "desktop": "xfce",
            "display_manager": "lightdm", "offline": True, "skip_bootloader": True,
        }))
        proc = self.run_cli("--config", str(conf), "--yes", "--dry-chroot", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.target / "etc/reichos/installed.json").is_file())

        bad = self.tmp / "bad.json"
        bad.write_text(json.dumps({"username": "x", "password": "y"}))
        proc = self.run_cli("--config", str(bad), "--yes")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("target disk", proc.stderr)

    def test_cli_offline_non_xfce_fails_cleanly(self):
        args = [
            "--target-dir", str(self.target), "--source-dir", str(self.source),
            "--username", "bob", "--password", "hunter2", "--hostname", "bobbox",
            "--desktop", "plasma", "--display-manager", "sddm", "--offline",
            "--skip-bootloader", "--dry-chroot", "--yes",
        ]
        proc = self.run_cli(*args)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("offline", proc.stderr)


class GuiImportTests(unittest.TestCase):
    def test_gui_module_imports(self):
        try:
            from reichos_installer import gui
        except ImportError as exc:
            self.skipTest(f"GTK 3 / PyGObject unavailable: {exc}")
        self.assertTrue(hasattr(gui, "InstallerWindow"))
        self.assertTrue(hasattr(gui, "run"))


if __name__ == "__main__":
    unittest.main()
