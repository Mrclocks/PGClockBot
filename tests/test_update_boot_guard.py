"""Code from a panel update that keeps crashing before the app starts is replaced by the previous commit."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import update_boot_guard, update_runner


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, version: str) -> str:
    (repo / "VERSION").write_text(version + "\n", encoding="utf-8")
    _git(repo, "add", "VERSION")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", version)
    return _git(repo, "rev-parse", "HEAD")


class BootGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _git(self.root, "init", "-q", "-b", "main")
        self.old_head = _commit(self.root, "0.9.3")
        self.new_head = _commit(self.root, "0.9.4")
        (self.root / "data").mkdir()
        self.marker = self.root / "data" / update_boot_guard.BOOT_MARKER_NAME
        self.marker.write_text(json.dumps({"previous_head": self.old_head, "boots": 0}), encoding="utf-8")
        (self.root / "data" / "panel_update.json").write_text(
            json.dumps({"state": "done", "awaiting_restart": True, "log": ["x"]}), encoding="utf-8")

    def _boot(self, times: int) -> list[bool]:
        return [update_boot_guard.check_boot(self.root) for _ in range(times)]

    def _version(self) -> str:
        return (self.root / "VERSION").read_text(encoding="utf-8").strip()

    def test_a_few_failed_boots_are_only_counted(self) -> None:
        self.assertEqual(self._boot(update_boot_guard.MAX_FAILED_BOOTS), [False] * update_boot_guard.MAX_FAILED_BOOTS)
        self.assertEqual(self._version(), "0.9.4")
        self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8"))["boots"],
                         update_boot_guard.MAX_FAILED_BOOTS)

    def test_one_boot_past_the_limit_restores_the_previous_commit_and_says_so(self) -> None:
        results = self._boot(update_boot_guard.MAX_FAILED_BOOTS + 1)
        self.assertEqual(results[-1], True)
        self.assertEqual(_git(self.root, "rev-parse", "HEAD"), self.old_head)
        self.assertEqual(self._version(), "0.9.3")
        self.assertFalse(self.marker.exists())
        status = json.loads((self.root / "data" / "panel_update.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertFalse(status["awaiting_restart"])
        self.assertEqual(status["error"], update_boot_guard.ROLLED_BACK_MESSAGE)

    def test_a_boot_that_reaches_app_startup_ends_the_watch(self) -> None:
        self._boot(update_boot_guard.MAX_FAILED_BOOTS)
        update_boot_guard.confirm_update_boot(self.root)
        self.assertEqual(self._boot(5), [False] * 5)
        self.assertEqual(self._version(), "0.9.4")

    def test_a_marker_without_a_previous_commit_is_dropped(self) -> None:
        self.marker.write_text(json.dumps({"boots": 7}), encoding="utf-8")
        self.assertEqual(self._boot(1), [False])
        self.assertFalse(self.marker.exists())
        self.assertEqual(self._version(), "0.9.4")

    def test_a_marker_whose_commit_is_not_a_hash_is_dropped_without_running_git(self) -> None:
        self.marker.write_text(json.dumps({"previous_head": "--help", "boots": 9}), encoding="utf-8")
        with mock.patch.object(update_boot_guard.subprocess, "run") as run:
            self.assertEqual(self._boot(1), [False])
        run.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_an_unreadable_marker_does_not_stop_the_boot(self) -> None:
        self.marker.write_text("{not json", encoding="utf-8")
        self.assertEqual(self._boot(5), [False] * 5)
        self.assertEqual(self._version(), "0.9.4")

    def test_without_a_marker_nothing_happens(self) -> None:
        self.marker.unlink()
        with mock.patch.object(update_boot_guard.subprocess, "run") as run:
            self.assertEqual(self._boot(5), [False] * 5)
        run.assert_not_called()

    def test_the_guard_starts_the_process_again_on_the_restored_commit(self) -> None:
        self.marker.write_text(json.dumps({"previous_head": self.old_head,
                                           "boots": update_boot_guard.MAX_FAILED_BOOTS}), encoding="utf-8")
        with mock.patch.object(update_boot_guard.os, "execv") as execv:
            update_boot_guard.guard_boot(self.root)
        execv.assert_called_once()
        self.assertEqual(self._version(), "0.9.3")

    def test_a_failed_restore_keeps_the_new_code_and_does_not_restart(self) -> None:
        self.marker.write_text(json.dumps({"previous_head": "f" * 40,
                                           "boots": update_boot_guard.MAX_FAILED_BOOTS}), encoding="utf-8")
        with mock.patch.object(update_boot_guard.os, "execv") as execv:
            update_boot_guard.guard_boot(self.root)
        execv.assert_not_called()
        self.assertEqual(self._version(), "0.9.4")
        self.assertFalse(self.marker.exists())


class RunnerLeavesMarkerTests(unittest.TestCase):
    """The update arms the guard only when there is a commit to go back to."""

    def setUp(self) -> None:
        # These throwaway installs have no database to back up.
        skip = mock.patch.dict("os.environ", {update_runner.SKIP_BACKUP_ENV: "1"})
        skip.start()
        self.addCleanup(skip.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "install"
        self.source = Path(tmp.name) / "new"
        self.root.mkdir()
        (self.source / "app" / "services").mkdir(parents=True)
        (self.source / "app" / "services" / "update_boot_guard.py").write_text("", encoding="utf-8")
        self.status = update_runner.StatusFile(Path(tmp.name) / "status.json")
        self.marker = self.root / "data" / update_boot_guard.BOOT_MARKER_NAME
        for patch in (
            mock.patch.object(update_runner, "pip_install", return_value=(0, "")),
            mock.patch.object(update_runner, "verify_new_code"),
            mock.patch.object(update_runner, "setup_updated_monitor_core"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _job(self, *, git: str | None, previous_head: str | None) -> update_runner.UpdateJob:
        return update_runner.UpdateJob(root=self.root, source=self.source, git=git, git_ref=None,
                                       previous_head=previous_head, status=self.status)

    def _run(self, *, git: str | None, previous_head: str | None) -> Path:
        self.assertEqual(update_runner.run(self._job(git=git, previous_head=previous_head))[0],
                         update_runner.EXIT_READY)
        return self.marker

    def test_a_git_update_leaves_the_previous_commit_for_the_guard(self) -> None:
        marker = self._run(git="git", previous_head="a" * 40)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")),
                         {"previous_head": "a" * 40, "boots": 0})

    def test_an_update_without_git_leaves_no_marker(self) -> None:
        self.assertFalse(self._run(git=None, previous_head=None).exists())

    def test_the_guard_is_armed_before_the_code_changes(self) -> None:
        seen: list[bool] = []

        def switch(job: update_runner.UpdateJob) -> bool:
            seen.append(self.marker.exists())
            return True

        with mock.patch.object(update_runner, "git_switch", side_effect=switch):
            self._run(git="git", previous_head="a" * 40)
        self.assertEqual(seen, [True])

    def test_a_new_version_without_the_guard_gets_no_marker(self) -> None:
        (self.source / "app" / "services" / "update_boot_guard.py").unlink()
        self.assertFalse(self._run(git="git", previous_head="a" * 40).exists())

    def test_a_failure_the_runner_undid_removes_the_marker(self) -> None:
        with mock.patch.object(update_runner, "verify_new_code", side_effect=update_runner.UpdateStepError("x")), \
                mock.patch.object(update_runner, "restore_previous_code", return_value=True):
            code, _ = update_runner.run(self._job(git="git", previous_head="a" * 40))
        self.assertEqual(code, update_runner.EXIT_FAILED)
        self.assertFalse(self.marker.exists())

    def test_a_failure_that_could_not_be_undone_keeps_the_marker_for_the_next_boot(self) -> None:
        with mock.patch.object(update_runner, "verify_new_code", side_effect=update_runner.UpdateStepError("x")), \
                mock.patch.object(update_runner, "restore_previous_code", return_value=False):
            code, _ = update_runner.run(self._job(git="git", previous_head="a" * 40))
        self.assertEqual(code, update_runner.EXIT_FAILED)
        self.assertTrue(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
