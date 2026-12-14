"""Optional packages are installed after the service starts, once at a time, and never block it.

requirements.txt stays as earlier releases installed it, because their updater skips pip only while
it is unchanged; packages a release adds go into requirements-optional.txt and are installed here.
"""

from __future__ import annotations

import fcntl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import optional_packages as op

ROOT = Path(__file__).resolve().parents[1]
MISSING = "pgclock-test-package-that-is-not-installed"


class OptionalPackagesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "data" / "optional_packages.json"
        self.requirements = self.root / op.OPTIONAL_REQUIREMENTS
        self.requirements.write_text(f"# comment\n{MISSING}>=1,<2\n", encoding="utf-8")

    def install(self, now: float = 1_000_000.0) -> str:
        return op.install_missing(root=self.root, python="/venv/bin/python", state_file=self.state, now=now)

    def test_names_ignore_versions_extras_options_and_comments(self) -> None:
        self.requirements.write_text("# x\nopenpyxl>=3.1,<4  # excel\nqrcode[pil]>=8\n-r other.txt\n\n",
                                     encoding="utf-8")
        self.assertEqual(op.requirement_names(self.requirements), ["openpyxl", "qrcode"])

    def test_nothing_runs_when_every_package_is_installed(self) -> None:
        self.requirements.write_text("pytest>=1\n", encoding="utf-8")
        with mock.patch.object(op, "_run_pip") as pip:
            self.assertEqual(self.install(), op.NOTHING_TO_INSTALL)
        pip.assert_not_called()

    def test_a_missing_package_is_installed_with_short_network_timeouts(self) -> None:
        with mock.patch.object(op, "_run_pip", return_value=(0, "")) as pip:
            self.assertEqual(self.install(), op.INSTALLED)
        command = pip.call_args.args[0]
        self.assertEqual(command[:4], ["/venv/bin/python", "-m", "pip", "install"])
        self.assertIn("--timeout", command)
        self.assertIn("--retries", command)
        self.assertEqual(command[-1], str(self.requirements))

    def test_after_a_failure_restarts_do_not_ask_the_index_again_until_the_wait_ends(self) -> None:
        with mock.patch.object(op, "_run_pip", return_value=(1, "ERROR: network unreachable")) as pip:
            self.assertEqual(self.install(now=1_000_000.0), op.FAILED)
            self.assertEqual(self.install(now=1_000_000.0 + op.RETRY_AFTER_SEC - 1), op.WAITING_AFTER_FAILURE)
            self.assertEqual(pip.call_count, 1)
            self.assertEqual(self.install(now=1_000_000.0 + op.RETRY_AFTER_SEC), op.FAILED)
            self.assertEqual(pip.call_count, 2)

    def test_a_new_list_from_an_update_is_tried_at_once_after_an_earlier_failure(self) -> None:
        with mock.patch.object(op, "_run_pip", return_value=(1, "error")):
            self.install()
        self.requirements.write_text(f"{MISSING}>=1,<3\n", encoding="utf-8")
        with mock.patch.object(op, "_run_pip", return_value=(0, "")) as pip:
            self.assertEqual(self.install(), op.INSTALLED)
        pip.assert_called_once()

    def test_a_second_install_while_one_runs_does_nothing(self) -> None:
        self.state.parent.mkdir(parents=True)
        with open(self.state.with_suffix(".lock"), "w", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(op, "_run_pip") as pip:
                self.assertEqual(self.install(), op.BUSY)
        pip.assert_not_called()

    def test_a_pip_that_hangs_or_is_missing_is_a_failure_not_an_exception(self) -> None:
        with mock.patch.object(op.subprocess, "run", side_effect=op.subprocess.TimeoutExpired("pip", 1)):
            self.assertEqual(op._run_pip(["pip"]), (1, "timeout"))
        with mock.patch.object(op.subprocess, "run", side_effect=FileNotFoundError("python")):
            self.assertEqual(op._run_pip(["pip"])[0], 1)

    def test_startup_starts_no_thread_when_nothing_is_missing(self) -> None:
        with mock.patch.object(op, "missing_packages", return_value=[]), \
                mock.patch.object(op.threading, "Thread") as thread:
            self.assertIsNone(op.start_background_install())
        thread.assert_not_called()


class ReleaseRequirementsTests(unittest.TestCase):
    def test_the_excel_package_is_installed_after_start_not_by_the_updater(self) -> None:
        # The updater of 0.8.4 to 0.9.1 skips pip only while requirements.txt is unchanged; with the
        # Excel package in it, every such server went to the package index during the update.
        names = set(op.requirement_names(ROOT / "requirements.txt"))
        optional = set(op.requirement_names(ROOT / op.OPTIONAL_REQUIREMENTS))
        self.assertIn("openpyxl", optional)
        self.assertFalse(names & optional)


if __name__ == "__main__":
    unittest.main()
