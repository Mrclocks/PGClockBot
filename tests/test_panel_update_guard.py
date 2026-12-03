"""The panel update must not restart into code that cannot be imported."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import panel_update


def _write_app(root: Path, *, main_body: str) -> None:
    (root / "app" / "api").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "main.py").write_text(main_body, encoding="utf-8")
    (root / "app" / "bot.py").write_text("", encoding="utf-8")
    (root / "app" / "api" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "api" / "app.py").write_text("", encoding="utf-8")


class VerifyNewCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patches = [
            mock.patch.object(panel_update, "_repo_root", return_value=self.root),
            mock.patch.object(panel_update, "_append_log"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_importable_code_passes_without_touching_git(self) -> None:
        _write_app(self.root, main_body="")
        calls: list[list[str]] = []
        real_run = panel_update._run

        def spy(cmd, **kwargs):
            calls.append(cmd)
            return real_run(cmd, **kwargs)

        with mock.patch.object(panel_update, "_run", side_effect=spy):
            panel_update._verify_new_code(self.root, git="git", previous_head="a" * 40)
        self.assertFalse(any("reset" in cmd for cmd in calls))

    def test_code_that_cannot_be_imported_is_refused_and_the_previous_commit_restored(self) -> None:
        _write_app(self.root, main_body="from app.services.daily_report import format_jalali_parts\n")
        resets: list[list[str]] = []
        real_run = panel_update._run

        def spy(cmd, **kwargs):
            if "reset" in cmd:
                resets.append(cmd)
                return 0, ""
            return real_run(cmd, **kwargs)

        with mock.patch.object(panel_update, "_run", side_effect=spy):
            with self.assertRaises(RuntimeError) as caught:
                panel_update._verify_new_code(self.root, git="git", previous_head="b" * 40)
        self.assertIn("کد قبلی برگردانده شد", str(caught.exception))
        self.assertEqual(resets, [["git", "reset", "--hard", "b" * 40]])

    def test_without_a_known_previous_commit_nothing_is_reset(self) -> None:
        _write_app(self.root, main_body="raise ImportError('broken')\n")
        resets: list[list[str]] = []
        real_run = panel_update._run

        def spy(cmd, **kwargs):
            if "reset" in cmd:
                resets.append(cmd)
            return real_run(cmd, **kwargs)

        with mock.patch.object(panel_update, "_run", side_effect=spy):
            with self.assertRaises(RuntimeError) as caught:
                panel_update._verify_new_code(self.root, git=None, previous_head=None)
        self.assertEqual(resets, [])
        self.assertIn("bash pgclock.sh update", str(caught.exception))

    def test_current_head_is_unknown_outside_a_git_checkout(self) -> None:
        self.assertIsNone(panel_update._current_head("git", self.root))
        self.assertIsNone(panel_update._current_head(None, self.root))


if __name__ == "__main__":
    unittest.main()
