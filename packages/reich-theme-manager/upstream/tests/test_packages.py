import unittest
from unittest import mock

from reich_theme_manager import packages
from reich_theme_manager.catalog import DESIGNS_BY_ID


class FakeResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class PackagesTest(unittest.TestCase):
    def setUp(self):
        packages._PRIV_PREFIX = None
        self.temple = DESIGNS_BY_ID["temple"]
        self.sweet = DESIGNS_BY_ID["sweet"]

    def tearDown(self):
        packages._PRIV_PREFIX = None

    def test_dependency_plan_success(self):
        result = FakeResult(
            stdout="athena-temple-design\nathena-cyan-base\noreo-blue-cursors\n"
        )
        with mock.patch.object(packages, "_run", return_value=result):
            pkgs, missing = packages.dependency_plan("athena-temple-design")
        self.assertEqual(len(pkgs), 3)
        self.assertEqual(missing, [])

    def test_dependency_plan_reports_missing_aur_deps(self):
        result = FakeResult(
            returncode=1,
            stderr=(
                "error: failed to prepare transaction (could not satisfy dependencies)\n"
                ":: unable to satisfy dependency 'candy-icons-git' required by athena-sweetdark-design\n"
                ":: unable to satisfy dependency 'sweet-folders-icons-git' required by athena-sweetdark-design\n"
            ),
        )
        with mock.patch.object(packages, "_run", return_value=result):
            pkgs, missing = packages.dependency_plan("athena-sweetdark-design")
        self.assertEqual(pkgs, [])
        self.assertEqual(
            missing, ["candy-icons-git", "sweet-folders-icons-git"]
        )

    def test_privileged_prefix_root(self):
        with mock.patch.object(packages.os, "geteuid", return_value=0):
            self.assertEqual(packages.privileged_prefix(), [])

    def test_privileged_prefix_passwordless_sudo(self):
        with (
            mock.patch.object(packages.os, "geteuid", return_value=1000),
            mock.patch.object(packages.shutil, "which", return_value="/usr/bin/sudo"),
            mock.patch.object(
                packages.subprocess, "run", return_value=FakeResult(returncode=0)
            ),
        ):
            self.assertEqual(packages.privileged_prefix(), ["sudo", "-n"])

    def test_install_design_already_installed(self):
        logs = []
        with mock.patch.object(packages, "is_installed", return_value=True):
            self.assertTrue(packages.install_design(self.temple, log=logs.append))
        self.assertIn("already installed", logs[0])

    def test_install_design_refuses_unknown_repo(self):
        with (
            mock.patch.object(packages, "is_installed", return_value=False),
            mock.patch.object(packages, "repo_info", return_value=None),
        ):
            with self.assertRaises(packages.PackageError):
                packages.install_design(self.temple, log=lambda _: None)

    def test_install_design_builds_missing_aur_and_installs(self):
        calls = []

        def fake_dependency_plan(package):
            # First pass reports two missing deps, then resolves.
            if not any("candy-icons-git" in c for c in calls):
                return [], ["candy-icons-git", "sweet-folders-icons-git"]
            return ["sweet-dark-gtk-theme", "athena-sweetdark-design"], []

        logs = []
        with (
            mock.patch.object(packages, "is_installed", side_effect=[False, True]),
            mock.patch.object(
                packages,
                "repo_info",
                return_value={"Repository": "athena", "Version": "1.0.3-2"},
            ),
            mock.patch.object(
                packages, "dependency_plan", side_effect=fake_dependency_plan
            ),
            mock.patch.object(
                packages, "aur_build", side_effect=lambda dep, log: calls.append(dep)
            ),
            mock.patch.object(
                packages, "privileged_prefix", return_value=["sudo", "-n"]
            ),
            mock.patch.object(packages, "run_streaming", return_value=0) as stream,
        ):
            ok = packages.install_design(self.sweet, log=logs.append)
        self.assertTrue(ok)
        self.assertEqual(calls, ["candy-icons-git", "sweet-folders-icons-git"])
        cmd = stream.call_args.args[0]
        self.assertEqual(
            cmd[:4], ["sudo", "-n", "pacman", "-S"]
        )
        self.assertIn("athena-sweetdark-design", cmd)

    def test_transaction_download_size(self):
        result = FakeResult(
            stdout="athena-gruvbox-base|6173803\nfuchsia-pop|1295326\n"
        )
        with mock.patch.object(packages, "_run", return_value=result):
            self.assertEqual(
                packages.transaction_download_size("athena-cyborg-design"),
                (7469129, 2),
            )

    def test_design_status_installed(self):
        with mock.patch.object(packages, "installed_version", return_value="1.0-1"):
            status = packages.design_status(self.temple)
        self.assertTrue(status["installed"])
        self.assertTrue(status["available"])
        self.assertEqual(status["installed_version"], "1.0-1")


if __name__ == "__main__":
    unittest.main()
