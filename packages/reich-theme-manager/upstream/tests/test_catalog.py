import unittest

from reich_theme_manager import util
from reich_theme_manager.catalog import DESIGNS, DESIGNS_BY_ID, resolve_design


class CatalogTest(unittest.TestCase):
    def test_ids_and_packages_are_unique(self):
        self.assertEqual(len(DESIGNS), 8)
        self.assertEqual(len({d.id for d in DESIGNS}), 8)
        self.assertEqual(len({d.package for d in DESIGNS}), 8)

    def test_upstream_mapping(self):
        temple = DESIGNS_BY_ID["temple"]
        self.assertEqual(temple.package, "athena-temple-design")
        self.assertEqual(temple.gtk_theme, "Tokyonight-Dark")
        self.assertEqual(temple.icon_theme, "FairyWren_Dark")
        self.assertEqual(temple.cursor_theme, "oreo_blue_cursors")
        self.assertEqual(
            temple.background, "/usr/share/backgrounds/athena/temple.png"
        )
        self.assertEqual(temple.colorbase, "cyan")
        self.assertEqual(temple.xfwm_theme, "Everblush-xfwm")

        htb = DESIGNS_BY_ID["hackthebox"]
        self.assertEqual(htb.gtk_theme, "Matrix-Dark")
        self.assertEqual(htb.icon_theme, "Matrix-Sweet")
        self.assertEqual(htb.cursor_theme, "Afterglow-Dracula-Green")

    def test_human_size(self):
        self.assertEqual(util.human_size(512), "512 B")
        self.assertEqual(util.human_size(2048), "2.0 KiB")
        self.assertEqual(util.human_size(5 * 1024 * 1024), "5.0 MiB")

    def test_resolve_aliases(self):
        self.assertEqual(resolve_design("Temple").id, "temple")
        self.assertEqual(resolve_design("Hack The Box").id, "hackthebox")
        self.assertEqual(resolve_design("hack-the-box").id, "hackthebox")
        self.assertEqual(resolve_design("htb").id, "hackthebox")
        self.assertEqual(resolve_design("Red Moon").id, "redmoon")
        self.assertEqual(resolve_design("sweetdark").id, "sweet")
        self.assertEqual(resolve_design("athena-cyborg-design").id, "cyborg")
        with self.assertRaises(ValueError):
            resolve_design("does-not-exist")


if __name__ == "__main__":
    unittest.main()
