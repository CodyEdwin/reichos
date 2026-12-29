"""Black-box tests for the Rust/C reichos-installer (no Python in the product)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "bin" / "reichos-installer"


def build_fake_source(base: Path) -> Path:
    src = base / "source"
    files = {
        "etc/os-release": 'NAME="ReichOS"\nID=reichos\n',
        "etc/locale.gen": "#en_US.UTF-8 UTF-8\n#de_DE.UTF-8 UTF-8\n",
        "etc/passwd": (
            "root:x:0:0::/root:/bin/bash\n"
            "reich:x:1000:1000:ReichOS Live:/home/reich:/bin/bash\n"
        ),
        "etc/group": (
            "root:x:0:\nwheel:x:10:reich\naudio:x:999:reich\nreich:x:1000:\nvideo:x:998:\n"
            "storage:x:997:\noptical:x:996:\nnetwork:x:995:\nrfkill:x:994:\n"
        ),
        "etc/shadow": "root:!::0:99999:7:::\nreich:!::0:99999:7:::\n",
        "etc/gshadow": "root:!::\nreich:!::\nwheel:!::reich\naudio:!::reich\n",
        "etc/subuid": "reich:100000:65536\n",
        "etc/subgid": "reich:100000:65536\n",
        "home/reich/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml": "<x/>\n",
        "home/reich/Desktop/opencode.desktop": "[Desktop Entry]\nName=OpenCode\n",
        "etc/systemd/system/getty@tty1.service.d/autologin.conf": "[Service]\nExecStart=x\n",
        "etc/lightdm/lightdm.conf.d/50-reichos-live.conf": "[Seat:*]\nautologin-user=reich\n",
        "etc/sudoers.d/10-reichos-live": "%wheel ALL=(ALL) NOPASSWD: ALL\n",
        "usr/lib/sysusers.d/reichos-live.conf": "u reich 1000\n",
        "usr/lib/systemd/system/reichos-live-setup.service": "[Unit]\nDescription=x\n",
        "etc/systemd/system/multi-user.target.wants/reichos-live-setup.service": "[Unit]\n",
        "usr/bin/reichos-live-setup": "#!/bin/sh\n",
        "etc/mkinitcpio.conf.d/archiso.conf": "HOOKS=(archiso)\n",
        "etc/reichos/live": "1\n",
        "etc/reichos/agent.json": '{"mode":"full"}\n',
        "usr/share/zoneinfo/UTC": "TZif fake\n",
        "usr/share/xsessions/xfce.desktop": "[Desktop Entry]\nName=XFCE\n",
        "usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1": "#!/bin/sh\n",
        "usr/lib/modules/7.3.11-arch1-2/vmlinuz": "fake kernel\n",
        "etc/rpkg/rpkg.conf": (
            "[options]\nDBPath = /var/lib/rpkg\nPacmanDB = /var/lib/pacman/local\n"
            "\n[reichos]\nServer = file:///opt/reichos/repo/$arch\n"
            "\n[athena]\nServer = https://hub.athenaos.org/$repo/os/$arch\n"
            "\n[core]\nInclude = /etc/pacman.d/mirrorlist\n"
        ),
        "opt/reichos/repo/x86_64/reichos.db": "fake\n",
        "opt/reichos/pacman-sync/athena.db": "fake-athena\n",
        "var/lib/pacman/sync/athena.db": "live-athena\n",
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
    return src


class InstallerCliBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="reichos-instcli-"))
        self.source = build_fake_source(self.tmp)
        self.target = self.tmp / "target"
        self.target.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args: str):
        return subprocess.run([str(INSTALLER), *args], capture_output=True, text=True)

    def base_cfg(self, **overrides):
        data = {
            "target_dir": str(self.target), "source_dir": str(self.source),
            "username": "alice", "password": "secret", "fullname": "Alice Example",
            "hostname": "reichbox", "timezone": "UTC", "locale": "en_US.UTF-8",
            "keymap": "de", "desktop": "xfce", "display_manager": "lightdm",
            "offline": True, "skip_bootloader": True,
        }
        data.update(overrides)
        return data

    def install(self, expect=0, **overrides):
        conf = self.tmp / f"cfg-{self._testMethodName}.json"
        conf.write_text(json.dumps(self.base_cfg(**overrides)))
        proc = self.run_cli("--config", str(conf), "--yes", "--dry-chroot", "--json")
        if expect is not None:
            self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def base_args(self):
        return [
            "--target-dir", str(self.target), "--source-dir", str(self.source),
            "--username", "bob", "--password", "hunter2", "--hostname", "bobbox",
            "--desktop", "xfce", "--display-manager", "lightdm", "--offline",
            "--skip-bootloader", "--dry-chroot",
        ]


class CatalogAndListingTests(InstallerCliBase):
    def test_listing_commands(self):
        proc = self.run_cli("--list-desktops")
        self.assertEqual(proc.returncode, 0)
        out = proc.stdout
        for expected in ("KDE Plasma", "GNOME", "Cinnamon", "MATE", "LXQt", "Budgie", "i3", "LightDM", "SDDM", "GDM", "greetd", "GRUB", "rEFInd"):
            self.assertIn(expected, out)
        proc = self.run_cli("--list-dms")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("LightDM", proc.stdout)
        proc = self.run_cli("--list-disks-json")
        self.assertEqual(proc.returncode, 0)
        self.assertIsInstance(json.loads(proc.stdout), list)
        proc = self.run_cli("--version")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("0.1.1", proc.stdout)

    def test_partition_helper_errors(self):
        proc = self.run_cli("--part-wipe", "/dev/definitely-not-a-device")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("does not exist", proc.stderr)
        proc = self.run_cli("--list-partitions-json", "/dev/definitely-not-a-device")
        self.assertEqual(proc.returncode, 1)
        proc = self.run_cli("--part-add", "/dev/definitely-not-a-device", "0", "root")
        self.assertEqual(proc.returncode, 1)
        proc = self.run_cli("--part-add", "/dev/definitely-not-a-device", "x", "root")
        self.assertEqual(proc.returncode, 1)


class BackendViaCliTests(InstallerCliBase):
    def test_offline_xfce_lightdm_install(self):
        proc = self.install(expect=0)
        result = json.loads(proc.stdout[proc.stdout.rfind("\n{") + 1 if "\n{" in proc.stdout else 0:])
        self.assertTrue(result["ok"])
        self.assertEqual(result["desktop"], "xfce")
        self.assertEqual(result["display_manager"], "lightdm")
        self.assertEqual(result["bootloader"], "grub")
        self.assertEqual(result["session"], "xfce")
        root = self.target
        out = proc.stdout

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

        # Live artifacts removed and live account sanitized (including group membership).
        self.assertFalse((root / "home/reich").exists())
        for rel in ("etc/systemd/system/getty@tty1.service.d/autologin.conf",
                    "etc/lightdm/lightdm.conf.d/50-reichos-live.conf",
                    "etc/sudoers.d/10-reichos-live", "etc/reichos/live",
                    "usr/lib/sysusers.d/reichos-live.conf",
                    "etc/mkinitcpio.conf.d/archiso.conf",
                    "usr/lib/systemd/system/reichos-live-setup.service",
                    "usr/bin/reichos-live-setup",
                    "etc/systemd/system/multi-user.target.wants/reichos-live-setup.service"):
            self.assertFalse((root / rel).exists(), rel)
        passwd = (root / "etc/passwd").read_text()
        self.assertNotIn("reich:", passwd)
        self.assertNotIn("alice:", passwd)  # created via chroot in a real install
        group = (root / "etc/group").read_text()
        self.assertNotIn("reich:", group)
        self.assertIn("wheel:x:10:\n", group)
        self.assertIn("audio:x:999:\n", group)
        self.assertNotIn("reich:", (root / "etc/gshadow").read_text())
        self.assertEqual((root / "etc/subuid").read_text().strip(), "")

        self.assertIn("[dry-chroot] locale-gen", out)
        self.assertIn("useradd -m -G", out)
        self.assertIn("alice", out)
        self.assertIn("chpasswd", out)
        sudoers = root / "etc/sudoers.d/10-reichos"
        self.assertTrue(sudoers.is_file())
        self.assertEqual(stat.S_IMODE(sudoers.stat().st_mode), 0o440)
        self.assertIn("%wheel ALL=(ALL:ALL) ALL", sudoers.read_text())
        self.assertIn("systemctl enable lightdm.service", out)
        self.assertIn("systemctl enable NetworkManager.service", out)
        self.assertIn("systemctl enable reichos-agentd.service", out)
        self.assertIn("systemctl enable serial-getty@ttyS0.service", out)

        rpkg_conf = (root / "etc/rpkg/rpkg.conf").read_text()
        self.assertNotIn("file:///opt/reichos/repo", rpkg_conf)
        self.assertIn("[athena]", rpkg_conf)
        self.assertFalse((root / "opt/reichos").exists())
        self.assertFalse((root / "var/log/reichos/agent.log").exists())
        self.assertEqual((root / "var/lib/pacman/sync/athena.db").read_text(), "fake-athena\n")
        machine_id = (root / "etc/machine-id").read_text().strip()
        self.assertEqual(len(machine_id), 32)
        self.assertNotEqual(machine_id, "old")
        info = json.loads((root / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["desktop"], "xfce")
        self.assertEqual(info["display_manager"], "lightdm")
        self.assertEqual(info["session"], "xfce")
        self.assertEqual(info["bootloader"], "grub")

    def test_other_desktop_requires_network(self):
        proc = self.install(expect=1, desktop="plasma", display_manager="sddm", offline=True)
        self.assertIn("offline", proc.stderr)
        self.assertIn("plasma-meta", proc.stderr)

    def test_cinnamon_with_sddm_online_dry_chroot(self):
        conf = self.tmp / "cinnamon.json"
        conf.write_text(json.dumps(self.base_cfg(desktop="cinnamon", display_manager="sddm", offline=False)))
        proc = self.run_cli("--config", str(conf), "--yes", "--dry-chroot", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout
        self.assertIn("pacman -S --needed --noconfirm cinnamon gnome-terminal nemo-fileroller gnome-system-monitor sddm", out)
        self.assertIn("systemctl disable lightdm.service", out)
        self.assertIn("systemctl enable sddm.service", out)
        self.assertFalse((self.target / "etc/lightdm/lightdm.conf.d/60-reichos.conf").exists())
        self.assertTrue((self.target / "etc/sddm.conf.d/10-reichos.conf").is_file())
        info = json.loads((self.target / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["desktop"], "cinnamon")
        self.assertEqual(info["display_manager"], "sddm")

    def test_i3_with_greetd_writes_greetd_config(self):
        conf = self.tmp / "i3.json"
        conf.write_text(json.dumps(self.base_cfg(desktop="i3", display_manager="greetd", offline=False)))
        proc = self.run_cli("--config", str(conf), "--yes", "--dry-chroot", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        greetd = (self.target / "etc/greetd/config.toml").read_text()
        self.assertIn("tuigreet --time --remember", greetd)
        self.assertIn("greetd-tuigreet", proc.stdout)
        self.assertIn("systemctl enable greetd.service", proc.stdout)

    def test_desktop_session_preferred_when_installed(self):
        (self.source / "usr/share/xsessions/gnome-xorg.desktop").write_text("[Desktop Entry]\n")
        proc = self.install(expect=0, desktop="gnome", display_manager="lightdm", offline=False)
        self.assertIn("user-session=gnome-xorg", (self.target / "etc/lightdm/lightdm.conf.d/60-reichos.conf").read_text())
        info = json.loads((self.target / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["session"], "gnome-xorg")

    def test_bootloader_refind_config_and_validation(self):
        # With UEFI + refind + skip_bootloader the config/result records rEFInd.
        proc = self.install(expect=0, bootloader="refind", efi=True)
        info = json.loads((self.target / "etc/reichos/installed.json").read_text())
        self.assertEqual(info["bootloader"], "refind")
        self.assertTrue(info["efi"])
        # rEFInd on BIOS is rejected.
        proc = self.install(expect=1, bootloader="refind", efi=False)
        self.assertIn("rEFInd requires UEFI", proc.stderr)

    def test_invalid_configuration_messages(self):
        cases = [
            ({"username": "root"}, "reserved"),
            ({"username": "Alice"}, "username must match"),
            ({"hostname": "-bad-"}, "invalid hostname"),
            ({"timezone": "../etc"}, "invalid timezone"),
            ({"locale": "bad locale"}, "invalid locale"),
            ({"desktop": "kde"}, "unknown desktop"),
            ({"display_manager": "xdm"}, "unknown display manager"),
            ({"bootloader": "lilo"}, "unknown bootloader"),
            ({"filesystem": "btrfs"}, "ext4"),
            ({"extra_packages": ["--evil"]}, "invalid extra package"),
        ]
        for overrides, needle in cases:
            proc = self.install(expect=1, **overrides)
            self.assertIn(needle, proc.stderr, f"{overrides}: {proc.stderr}")
        proc = self.install(expect=1, target_dir=None, disk="", manual_partitions=[], username="a", password="p")
        self.assertIn("target disk", proc.stderr)

    def test_manual_partition_validation(self):
        # Missing root role is rejected by validation.
        conf = self.tmp / "manual-bad.json"
        conf.write_text(json.dumps(self.base_cfg(manual_partitions=[{"device": "/dev/vda1", "role": "efi", "format": True}])))
        proc = self.run_cli("--config", str(conf), "--yes", "--dry-chroot")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("role 'root'", proc.stderr)
        # Plan mode parses --manual-partition specs into the config.
        cmd = ["--username", "u", "--password", "p", "--hostname", "h", "--desktop", "xfce",
               "--display-manager", "lightdm", "--offline", "--skip-bootloader",
               "--manual-partition", "/dev/vda1:efi:true", "--manual-partition", "/dev/vda2:root:true",
               "--manual-partition", "/dev/vda3:home:false"]
        proc = self.run_cli(*cmd)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("Refusing to modify disks without --yes", proc.stdout)
        plan = json.loads(proc.stdout.split("\n", 1)[1])
        self.assertEqual(len(plan["manual_partitions"]), 3)
        self.assertEqual(plan["manual_partitions"][1]["role"], "root")
        self.assertEqual(plan["manual_partitions"][0]["format"], True)
        self.assertEqual(plan["manual_partitions"][2]["format"], False)
        proc = self.run_cli("--manual-partition", "badspec")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("invalid manual partition spec", proc.stderr)


class InstallerCliTests(InstallerCliBase):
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

        unknown = self.tmp / "unknown.json"
        unknown.write_text(json.dumps({"bogus": 1}))
        proc = self.run_cli("--config", str(unknown), "--yes")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("unknown config fields", proc.stderr)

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


class GuiBinaryTests(unittest.TestCase):
    def test_gtk_binaries_built_without_python(self):
        for name in ("reichos-installer-gui", "reich-theme-manager"):
            path = ROOT / "build" / "bin" / name
            self.assertTrue(path.is_file(), f"missing built binary {name}; run scripts/build-system.sh")
            self.assertTrue(os.access(path, os.X_OK))
            # Native ELF executable (not a script).
            self.assertEqual(path.read_bytes()[:4], b"\x7fELF")


if __name__ == "__main__":
    unittest.main()
