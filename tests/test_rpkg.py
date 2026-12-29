"""End-to-end tests for rpkg using synthetic packages and local repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RPKG = ROOT / "bin" / "rpkg"
sys.path.insert(0, str(ROOT / "src"))

from rpkg.config import load_config  # noqa: E402
from rpkg.transaction import run_scriptlet  # noqa: E402
from rpkg.vercmp import vercmp  # noqa: E402


def build_pkg(
    outdir: Path,
    name: str,
    version: str,
    files: dict[str, str],
    *,
    backup: list[str] | None = None,
    depends: list[str] | None = None,
    provides: list[str] | None = None,
    conflicts: list[str] | None = None,
    replaces: list[str] | None = None,
    install: str | None = None,
    arch: str = "x86_64",
) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="rpkg-test-build-"))
    try:
        lines = [
            f"pkgname = {name}",
            f"pkgbase = {name}",
            f"pkgver = {version}",
            f"pkgdesc = test package {name}",
            f"url = https://example.invalid/{name}",
            "builddate = 1700000000",
            "packager = ReichOS Test <test@example.invalid>",
            "size = 1234",
            f"arch = {arch}",
            "license = MIT",
        ]
        for dep in depends or []:
            lines.append(f"depend = {dep}")
        for prov in provides or []:
            lines.append(f"provides = {prov}")
        for con in conflicts or []:
            lines.append(f"conflict = {con}")
        for rep in replaces or []:
            lines.append(f"replaces = {rep}")
        for b in backup or []:
            lines.append(f"backup = {b}")
        (tmp / ".PKGINFO").write_text("\n".join(lines) + "\n", encoding="utf-8")
        for rel, content in files.items():
            path = tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            path.chmod(0o644)
        if install is not None:
            (tmp / ".INSTALL").write_text(install, encoding="utf-8")
        out = outdir / f"{name}-{version}-{arch}.pkg.tar.zst"
        subprocess.run(
            ["tar", "--zstd", "-cf", str(out), "-C", str(tmp), "."],
            check=True,
            capture_output=True,
        )
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class RpkgTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rpkg-test-"))
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.repo = self.tmp / "repo"
        (self.repo / "x86_64").mkdir(parents=True)
        self.pkgbuild = self.tmp / "pkgbuild"
        self.pkgbuild.mkdir()
        self.conf = self.tmp / "rpkg.conf"
        self.conf.write_text(
            "[options]\n"
            "DBPath = /var/lib/rpkg\n"
            "CacheDir = /var/cache/rpkg/pkg\n"
            "LogFile = /var/log/rpkg.log\n"
            "PacmanDB = /var/lib/pacman/local\n"
            "Architecture = x86_64\n"
            "\n"
            "[reichos]\n"
            f"Server = file://{self.repo}/$arch\n",
            encoding="utf-8",
        )
        self.db = self.repo / "x86_64" / "reichos.db"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rpkg(self, *args: str, expect: int | None = 0):
        cmd = [sys.executable, str(RPKG), "--config", str(self.conf),
               "--root", str(self.root), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if expect is not None and proc.returncode != expect:
            self.fail(
                f"rpkg {' '.join(args)} returned {proc.returncode}, expected {expect}\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        return proc

    def publish(self, *pkgs: Path) -> None:
        # repo-add only writes the database; package files live alongside it.
        for pkg in pkgs:
            shutil.copy2(pkg, self.repo / "x86_64" / pkg.name)
        cmd = [sys.executable, str(RPKG), "repo-add", str(self.db), *map(str, pkgs)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            self.fail(f"repo-add failed: {proc.stdout}\n{proc.stderr}")

    def make_standard_repo(self) -> None:
        bar1 = build_pkg(
            self.pkgbuild, "bar", "1.0-1",
            {"usr/bin/bar": "bar 1\n", "etc/bar.conf": "bar=1\n"},
            backup=["etc/bar.conf"],
        )
        foo1 = build_pkg(
            self.pkgbuild, "foo", "1.0-1",
            {"usr/bin/foo": "foo 1\n", "etc/foo.conf": "foo=1\n"},
            backup=["etc/foo.conf"], depends=["bar>=1.0"], provides=["libfoo=1.0"],
        )
        app1 = build_pkg(
            self.pkgbuild, "app", "1.0-1",
            {"usr/bin/app": "app 1\n"},
            depends=["libfoo"],
        )
        baz1 = build_pkg(
            self.pkgbuild, "baz", "1.0-1",
            {"usr/bin/baz": "baz 1\n"},
            conflicts=["foo"],
        )
        self.publish(bar1, foo1, app1, baz1)
        self.proc = self.rpkg("-Sy")
        self.assertIn("reichos", self.proc.stdout)


class VerCmpTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(vercmp("1.0-1", "1.0-1"), 0)
        self.assertEqual(vercmp("1.0-2", "1.0-1"), 1)
        self.assertEqual(vercmp("1.0-1", "1.0-2"), -1)
        self.assertEqual(vercmp("1:1.0-1", "2.0-1"), 1)
        self.assertEqual(vercmp("1.0a-1", "1.0b-1"), -1)
        self.assertEqual(vercmp("1.0rc1-1", "1.0-1"), -1)
        self.assertEqual(vercmp("1.10-1", "1.9-1"), 1)
        # Matches pacman's vercmp: a '~' suffix is newer, while a plain alpha
        # suffix (1.0rc1) is older than the plain release.
        self.assertEqual(vercmp("1.0~rc1-1", "1.0-1"), 1)
        self.assertEqual(vercmp("1.0-1", "1.0"), 0)
        self.assertEqual(vercmp("1.0.a-1", "1.0-1"), 1)


class ScriptletTests(unittest.TestCase):
    def test_scriptlet_runs_for_real_root(self):
        tmp = Path(tempfile.mkdtemp(prefix="rpkg-scriptlet-"))
        try:
            conf = tmp / "rpkg.conf"
            conf.write_text("[options]\nPacmanDB = none\n", encoding="utf-8")
            cfg = load_config(conf, root_override="/")
            marker = tmp / "marker.txt"
            script = f"post_install() {{ echo \"$1\" > {marker}; }}\n"
            ok = run_scriptlet(cfg, script, "post_install", ["1.2-3"])
            self.assertTrue(ok)
            self.assertEqual(marker.read_text().strip(), "1.2-3")
            # Missing function is a no-op and still succeeds.
            self.assertTrue(run_scriptlet(cfg, "other() { :; }\n", "post_install", ["1"]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RpkgInstallTests(RpkgTestBase):
    def test_full_lifecycle(self):
        self.make_standard_repo()

        # Search and info against the synced repo.
        r = self.rpkg("-Ss", "foo")
        self.assertIn("reichos/foo 1.0-1", r.stdout)
        r = self.rpkg("-Si", "foo")
        self.assertIn("Name", r.stdout)
        self.assertIn("foo", r.stdout)
        self.assertIn("bar>=1.0", r.stdout)
        self.assertIn("libfoo=1.0", r.stdout)

        # Installing foo pulls in bar as a dependency.
        r = self.rpkg("-S", "--noconfirm", "--no-scripts", "foo")
        self.assertIn("bar", r.stdout)
        self.assertEqual((self.root / "usr/bin/foo").read_text(), "foo 1\n")
        self.assertEqual((self.root / "usr/bin/bar").read_text(), "bar 1\n")
        self.assertEqual((self.root / "etc/foo.conf").read_text(), "foo=1\n")

        # Queries.
        r = self.rpkg("-Q")
        self.assertIn("foo 1.0-1", r.stdout)
        self.assertIn("bar 1.0-1", r.stdout)
        r = self.rpkg("-Qe")
        self.assertIn("foo 1.0-1", r.stdout)
        self.assertNotIn("bar 1.0-1", r.stdout)
        r = self.rpkg("-Qd")
        self.assertIn("bar 1.0-1", r.stdout)
        self.assertNotIn("foo 1.0-1", r.stdout)
        r = self.rpkg("-Ql", "foo")
        self.assertIn("usr/bin/foo", r.stdout)
        self.assertIn("etc/foo.conf", r.stdout)
        r = self.rpkg("-Qo", str(self.root / "usr/bin/foo"))
        self.assertIn("is owned by foo 1.0-1", r.stdout)
        r = self.rpkg("-Qi", "foo")
        self.assertIn("Explicitly installed", r.stdout)
        r = self.rpkg("-Qi", "bar")
        self.assertIn("Installed as a dependency", r.stdout)
        r = self.rpkg("-Qs", "test package bar")
        self.assertIn("local/bar 1.0-1", r.stdout)

        # Pacman local DB mirroring + actual pacman query.
        entry = self.root / "var/lib/pacman/local/foo-1.0-1"
        self.assertTrue((entry / "desc").is_file())
        self.assertTrue((entry / "files").is_file())
        self.assertEqual(
            (self.root / "var/lib/pacman/local/ALPM_DB_VERSION").read_text().strip(), "9"
        )
        if shutil.which("pacman"):
            proc = subprocess.run(
                ["pacman", "--root", str(self.root), "-Q"], capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("foo 1.0-1", proc.stdout)
            self.assertIn("bar 1.0-1", proc.stdout)

        # Dependency already provided by foo satisfies app's virtual libfoo.
        r = self.rpkg("-S", "--noconfirm", "--no-scripts", "app")
        self.assertIn("app", r.stdout)
        self.assertFalse((self.root / "usr/bin/zzz").exists())
        self.assertEqual((self.root / "usr/bin/app").read_text(), "app 1\n")

        # Conflict error leaves system untouched.
        r = self.rpkg("-S", "--noconfirm", "--no-scripts", "baz", expect=None)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("conflict", r.stderr.lower())
        self.assertFalse((self.root / "usr/bin/baz").exists())

        # Upgrades: new bar 2.0, foo 1.1 requires bar>=2.0 and changes configs.
        bar2 = build_pkg(
            self.pkgbuild, "bar", "2.0-1",
            {"usr/bin/bar": "bar 2\n", "etc/bar.conf": "bar=2\n"},
            backup=["etc/bar.conf"],
        )
        foo2 = build_pkg(
            self.pkgbuild, "foo", "1.1-1",
            {"usr/bin/foo": "foo 2\n", "etc/foo.conf": "foo=2\n"},
            backup=["etc/foo.conf"], depends=["bar>=2.0"], provides=["libfoo=1.1"],
        )
        self.publish(bar2, foo2)
        # User customises foo.conf but leaves bar.conf alone.
        (self.root / "etc/foo.conf").write_text("custom=yes\n")
        self.rpkg("-Sy")
        r = self.rpkg("-Syu", "--noconfirm", "--no-scripts")
        self.assertIn("bar", r.stdout)
        self.assertIn("foo", r.stdout)
        self.assertEqual((self.root / "usr/bin/foo").read_text(), "foo 2\n")
        self.assertEqual((self.root / "usr/bin/bar").read_text(), "bar 2\n")
        # Unmodified bar config gets updated; modified foo config is kept + pacnew.
        self.assertEqual((self.root / "etc/bar.conf").read_text(), "bar=2\n")
        self.assertEqual((self.root / "etc/foo.conf").read_text(), "custom=yes\n")
        self.assertEqual((self.root / "etc/foo.conf.pacnew").read_text(), "foo=2\n")
        self.assertIn("foo 1.1-1", self.rpkg("-Q", "foo").stdout)
        self.assertFalse((self.root / "var/lib/pacman/local/foo-1.0-1").exists())
        self.assertTrue((self.root / "var/lib/pacman/local/foo-1.1-1/desc").is_file())

        # Removing foo is blocked while app depends on libfoo.
        r = self.rpkg("-R", "--noconfirm", "foo", expect=None)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("libfoo", r.stderr)
        self.assertTrue((self.root / "usr/bin/foo").exists())

        # Cascade + autoremove dependencies + nosave.
        r = self.rpkg("-Rcns", "--noconfirm", "foo")
        self.assertIn("app", r.stdout)
        for gone in ("usr/bin/foo", "usr/bin/bar", "usr/bin/app", "etc/foo.conf"):
            self.assertFalse((self.root / gone).exists(), gone)
        # -n means modified config is not saved as .pacsave.
        self.assertFalse((self.root / "etc/foo.conf.pacsave").exists())
        self.assertEqual(self.rpkg("-Q").stdout.strip(), "")
        self.assertEqual(list((self.root / "var/lib/pacman/local").glob("foo-*")), [])

    def test_pacsave_without_nosave(self):
        self.make_standard_repo()
        self.rpkg("-S", "--noconfirm", "--no-scripts", "foo")
        (self.root / "etc/foo.conf").write_text("changed\n")
        self.rpkg("-R", "--noconfirm", "foo")  # bar left behind as orphan
        self.assertFalse((self.root / "usr/bin/foo").exists())
        self.assertFalse((self.root / "etc/foo.conf").exists())
        self.assertEqual((self.root / "etc/foo.conf.pacsave").read_text(), "changed\n")
        self.assertIn("bar 1.0-1", self.rpkg("-Q").stdout)

        # -Rs now removes the orphaned dependency bar together with foo.
        self.rpkg("-S", "--noconfirm", "--no-scripts", "foo")
        r = self.rpkg("-Rs", "--noconfirm", "foo")
        self.assertIn("bar", r.stdout)
        self.assertEqual(self.rpkg("-Q").stdout.strip(), "")

    def test_local_package_and_download_only(self):
        self.make_standard_repo()
        self.rpkg("-Sw", "--noconfirm", "foo")
        self.assertTrue(list((self.root / "var/cache/rpkg/pkg").glob("foo-1.0-1-*.pkg.tar.zst")))
        self.assertEqual(self.rpkg("-Q").stdout.strip(), "")

        localpkg = build_pkg(
            self.pkgbuild, "localpkg", "0.1-1", {"usr/share/localpkg/data": "hello\n"}
        )
        r = self.rpkg("-U", "--noconfirm", "--no-scripts", str(localpkg))
        self.assertIn("localpkg", r.stdout)
        self.assertEqual((self.root / "usr/share/localpkg/data").read_text(), "hello\n")

    def test_replaces_and_needed(self):
        self.make_standard_repo()
        # Publish a package that replaces bar and conflicts with it.
        newbar = build_pkg(
            self.pkgbuild, "bar-ng", "3.0-1",
            {"usr/bin/bar-ng": "new bar\n"},
            conflicts=["bar"], replaces=["bar"], provides=["bar"],
        )
        self.publish(newbar)
        self.rpkg("-Sy")
        r = self.rpkg("-S", "--noconfirm", "--no-scripts", "bar-ng")
        self.assertIn("bar-ng", r.stdout)
        self.assertFalse((self.root / "usr/bin/bar").exists())
        self.assertTrue((self.root / "usr/bin/bar-ng").exists())
        self.assertNotIn("bar 1.0-1", self.rpkg("-Q").stdout)

        # --needed skips reinstall of an up-to-date package.
        r = self.rpkg("-S", "--noconfirm", "--no-scripts", "--needed", "bar-ng")
        self.assertIn("nothing to do", r.stdout)


class RpkgPacmanImportTests(RpkgTestBase):
    def test_imports_pacman_local_database(self):
        local_dir = self.root / "var/lib/pacman/local"
        entry = local_dir / "manualpkg-1.0-1"
        entry.mkdir(parents=True)
        (local_dir / "ALPM_DB_VERSION").write_text("9\n")
        (entry / "desc").write_text(
            "%NAME%\nmanualpkg\n\n%VERSION%\n1.0-1\n\n"
            "%DESC%\ninstalled by pacman\n\n%ARCH%\nx86_64\n\n"
            "%BUILDDATE%\n1700000000\n\n%INSTALLDATE%\n1700000100\n\n"
            "%PACKAGER%\nTest\n\n%SIZE%\n10\n\n%REASON%\n0\n\n"
            "%LICENSE%\nMIT\n\n%DEPENDS%\nbar\n\n",
            encoding="utf-8",
        )
        (entry / "files").write_text(
            "%FILES%\nusr/\nusr/bin/\nusr/bin/manualpkg\n\n"
            "%BACKUP%\netc/manual.conf\td41d8cd98f00b204e9800998ecf8427e\n\n",
            encoding="utf-8",
        )
        r = self.rpkg("-Q")
        self.assertIn("manualpkg 1.0-1", r.stdout)
        self.assertTrue((self.root / "var/lib/rpkg/local/db.json").is_file())
        r = self.rpkg("-Qi", "manualpkg")
        self.assertIn("installed by pacman", r.stdout)
        self.assertIn("Explicitly installed", r.stdout)
        r = self.rpkg("-Ql", "manualpkg")
        self.assertIn("usr/bin/manualpkg", r.stdout)
        r = self.rpkg("-Qo", str(self.root / "usr/bin/manualpkg"))
        self.assertIn("manualpkg", r.stdout)

        # Removing the pacman entry externally drops it from rpkg on next run.
        shutil.rmtree(entry)
        self.assertEqual(self.rpkg("-Q").stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
