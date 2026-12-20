"""Tests for automatic panel restart after updates."""

from __future__ import annotations

import inspect
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


class RestartFallbackTests(unittest.TestCase):
    def test_restart_prefers_self_restart_without_sudo(self):
        from app.services import service_control as sc

        with mock.patch.object(sc, "ensure_restart_helper", return_value=(False, "no sudo")):
            with mock.patch.object(sc, "_sudo_restart_works", return_value=False):
                with mock.patch.object(sc, "can_passwordless_sudo", return_value=False):
                    with mock.patch.object(sc, "under_systemd_service", return_value=True):
                        with mock.patch.object(
                            sc, "_schedule_self_restart", return_value=(True, "systemd")
                        ) as m:
                            with sc._restart_lock:
                                sc._restart_scheduled = False
                            ok, note = sc.restart_panel_service(reason="test", delay_sec=1.0)
                            self.assertTrue(ok)
                            self.assertIn("systemd", note)
                            m.assert_called_once()

    def test_panel_update_spawns_restart_script(self):
        src = Path("app/services/panel_update.py").read_text(encoding="utf-8")
        self.assertIn("panel_restart.py", src)
        self.assertIn("importlib.reload", src)
        self.assertTrue(Path("scripts/panel_restart.py").is_file())

    def test_schedule_signature(self):
        from app.services.service_control import schedule_panel_restart

        sig = inspect.signature(schedule_panel_restart)
        self.assertIn("delay_sec", sig.parameters)


class DetachedRestartRetryTests(unittest.TestCase):
    """The detached fallback runs the restart once, and a second time only when the first fails."""

    def _runs(self, *, first_exit: int) -> int:
        from app.services import service_control as sc

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "runs"
            script = Path(tmp) / "restart.sh"
            script.write_text(
                f'#!/bin/bash\necho run >> "{log}"\n'
                f'[ "$(wc -l < "{log}")" -gt 1 ] && exit 0\nexit {first_exit}\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            no_systemd_run = subprocess.CompletedProcess([], 1, "", "")
            with mock.patch.object(sc, "_run", return_value=no_systemd_run):
                self.assertTrue(sc._detached_restart([str(script)], delay_sec=0.8))
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and not log.exists():
                time.sleep(0.05)
            time.sleep(1.8)  # longer than the retry pause
            return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    def test_a_successful_restart_runs_once(self) -> None:
        self.assertEqual(self._runs(first_exit=0), 1)

    def test_a_failed_restart_is_retried_once(self) -> None:
        self.assertEqual(self._runs(first_exit=1), 2)


if __name__ == "__main__":
    unittest.main()
