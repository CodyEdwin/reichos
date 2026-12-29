"""Tests for the Rust/C Reich Theme Manager (no Python runtime)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
THEME = ROOT / "bin" / "reich-theme"


class ThemeManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="reichos-theme-"))
        self.home = self.tmp / "home"
        self.config = self.home / ".config"
        self.fakebin = self.tmp / "bin"
        self.fakebin.mkdir(parents=True)
        xf = self.config / "xfce4/xfconf/xfce-perchannel-xml"
        xf.mkdir(parents=True)
        (xf / "xsettings.xml").write_text(
            '<?xml version="1.1" encoding="UTF-8"?>\n<channel name="xsettings" version="1.0">\n'
            '  <property name="Net" type="empty">\n'
            '    <property name="ThemeName" type="string" value="Sweet-Dark-v40"/>\n'
            '    <property name="IconThemeName" type="string" value="candy-icons"/>\n'
            '  </property>\n'
            '  <property name="Gtk" type="empty">\n'
            '    <property name="CursorThemeName" type="string" value="oreo_spark_purple_cursors"/>\n'
            '  </property>\n</channel>\n'
        )
        (xf / "xfwm4.xml").write_text(
            '<?xml version="1.1" encoding="UTF-8"?>\n<channel name="xfwm4" version="1.0">\n'
            '  <property name="general" type="empty">\n'
            '    <property name="theme" type="string" value="Everblush-xfwm"/>\n'
            '  </property>\n</channel>\n'
        )
        (xf / "xfce4-desktop.xml").write_text(
            '<?xml version="1.1" encoding="UTF-8"?>\n<channel name="xfce4-desktop" version="1.0">\n'
            '  <property name="backdrop" type="empty">\n'
            '    <property name="last-image" type="string" value="/usr/share/backgrounds/athena/neon-circle.png"/>\n'
            '  </property>\n</channel>\n'
        )
        # Fake xfconf-query: unavailable -> the manager falls back to XML files.
        self.write_exec(self.fakebin / "xfconf-query", "#!/bin/sh\nexit 1\n")
        # Fake pacman: only Sweet and Temple are "installed".
        self.write_exec(self.fakebin / "pacman", """#!/bin/sh
case "$1" in
  -Q)
    case "$2" in
      athena-sweetdark-design|athena-temple-design) echo "$2 1.0.0-1"; exit 0 ;;
      *) exit 1 ;;
    esac ;;
  -Si) echo "Version         : 1.2.3-1"; echo "Repository      : athena"; exit 0 ;;
  *) exit 1 ;;
esac
""")
        self.env = os.environ.copy()
        self.env.update({
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "PATH": f"{self.fakebin}:/usr/bin:/bin",
        })
        self.env.pop("DISPLAY", None)
        self.env.pop("WAYLAND_DISPLAY", None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def write_exec(path: Path, content: str):
        path.write_text(content)
        path.chmod(0o755)

    def run_theme(self, *args: str, expect: int | None = 0):
        proc = subprocess.run([str(THEME), *args], capture_output=True, text=True, env=self.env)
        if expect is not None:
            self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return proc

    def test_list_json_and_status(self):
        proc = self.run_theme("list", "--json")
        designs = json.loads(proc.stdout)
        self.assertEqual(len(designs), 8)
        by_id = {d["id"]: d for d in designs}
        self.assertTrue(by_id["sweet"]["active"])
        self.assertTrue(by_id["sweet"]["installed"])
        self.assertTrue(by_id["temple"]["installed"])
        self.assertFalse(by_id["temple"]["active"])
        self.assertEqual(by_id["sweet"]["summary"][:5], "Neon ")
        self.assertEqual(by_id["sweet"]["preview"], "sweet.jpg")

        proc = self.run_theme("status")
        self.assertIn("Active Athena design: Sweet", proc.stdout)
        self.assertIn("Sweet-Dark-v40", proc.stdout)
        self.assertIn("candy-icons", proc.stdout)
        self.assertIn("Everblush-xfwm", proc.stdout)
        self.assertIn("Backup available for restore: no", proc.stdout)

        proc = self.run_theme("list")
        self.assertIn("sweet", proc.stdout)
        self.assertIn("active", proc.stdout)
        self.assertIn("temple", proc.stdout)

    def test_apply_backup_and_restore(self):
        xf = self.config / "xfce4/xfconf/xfce-perchannel-xml"
        proc = self.run_theme("apply", "temple")
        self.assertIn("Applied Temple", proc.stdout)
        xs = (xf / "xsettings.xml").read_text()
        self.assertIn('value="Tokyonight-Dark"', xs)
        self.assertIn('value="FairyWren_Dark"', xs)
        self.assertIn('value="oreo_blue_cursors"', xs)
        self.assertIn('value="Everblush-xfwm"', (xf / "xfwm4.xml").read_text())
        gtk = (self.config / "gtk-3.0/settings.ini").read_text()
        self.assertIn("gtk-theme-name = Tokyonight-Dark", gtk)
        self.assertIn("gtk-icon-theme-name = FairyWren_Dark", gtk)
        # Backup was created from the original Sweet configuration.
        backup = self.config / "reich-theme/backup"
        self.assertTrue((backup / "state.json").is_file())
        self.assertIn("Sweet-Dark-v40", (backup / "xfce4/xfconf/xfce-perchannel-xml/xsettings.xml").read_text())
        self.assertIn("Backup available for restore: yes", self.run_theme("status").stdout)
        # Applying another design keeps the original first backup.
        self.run_theme("apply", "sweet")
        self.assertIn("Sweet-Dark-v40", (backup / "xfce4/xfconf/xfce-perchannel-xml/xsettings.xml").read_text())
        # Restore returns to the original configuration and removes the backup.
        proc = self.run_theme("restore")
        self.assertIn("Restored previous XFCE settings", proc.stdout)
        self.assertIn('value="Sweet-Dark-v40"', (xf / "xsettings.xml").read_text())
        self.assertFalse(backup.exists())
        self.assertIn("Backup available for restore: no", self.run_theme("status").stdout)
        proc = self.run_theme("restore", expect=1)
        self.assertIn("No Reich theme backup", proc.stderr)

    def test_apply_uninstalled_and_unknown_designs(self):
        proc = self.run_theme("apply", "cyborg", expect=1)
        self.assertIn("not installed", proc.stderr)
        proc = self.run_theme("apply", "not-a-design", expect=1)
        self.assertIn("unknown design", proc.stderr)
        proc = self.run_theme("frobnicate", expect=1)
        self.assertIn("unknown design", proc.stderr)
        self.assertIn("reich-theme 0.1.1", self.run_theme("--version").stdout)
        self.assertIn("usage: reich-theme", self.run_theme("--help").stdout)

    def test_resolve_aliases_and_switcher(self):
        # "htb" resolves to hackthebox (uninstalled -> apply fails with package name).
        proc = self.run_theme("apply", "htb", expect=1)
        self.assertIn("athena-htb-design", proc.stderr)
        switcher = ROOT / "bin" / "reich-theme-switcher"
        proc = subprocess.run([str(switcher), "--auto"], capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Applied Sweet", proc.stdout)


if __name__ == "__main__":
    unittest.main()
