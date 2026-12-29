import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reich_theme_manager import util, xfce


class FakeResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class SettingsIniTest(unittest.TestCase):
    def test_creates_section_when_missing(self):
        text = xfce.update_settings_ini(
            "",
            {
                "gtk-theme-name": "Tokyonight-Dark",
                "gtk-icon-theme-name": "FairyWren_Dark",
            },
        )
        self.assertEqual(
            text,
            "[Settings]\ngtk-theme-name=Tokyonight-Dark\n"
            "gtk-icon-theme-name=FairyWren_Dark\n",
        )

    def test_updates_existing_keys_and_preserves_others(self):
        existing = (
            "[Settings]\n"
            "# keep me\n"
            "gtk-font-name=JetBrainsMono Nerd Font 9\n"
            "gtk-theme-name=Adwaita\n"
            "gtk-icon-theme-name=ReichArch\n"
            "\n"
            "[Other]\n"
            "foo=bar\n"
        )
        updated = xfce.update_settings_ini(
            existing,
            {
                "gtk-theme-name": "Gruvbox-Dark",
                "gtk-icon-theme-name": "Material-Black-Mango-Suru",
                "gtk-cursor-theme-name": "Fuchsia-Pop",
            },
        )
        self.assertIn("# keep me", updated)
        self.assertIn("gtk-font-name=JetBrainsMono Nerd Font 9", updated)
        self.assertIn("gtk-theme-name=Gruvbox-Dark", updated)
        self.assertIn(
            "gtk-icon-theme-name=Material-Black-Mango-Suru", updated
        )
        self.assertIn("gtk-cursor-theme-name=Fuchsia-Pop", updated)
        self.assertIn("[Other]\nfoo=bar", updated)
        # New key is inserted inside [Settings], before [Other].
        self.assertLess(
            updated.index("gtk-cursor-theme-name"),
            updated.index("[Other]"),
        )


class BackdropTest(unittest.TestCase):
    def test_infer_prop_type(self):
        self.assertEqual(
            xfce.infer_prop_type("/backdrop/screen0/monitor0/workspace0/image-style", "5"),
            "int",
        )
        self.assertEqual(
            xfce.infer_prop_type("/some/bool", "true"), "bool"
        )
        self.assertEqual(
            xfce.infer_prop_type("/backdrop/screen0/monitor0/workspace0/last-image", "/x.png"),
            "string",
        )

    def test_monitor_connectors_parses_xrandr(self):
        output = (
            "Screen 0: minimum 320 x 200, current 1600 x 900\n"
            "DP-1 disconnected (normal)\n"
            "DVI-I-1 connected 1600x900+0+0 (normal)\n"
            "HDMI-1 connected 1920x1080+1600+0 (normal)\n"
        )
        with (
            mock.patch.object(xfce.shutil, "which", return_value="/usr/bin/xrandr"),
            mock.patch.object(
                xfce.subprocess, "run", return_value=FakeResult(stdout=output)
            ),
        ):
            self.assertEqual(
                xfce.monitor_connectors(), ["DVI-I-1", "HDMI-1"]
            )

    def test_backdrop_bases_updates_existing_paths(self):
        props = {
            "/backdrop/screen0/monitorHDMI-1/workspace0/last-image": "/a.png",
            "/last-settings-migration-version": "1",
        }
        with mock.patch.object(xfce, "list_props", return_value=props):
            self.assertEqual(
                xfce.backdrop_bases(),
                ["/backdrop/screen0/monitorHDMI-1/workspace0"],
            )

    def test_backdrop_bases_creates_paths_for_fresh_profile(self):
        with (
            mock.patch.object(
                xfce, "list_props", return_value={"/last-settings-migration-version": "1"}
            ),
            mock.patch.object(
                xfce, "get_prop", return_value="2"
            ),  # workspace_count
            mock.patch.object(xfce, "monitor_connectors", return_value=["DVI-I-1"]),
        ):
            bases = xfce.backdrop_bases()
        self.assertEqual(
            bases,
            [
                "/backdrop/screen0/monitorDVI-I-1/workspace0",
                "/backdrop/screen0/monitorDVI-I-1/workspace1",
                "/backdrop/screen0/monitor0/workspace0",
                "/backdrop/screen0/monitor0/workspace1",
            ],
        )


class BackupRestoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": self.tmp.name}
        )
        self.env.start()
        self.addCleanup(self.env.stop)

        self.xfconf_values = {
            ("xsettings", "/Net/ThemeName"): "Adwaita",
            ("xsettings", "/Net/IconThemeName"): "ReichArch",
            ("xsettings", "/Gtk/CursorThemeName"): None,
            ("xfwm4", "/general/theme"): "Default",
        }
        self.set_calls = []
        self.delete_calls = []
        patches = [
            mock.patch.object(
                xfce, "get_prop", side_effect=lambda c, p: self.xfconf_values.get((c, p))
            ),
            mock.patch.object(
                xfce,
                "list_props",
                side_effect=lambda c: {
                    "/backdrop/screen0/monitor0/workspace0/last-image": "/orig.png"
                }
                if c == "xfce4-desktop"
                else {},
            ),
            mock.patch.object(
                xfce,
                "set_prop",
                side_effect=lambda *a: self.set_calls.append(a),
            ),
            mock.patch.object(
                xfce,
                "delete_prop",
                side_effect=lambda *a, **k: self.delete_calls.append((a, k)),
            ),
            mock.patch.object(xfce, "_reload_desktop"),
            mock.patch.object(xfce, "_update_icon_cache"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_backup_track_and_restore(self):
        backup = xfce.Backup.ensure()
        self.assertTrue(backup.exists)
        manifest = json.loads(backup.path.read_text())
        self.assertEqual(
            manifest["xfconf"]["xsettings"]["/Net/ThemeName"],
            {"exists": True, "value": "Adwaita"},
        )
        self.assertFalse(
            manifest["xfconf"]["xsettings"]["/Gtk/CursorThemeName"]["exists"]
        )
        self.assertEqual(
            manifest["desktop_props"][
                "/backdrop/screen0/monitor0/workspace0/last-image"
            ]["value"],
            "/orig.png",
        )

        existing = Path(self.tmp.name) / "gtk-3.0" / "settings.ini"
        existing.parent.mkdir(parents=True)
        existing.write_text("original")
        backup.track(existing)
        existing.write_text("modified")

        created = Path(self.tmp.name) / "gtk-4.0" / "gtk.css"
        backup.track(created)
        created.parent.mkdir(parents=True)
        created.write_text("new")

        # A second track of the same path must not duplicate the backup.
        backup.track(existing)

        self.assertTrue(xfce.restore_backup(log=lambda _: None))
        self.assertEqual(existing.read_text(), "original")
        self.assertFalse(created.exists())
        self.assertFalse(util.backup_dir().exists())

        # Restored existing xfconf values...
        self.assertIn(("xsettings", "/Net/ThemeName", "Adwaita"), self.set_calls)
        self.assertIn(("xfwm4", "/general/theme", "Default"), self.set_calls)
        # ...deleted properties that did not exist before...
        self.assertIn(
            (("xsettings", "/Gtk/CursorThemeName"), {}),
            self.delete_calls,
        )
        # ...cleared and recreated the backdrop tree.
        self.assertIn(
            (("xfce4-desktop", "/backdrop"), {"recursive": True}),
            self.delete_calls,
        )
        self.assertIn(
            (
                "xfce4-desktop",
                "/backdrop/screen0/monitor0/workspace0/last-image",
                "/orig.png",
                "string",
            ),
            self.set_calls,
        )


if __name__ == "__main__":
    unittest.main()
