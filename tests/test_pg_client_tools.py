"""A restore installs the PostgreSQL client a newer backup needs instead of failing."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services import backup_restore, pg_client_tools
from app.services.backup_postgres import UNREADABLE_MESSAGE, VERSION_MESSAGE, BackupDatabaseError

CTL = Path(__file__).resolve().parents[1] / "scripts" / "pgclockbot-ctl"


class ClientVersionTests(unittest.TestCase):
    def test_the_version_that_wrote_the_backup_is_installed(self):
        self.assertEqual(pg_client_tools.client_major_for({"pg_dump_major": 17}), 17)

    def test_an_unknown_or_odd_version_falls_back_to_the_newest_client(self):
        newest = pg_client_tools.NEWEST_CLIENT_MAJOR
        for raw in (None, True, "x", 3, 99, -1):
            with self.subTest(raw=raw):
                self.assertEqual(pg_client_tools.client_major_for({"pg_dump_major": raw}), newest)
        self.assertEqual(pg_client_tools.client_major_for({}), newest)


class InstallTests(unittest.TestCase):
    def test_install_goes_through_the_constrained_helper(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(pg_client_tools, "_helper_command", return_value=["ctl", "install-pg-client", "17"]), \
                patch.object(pg_client_tools.subprocess, "run", return_value=done) as run:
            pg_client_tools.install_pg_client(17)
        self.assertEqual(run.call_args.args[0], ["ctl", "install-pg-client", "17"])

    def test_a_server_without_the_helper_gets_a_clear_message(self):
        with patch.object(pg_client_tools, "_helper_command", return_value=None):
            with self.assertRaises(BackupDatabaseError) as caught:
                pg_client_tools.install_pg_client(17)
        self.assertIn("منوی اسکریپت", str(caught.exception))

    def test_a_failed_install_never_shows_the_tool_output(self):
        failed = subprocess.CompletedProcess([], 100, "", "E: secret-host.internal unreachable")
        with patch.object(pg_client_tools, "_helper_command", return_value=["ctl"]), \
                patch.object(pg_client_tools.subprocess, "run", return_value=failed):
            with self.assertRaises(BackupDatabaseError) as caught:
                pg_client_tools.install_pg_client(17)
        self.assertNotIn("secret-host", str(caught.exception))

    def test_an_out_of_range_version_is_refused_before_running_anything(self):
        with patch.object(pg_client_tools.subprocess, "run") as run:
            with self.assertRaises(BackupDatabaseError):
                pg_client_tools.install_pg_client(5)
        run.assert_not_called()


class RestoreReaderTests(unittest.TestCase):
    def test_an_unreadable_newer_dump_installs_its_client_and_is_read_again(self):
        report = MagicMock()
        checks = MagicMock(side_effect=[BackupDatabaseError(VERSION_MESSAGE), "/usr/lib/postgresql/17/bin/pg_restore"])
        with patch.object(backup_restore, "check_dump_readable", checks), \
                patch.object(backup_restore, "install_pg_client") as install:
            backup_restore._ensure_dump_reader(Path("dump"), {"pg_dump_major": 17}, report)
        install.assert_called_once_with(17)
        report.assert_called_once_with("tools")
        self.assertEqual(checks.call_count, 2)

    def test_a_damaged_dump_is_not_fixed_by_installing_tools(self):
        with patch.object(backup_restore, "check_dump_readable", side_effect=BackupDatabaseError(UNREADABLE_MESSAGE)), \
                patch.object(backup_restore, "install_pg_client") as install:
            with self.assertRaises(BackupDatabaseError):
                backup_restore._ensure_dump_reader(Path("dump"), {}, MagicMock())
        install.assert_not_called()


class HelperScriptTests(unittest.TestCase):
    def run_ctl(self, *args: str) -> SimpleNamespace:
        proc = subprocess.run(["bash", str(CTL), "install-pg-client", *args], capture_output=True, text=True, timeout=30)
        return SimpleNamespace(code=proc.returncode, err=proc.stderr)

    def test_the_helper_refuses_anything_but_a_plain_supported_version(self):
        for value in ("", "9", "100", "17; rm -rf /", "../17", "17 18"):
            with self.subTest(value=value):
                self.assertEqual(self.run_ctl(value).code, 2)

    def test_the_helper_advertises_the_install(self):
        proc = subprocess.run(["bash", str(CTL), "capabilities"], capture_output=True, text=True, timeout=30)
        self.assertIn("pg-client", proc.stdout.split())


if __name__ == "__main__":
    unittest.main()
