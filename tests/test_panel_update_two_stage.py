"""The panel update runs the new version's own second stage, and falls back safely when it cannot.

An update runs with the code of the version being replaced, so a bug in the updater used to block every
update past it. The first stage now only fetches and unpacks the new version and starts the runner that
version ships; these tests pin down which runner is used and what happens when one fails.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import panel_update, update_runner

REPO_ROOT = Path(__file__).resolve().parent.parent


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class RunnerChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "install"
        self.root.mkdir()
        self.workdir = base / "work"
        self.workdir.mkdir()
        self.source = base / "new"
        (self.source / "app" / "services").mkdir(parents=True)
        (self.source / "app" / "services" / "update_runner.py").write_text("", encoding="utf-8")
        self.new = panel_update.NewVersion(source=self.source, git_ref="origin/dev")
        patch = mock.patch.object(panel_update, "_append_log")
        patch.start()
        self.addCleanup(patch.stop)

    def _apply(self, outcomes: list[dict | None], *, git: str | None = "git") -> list[Path]:
        used: list[Path] = []

        def second_stage(runner_dir: Path, **kwargs) -> dict | None:
            used.append(runner_dir)
            return outcomes[len(used) - 1]

        with mock.patch.object(panel_update, "_run_second_stage", side_effect=second_stage):
            panel_update._apply_new_version(self.root, git=git, previous_head="a" * 40, new=self.new,
                                            workdir=self.workdir)
        return used

    def test_the_new_versions_own_runner_applies_the_update(self) -> None:
        self.assertEqual(self._apply([{"outcome": "ready"}]), [self.source])

    def test_a_new_version_without_a_runner_is_applied_by_the_installed_one(self) -> None:
        (self.source / "app" / "services" / "update_runner.py").unlink()
        self.assertEqual(self._apply([{"outcome": "ready"}]), [self.root])

    def test_a_new_runner_that_never_started_falls_back_to_the_installed_one(self) -> None:
        self.assertEqual(self._apply([None, {"outcome": "ready"}]), [self.source, self.root])

    def test_a_runner_that_stopped_halfway_on_git_is_undone_before_the_installed_one_runs(self) -> None:
        resets: list[list[str]] = []

        def run(cmd: list[str], **kwargs) -> tuple[int, str]:
            resets.append(cmd)
            return 0, ""

        with mock.patch.object(panel_update, "_run", side_effect=run):
            used = self._apply([{"outcome": "started"}, {"outcome": "ready"}])
        self.assertEqual(used, [self.source, self.root])
        self.assertEqual(resets, [["git", "reset", "--hard", "a" * 40]])

    def test_a_runner_that_stopped_halfway_without_git_stops_the_update(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            self._apply([{"outcome": "started"}, {"outcome": "ready"}], git=None)
        self.assertIn("bash pgclock.sh update", str(caught.exception))

    def test_a_reported_failure_is_shown_and_not_retried(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            self._apply([{"outcome": "failed", "message": "پکیج‌ها نصب نشد"}, {"outcome": "ready"}])
        self.assertEqual(str(caught.exception), "پکیج‌ها نصب نشد")


class SecondStageProcessTests(unittest.TestCase):
    """The runner really starts as its own process from a version's files and reports through the result file."""

    def setUp(self) -> None:
        # These throwaway installs have no database to back up.
        skip = mock.patch.dict("os.environ", {update_runner.SKIP_BACKUP_ENV: "1"})
        skip.start()
        self.addCleanup(skip.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "install"
        (self.root / "app" / "api").mkdir(parents=True)
        for name in ("app/__init__.py", "app/main.py", "app/bot.py", "app/api/__init__.py", "app/api/app.py"):
            (self.root / name).write_text("", encoding="utf-8")
        (self.root / "VERSION").write_text("0.9.3\n", encoding="utf-8")
        self.source = base / "new"
        self.source.mkdir()
        (self.source / "VERSION").write_text("0.9.4\n", encoding="utf-8")
        self.result = base / "result.json"

    def test_runner_started_from_a_checkout_copies_the_new_version_and_reports_ready(self) -> None:
        new = panel_update.NewVersion(source=self.source, git_ref=None)
        with mock.patch.object(panel_update, "_append_log"):
            result = panel_update._run_second_stage(REPO_ROOT, root=self.root, new=new, git=None,
                                                    previous_head=None, result_path=self.result)
        self.assertEqual((result or {}).get("outcome"), "ready", result)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8").strip(), "0.9.4")
        status = json.loads((self.root / "data" / "panel_update.json").read_text(encoding="utf-8"))
        self.assertTrue(any("بررسی راه‌اندازی کد جدید موفق بود" in line for line in status["log"]))

    def test_the_runner_still_starts_when_the_server_sets_pythonsafepath(self) -> None:
        new = panel_update.NewVersion(source=self.source, git_ref=None)
        with mock.patch.object(panel_update, "_append_log"), mock.patch.dict(os.environ, {"PYTHONSAFEPATH": "1"}):
            result = panel_update._run_second_stage(REPO_ROOT, root=self.root, new=new, git=None,
                                                    previous_head=None, result_path=self.result)
        self.assertEqual((result or {}).get("outcome"), "ready", result)

    def test_an_unknown_protocol_changes_nothing(self) -> None:
        code = update_runner.main(["--protocol", "99", "--root", str(self.root), "--source", str(self.source),
                                   "--result", str(self.result)])
        self.assertEqual(code, update_runner.EXIT_UNSUPPORTED)
        self.assertEqual(json.loads(self.result.read_text(encoding="utf-8"))["outcome"], "unsupported")
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8").strip(), "0.9.3")


class StdlibOnlyTests(unittest.TestCase):
    """The runner starts from an unpacked version with no .env, and the guard runs before the app exists."""

    def test_runner_and_boot_guard_load_no_settings_and_no_third_party_package(self) -> None:
        probe = (
            "import sys\n"
            "before = set(sys.modules)\n"
            "import app.services.update_runner, app.services.update_boot_guard\n"
            "loaded = set(sys.modules) - before\n"
            "stdlib = set(sys.stdlib_module_names)\n"
            "print(sorted(m for m in loaded if m.split('.')[0] not in stdlib and m.split('.')[0] != 'app'))\n"
            "print(sorted(m for m in loaded if m == 'app.config' or m.startswith('app.db')))\n"
        )
        done = subprocess.run([sys.executable, "-c", probe], cwd=REPO_ROOT, capture_output=True, text=True,
                              check=True)
        self.assertEqual(done.stdout.split("\n")[:2], ["[]", "[]"], done.stderr)


class GitSnapshotTests(unittest.TestCase):
    def test_the_fetched_commit_is_unpacked_without_touching_the_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            upstream = base / "upstream"
            upstream.mkdir()
            _git(upstream, "init", "-q", "-b", "main")
            (upstream / "VERSION").write_text("0.9.3\n", encoding="utf-8")
            _git(upstream, "add", "-A")
            _git(upstream, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "a")
            _git(base, "clone", "-q", str(upstream), "install")
            (upstream / "VERSION").write_text("0.9.4\n", encoding="utf-8")
            _git(upstream, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "b")
            install = base / "install"
            with mock.patch.object(panel_update, "_append_log"), mock.patch.object(panel_update, "_set_step"):
                new = panel_update._fetch_new_version(install, git="git", branch="main", workdir=base)
            self.assertEqual(new.git_ref, "origin/main")
            self.assertEqual((new.source / "VERSION").read_text(encoding="utf-8").strip(), "0.9.4")
            self.assertEqual((install / "VERSION").read_text(encoding="utf-8").strip(), "0.9.3")


if __name__ == "__main__":
    unittest.main()
