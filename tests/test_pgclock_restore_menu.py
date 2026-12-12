"""pgclock.sh restore and SSL menus, run for real with the CLI and systemd stubbed out.

The order matters: the backup is checked before anything stops, the service stops only after the
typed confirmation, and it is started again whether the restore worked or not.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PGCLOCK_SH = ROOT / "pgclock.sh"

STUBS = r"""
service_user() { echo "$(whoami)"; }
service_installed() { return 0; }
run_cli() {
  echo "CLI $*" >> "$LOG"
  case "$1" in
    restore-check) return "${CHECK_RC:-0}" ;;
    restore) return "${RESTORE_RC:-0}" ;;
    ssl) return "${SSL_RC:-0}" ;;
  esac
}
stop_service_if_any() { echo "STOP" >> "$LOG"; }
restart_service_if_any() { echo "START" >> "$LOG"; }
detect_server_ip() { echo 203.0.113.5; }
panel_public_base_url() { echo https://panel.example.com; }
banner_small() { :; }
sudo_wrap() { "$@"; }
prompt_read() {
  # Answers come from a file: the backup picker reads inside a command substitution (a subshell).
  local __var="$1" answer
  answer="$(head -n 1 "$ANSWERS")"
  sed -i '1d' "$ANSWERS"
  printf -v "$__var" '%s' "$answer"
}
"""


class MenuCase(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("bash") is None:
            self.skipTest("bash not installed")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.log = self.tmp / "calls.log"
        self.inbox = self.tmp / "backups"
        self.inbox.mkdir()

    def run_menu(self, function: str, *, answers: list[str], **env: str) -> list[str]:
        script = (
            f'source "{PGCLOCK_SH}"\n{STUBS}\n'
            f'backup_inbox() {{ echo "{self.inbox}"; }}\n'
            f'{function} || echo "RC=$?" >> "$LOG"\n'
        )
        answers_file = self.tmp / "answers"
        answers_file.write_text("".join(f"{a}\n" for a in answers), encoding="utf-8")
        run_env = {**os.environ, "LOG": str(self.log), "ANSWERS": str(answers_file), **env}
        subprocess.run(["bash", "-c", script], env=run_env, capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL, check=False)
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def drop(self, name: str) -> Path:
        path = self.inbox / name
        path.write_bytes(b"PK")
        return path



class RestoreMenuTests(MenuCase):
    def test_a_confirmed_restore_checks_then_stops_restores_and_starts(self) -> None:
        self.drop("from-old-server.zip")
        calls = self.run_menu("cmd_restore_server", answers=["1", "y", "restore"])
        self.assertEqual(calls, [
            "CLI restore-check from-old-server.zip",
            "STOP",
            "CLI restore from-old-server.zip --yes --no-restart --env",
            "START",
        ])

    def test_the_backup_file_is_made_private(self) -> None:
        path = self.drop("b.zip")
        path.chmod(0o644)
        self.run_menu("cmd_restore_server", answers=["1", "n", "no"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_wrong_word_changes_nothing(self) -> None:
        self.drop("b.zip")
        calls = self.run_menu("cmd_restore_server", answers=["1", "y", "yes"])
        self.assertEqual(calls, ["CLI restore-check b.zip"])

    def test_a_blocked_backup_never_stops_the_service(self) -> None:
        self.drop("b.zip")
        calls = self.run_menu("cmd_restore_server", answers=["1", "y", "restore"], CHECK_RC="3")
        self.assertEqual(calls, ["CLI restore-check b.zip", "RC=1"])

    def test_the_service_starts_again_after_a_failed_restore(self) -> None:
        self.drop("b.zip")
        calls = self.run_menu("cmd_restore_server", answers=["1", "n", "restore"], RESTORE_RC="1")
        self.assertEqual(calls[-3:], ["CLI restore b.zip --yes --no-restart", "START", "RC=1"])

    def test_an_empty_folder_or_a_bad_number_does_nothing(self) -> None:
        self.assertEqual(self.run_menu("cmd_restore_server", answers=["1"]), [])
        self.drop("b.zip")
        self.assertEqual(self.run_menu("cmd_restore_server", answers=["7"]), [])

    def test_newest_backup_is_listed_first(self) -> None:
        old = self.drop("old.zip")
        os.utime(old, (1_000_000, 1_000_000))
        self.drop("new.zip")
        self.drop("notes.txt")
        calls = self.run_menu("cmd_restore_server", answers=["1", "n", "no"])
        self.assertEqual(calls, ["CLI restore-check new.zip"])


class SslMenuTests(MenuCase):
    def test_the_service_restarts_only_after_the_certificate_step_worked(self) -> None:
        calls = self.run_menu("ssl_apply_and_restart renew", answers=[])
        self.assertEqual(calls, ["CLI ssl renew", "START"])
        self.log.unlink()
        calls = self.run_menu("ssl_apply_and_restart renew", answers=[], SSL_RC="1")
        self.assertEqual(calls, ["CLI ssl renew", "RC=1"])

    def test_issue_stops_at_a_failed_domain_check(self) -> None:
        calls = self.run_menu("ssl_issue_domain", answers=["https://Panel.Example.com/login"], SSL_RC="3")
        self.assertEqual(calls, ["CLI ssl check panel.example.com", "RC=1"])


if __name__ == "__main__":
    unittest.main()
