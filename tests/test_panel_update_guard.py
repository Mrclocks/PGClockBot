"""The panel update must not restart into code that cannot be imported."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import panel_update, update_runner


def _write_app(root: Path, *, main_body: str) -> None:
    (root / "app" / "api").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "main.py").write_text(main_body, encoding="utf-8")
    (root / "app" / "bot.py").write_text("", encoding="utf-8")
    (root / "app" / "api" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "api" / "app.py").write_text("", encoding="utf-8")


class VerifyNewCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        # These throwaway installs have no database to back up.
        skip = mock.patch.dict("os.environ", {update_runner.SKIP_BACKUP_ENV: "1"})
        skip.start()
        self.addCleanup(skip.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "install"
        self.source = Path(self._tmp.name) / "new"
        self.source.mkdir()
        self.addCleanup(self._tmp.cleanup)
        patches = [
            mock.patch.object(update_runner, "pip_install", return_value=(0, "")),
            mock.patch.object(update_runner, "git_switch", return_value=True),
            mock.patch.object(update_runner, "setup_updated_monitor_core"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _job(self, *, git: str | None, previous_head: str | None) -> update_runner.UpdateJob:
        status = update_runner.StatusFile(Path(self._tmp.name) / "status.json")
        return update_runner.UpdateJob(root=self.root, source=self.source, git=git, git_ref="origin/dev",
                                       previous_head=previous_head, status=status)

    def _run_with_spy(self, job: update_runner.UpdateJob, *, fake_reset: bool) -> tuple[int, str, list[list[str]]]:
        resets: list[list[str]] = []
        real_run = update_runner.run_command

        def spy(cmd, **kwargs):
            if "reset" in cmd:
                resets.append(cmd)
                if fake_reset:
                    return 0, ""
            return real_run(cmd, **kwargs)

        with mock.patch.object(update_runner, "run_command", side_effect=spy):
            code, message = update_runner.run(job)
        return code, message, resets

    def test_importable_code_passes_without_touching_git(self) -> None:
        _write_app(self.root, main_body="")
        code, _, resets = self._run_with_spy(self._job(git="git", previous_head="a" * 40), fake_reset=True)
        self.assertEqual(code, update_runner.EXIT_READY)
        self.assertEqual(resets, [])

    def test_code_that_cannot_be_imported_is_refused_and_the_previous_commit_restored(self) -> None:
        _write_app(self.root, main_body="from app.services.daily_report import format_jalali_parts\n")
        code, message, resets = self._run_with_spy(self._job(git="git", previous_head="b" * 40), fake_reset=True)
        self.assertEqual(code, update_runner.EXIT_FAILED)
        self.assertIn("کد قبلی برگردانده شد", message)
        self.assertEqual(resets, [["git", "reset", "--hard", "b" * 40]])

    def test_without_a_known_previous_commit_nothing_is_reset(self) -> None:
        _write_app(self.root, main_body="raise ImportError('broken')\n")
        code, message, resets = self._run_with_spy(self._job(git=None, previous_head=None), fake_reset=False)
        self.assertEqual(code, update_runner.EXIT_FAILED)
        self.assertEqual(resets, [])
        self.assertIn("bash pgclock.sh update", message)

    def test_current_head_is_unknown_outside_a_git_checkout(self) -> None:
        self.root.mkdir()
        self.assertIsNone(panel_update._current_head("git", self.root))
        self.assertIsNone(panel_update._current_head(None, self.root))


if __name__ == "__main__":
    unittest.main()
