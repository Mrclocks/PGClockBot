"""The panel update installs the new version's packages before it changes any code.

An update runs with the code of the version being replaced. When it switched the code first and
the package install then failed, the server was left with code it could not start, so the next
restart took the bot and the panel down. These tests use a real git checkout of an old and a new
commit, like a server updating from its remote.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import panel_update, update_runner

OLD_REQUIREMENTS = "fastapi>=0.1\n"
NEW_REQUIREMENTS = "fastapi>=0.1\nopenpyxl>=3.1,<4\n"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, *, version: str, requirements: str) -> str:
    (repo / "VERSION").write_text(version + "\n", encoding="utf-8")
    (repo / "requirements.txt").write_text(requirements, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", version)
    return _git(repo, "rev-parse", "HEAD")


def _apply(root: Path, *, git: str | None, branch: str, workdir: Path, previous_head: str | None = None) -> None:
    """Both stages in this process: fetch and unpack like the panel, then the runner on the result."""
    workdir.mkdir(parents=True, exist_ok=True)
    new = panel_update._fetch_new_version(root, git=git, branch=branch, workdir=workdir)
    job = update_runner.UpdateJob(root=root, source=new.source, git=git, git_ref=new.git_ref,
                                  previous_head=previous_head, status=update_runner.StatusFile(workdir / "status.json"))
    code, message = update_runner.run(job)
    if code != update_runner.EXIT_READY:
        raise RuntimeError(message)


def _second_stage_in_process(real_run):
    """Route the panel's runner command to ``update_runner.main`` here, so no interpreter is started."""

    def run(cmd: list[str], **kwargs) -> tuple[int, str]:
        if "app.services.update_runner" in cmd:
            return update_runner.main(cmd[cmd.index("app.services.update_runner") + 1:]), ""
        return real_run(cmd, **kwargs)

    return run


class _QuietRunnerMixin:
    """The runner's import check and optional Xray step need a real install; these tests are about git and pip."""

    def _quiet_runner(self) -> None:
        for patch in (
            mock.patch.object(update_runner, "backup_database"),
            mock.patch.object(update_runner, "verify_new_code"),
            mock.patch.object(update_runner, "setup_updated_monitor_core"),
        ):
            patch.start()
            self.addCleanup(patch.stop)


class PackagesFirstTests(_QuietRunnerMixin, unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        upstream = base / "upstream"
        upstream.mkdir()
        _git(upstream, "init", "-q", "-b", "dev")
        self.old_head = _commit(upstream, version="0.8.4", requirements=OLD_REQUIREMENTS)
        _git(base, "clone", "-q", str(upstream), "install")
        self.new_head = _commit(upstream, version="0.9.1", requirements=NEW_REQUIREMENTS)
        self.root = base / "install"
        self.workdir = base / "work"
        self.workdir.mkdir()
        for patch in (
            mock.patch.object(panel_update, "_repo_root", return_value=self.root),
            mock.patch.object(panel_update, "_append_log"),
            mock.patch.object(panel_update, "_set_step"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self._quiet_runner()

    def _head(self) -> str:
        return _git(self.root, "rev-parse", "HEAD")

    def _version_on_disk(self) -> str:
        return (self.root / "VERSION").read_text(encoding="utf-8").strip()

    def _apply(self) -> None:
        _apply(self.root, git="git", branch="dev", workdir=self.workdir, previous_head=self.old_head)

    def test_failed_package_install_leaves_the_running_code_untouched(self) -> None:
        failing_pip = mock.Mock(return_value=(1, "ERROR: No matching distribution found for openpyxl"))
        with mock.patch.object(update_runner, "pip_install", failing_pip):
            with self.assertRaises(RuntimeError) as caught:
                self._apply()
        self.assertIn("کد فعلی دست نخورد", str(caught.exception))
        self.assertIn("pgclock update", str(caught.exception))
        self.assertEqual(self._head(), self.old_head)
        self.assertEqual(self._version_on_disk(), "0.8.4")

    def test_a_failed_database_backup_stops_the_update_before_anything_changes(self) -> None:
        pip = mock.Mock(return_value=(0, ""))
        with mock.patch.object(update_runner, "pip_install", pip), mock.patch.object(
            update_runner, "backup_database", side_effect=update_runner.UpdateStepError("بکاپ نشد؛ کد فعلی دست نخورد")
        ):
            with self.assertRaises(RuntimeError):
                self._apply()
        pip.assert_not_called()
        self.assertEqual(self._head(), self.old_head)

    def test_new_versions_packages_are_installed_while_the_old_code_is_still_on_disk(self) -> None:
        seen: list[tuple[str, str, str]] = []

        def pip(root: Path, requirements: Path) -> tuple[int, str]:
            seen.append((requirements.read_text(encoding="utf-8"), self._head(), self._version_on_disk()))
            return 0, ""

        with mock.patch.object(update_runner, "pip_install", side_effect=pip):
            self._apply()
        self.assertEqual(seen, [(NEW_REQUIREMENTS, self.old_head, "0.8.4")])
        self.assertEqual(self._head(), self.new_head)
        self.assertEqual(self._version_on_disk(), "0.9.1")

    def test_a_failure_after_the_switch_puts_the_previous_commit_back(self) -> None:
        with mock.patch.object(update_runner, "pip_install", return_value=(0, "")), mock.patch.object(
            update_runner, "setup_updated_monitor_core", side_effect=OSError("disk full")
        ):
            with self.assertRaises(RuntimeError) as caught:
                self._apply()
        self.assertIn("کد قبلی برگردانده شد", str(caught.exception))
        self.assertEqual(self._head(), self.old_head)
        self.assertEqual(self._version_on_disk(), "0.8.4")

    def test_a_whole_update_with_failing_packages_ends_in_an_error_without_restart(self) -> None:
        restart = mock.Mock(return_value=(True, ""))
        finished: list[str] = []
        with mock.patch.object(update_runner, "pip_install", return_value=(1, "network unreachable")), \
                mock.patch.object(panel_update, "_run", side_effect=_second_stage_in_process(panel_update._run)), \
                mock.patch.object(panel_update, "_restart_service", restart), \
                mock.patch.object(panel_update, "_ensure_git", return_value="git"), \
                mock.patch.object(panel_update, "write_status"), \
                mock.patch.object(panel_update, "get_update_channel", return_value="dev"), \
                mock.patch.object(panel_update, "set_deployed_channel") as deployed, \
                mock.patch.object(panel_update, "_finish_error", side_effect=lambda e: finished.append(str(e))):
            panel_update._do_update("0.9.1")
        restart.assert_not_called()
        deployed.assert_not_called()
        self.assertEqual(len(finished), 1)
        self.assertIn("کد فعلی دست نخورد", finished[0])
        self.assertEqual(self._head(), self.old_head)


class SingleBranchCloneTests(_QuietRunnerMixin, unittest.TestCase):
    """``get.sh`` clones only ``main``; updating to the dev channel must still reach ``origin/dev``."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        upstream = base / "upstream"
        upstream.mkdir()
        _git(upstream, "init", "-q", "-b", "main")
        self.main_head = _commit(upstream, version="0.9.2", requirements=OLD_REQUIREMENTS)
        _git(upstream, "checkout", "-q", "-b", "dev")
        self.dev_head = _commit(upstream, version="0.9.3", requirements=NEW_REQUIREMENTS)
        _git(upstream, "checkout", "-q", "main")
        _git(base, "clone", "-q", "-b", "main", "--single-branch", str(upstream), "install")
        self.root = base / "install"
        self.workdir = base / "work"
        self.workdir.mkdir()
        for patch in (
            mock.patch.object(panel_update, "_repo_root", return_value=self.root),
            mock.patch.object(panel_update, "_append_log"),
            mock.patch.object(panel_update, "_set_step"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self._quiet_runner()

    def test_dev_channel_update_works_on_a_clone_that_tracks_only_main(self) -> None:
        installed: list[str] = []

        def pip(root: Path, requirements: Path) -> tuple[int, str]:
            installed.append(requirements.read_text(encoding="utf-8"))
            return 0, ""

        with mock.patch.object(update_runner, "pip_install", side_effect=pip), \
                mock.patch.object(panel_update, "_download_archive") as archive:
            _apply(self.root, git="git", branch="dev", workdir=self.workdir)
        archive.assert_not_called()
        self.assertEqual(installed, [NEW_REQUIREMENTS])
        self.assertEqual(_git(self.root, "rev-parse", "HEAD"), self.dev_head)
        self.assertEqual(_git(self.root, "rev-parse", "origin/main"), self.main_head)


    def _fetch_refspecs(self) -> list[str]:
        return _git(self.root, "config", "--get-all", "remote.origin.fetch").splitlines()

    def test_the_dev_mapping_is_stored_once_so_older_updaters_reach_origin_dev(self) -> None:
        with mock.patch.object(update_runner, "pip_install", return_value=(0, "")):
            _apply(self.root, git="git", branch="dev", workdir=self.workdir / "first")
            _apply(self.root, git="git", branch="dev", workdir=self.workdir / "second")
        dev_refspec = "+refs/heads/dev:refs/remotes/origin/dev"
        self.assertEqual(self._fetch_refspecs().count(dev_refspec), 1)
        upstream = self.root.parent / "upstream"
        _git(upstream, "checkout", "-q", "dev")
        next_dev = _commit(upstream, version="0.9.4", requirements=NEW_REQUIREMENTS)
        # The bare fetch an updater up to 0.9.2 runs.
        _git(self.root, "fetch", "--no-tags", "--prune", "origin", "dev")
        self.assertEqual(_git(self.root, "rev-parse", "origin/dev"), next_dev)

    def test_a_fetched_commit_that_cannot_be_unpacked_falls_back_to_the_archive(self) -> None:
        archive_src = self.root.parent / "archive" / "PGClockBot-dev"
        archive_src.mkdir(parents=True)
        (archive_src / "VERSION").write_text("0.9.3\n", encoding="utf-8")
        (archive_src / "requirements.txt").write_text(NEW_REQUIREMENTS, encoding="utf-8")
        with mock.patch.object(update_runner, "pip_install", return_value=(0, "")) as pip, \
                mock.patch.object(panel_update, "_extract_tar", side_effect=OSError("disk full")), \
                mock.patch.object(panel_update, "_download_archive", return_value=archive_src) as archive:
            _apply(self.root, git="git", branch="dev", workdir=self.workdir)
        archive.assert_called_once()
        pip.assert_called_once_with(self.root, archive_src / "requirements.txt")
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8").strip(), "0.9.3")

    def test_a_channel_missing_on_the_remote_falls_back_to_the_archive(self) -> None:
        archive_src = self.root.parent / "archive" / "PGClockBot-beta"
        archive_src.mkdir(parents=True)
        (archive_src / "VERSION").write_text("0.9.3\n", encoding="utf-8")
        (archive_src / "requirements.txt").write_text(OLD_REQUIREMENTS, encoding="utf-8")
        with mock.patch.object(update_runner, "pip_install", return_value=(0, "")), \
                mock.patch.object(panel_update, "_download_archive", return_value=archive_src) as archive:
            _apply(self.root, git="git", branch="beta", workdir=self.workdir)
        archive.assert_called_once()
        self.assertEqual(_git(self.root, "rev-parse", "HEAD"), self.main_head)


class ArchivePackagesFirstTests(_QuietRunnerMixin, unittest.TestCase):
    """Without git the new version is unpacked aside, and its packages go in before any file is copied."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "install"
        self.root.mkdir()
        (self.root / "VERSION").write_text("0.8.4\n", encoding="utf-8")
        self.src = base / "src" / "PGClockBot-dev"
        self.src.mkdir(parents=True)
        (self.src / "VERSION").write_text("0.9.1\n", encoding="utf-8")
        (self.src / "requirements.txt").write_text(NEW_REQUIREMENTS, encoding="utf-8")
        self.workdir = base / "work"
        self.workdir.mkdir()
        for patch in (
            mock.patch.object(panel_update, "_repo_root", return_value=self.root),
            mock.patch.object(panel_update, "_append_log"),
            mock.patch.object(panel_update, "_set_step"),
            mock.patch.object(panel_update, "_download_archive", return_value=self.src),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self._quiet_runner()

    def test_failed_package_install_copies_nothing(self) -> None:
        with mock.patch.object(update_runner, "pip_install", return_value=(1, "no network")):
            with self.assertRaises(RuntimeError):
                _apply(self.root, git=None, branch="dev", workdir=self.workdir)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8").strip(), "0.8.4")

    def test_packages_then_files(self) -> None:
        with mock.patch.object(update_runner, "pip_install", return_value=(0, "")) as pip:
            _apply(self.root, git=None, branch="dev", workdir=self.workdir)
        pip.assert_called_once_with(self.root, self.src / "requirements.txt")
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8").strip(), "0.9.1")


class PipInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".venv").mkdir()
        self.requirements = self.root / "requirements.txt"
        self.requirements.write_text(NEW_REQUIREMENTS, encoding="utf-8")
    def test_pip_gives_up_on_an_unreachable_index_quickly_and_is_skipped_once_done(self) -> None:
        with mock.patch.object(update_runner, "run_command", return_value=(0, "")) as run:
            self.assertEqual(update_runner.pip_install(self.root, self.requirements)[0], 0)
            update_runner.pip_install(self.root, self.requirements)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertIn("--timeout", command)
        self.assertIn("--retries", command)
        self.assertEqual(command[-1], str(self.requirements))

    def test_a_failed_install_is_tried_again_next_time(self) -> None:
        with mock.patch.object(update_runner, "run_command", return_value=(1, "error")) as run:
            update_runner.pip_install(self.root, self.requirements)
            update_runner.pip_install(self.root, self.requirements)
        self.assertEqual(run.call_count, 2)



class DatabaseBackupStepTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = update_runner.UpdateJob(root=self.root, source=self.root, git=None, git_ref=None, previous_head=None,
                                           status=update_runner.StatusFile(self.root / "status.json"))

    def test_the_installed_version_makes_the_backup(self) -> None:
        with mock.patch.object(update_runner, "run_command", return_value=(0, "")) as run:
            update_runner.backup_database(self.job)
        command = run.call_args.args[0]
        self.assertEqual(command[1:], ["-m", "app.cli", "--root", str(self.root), "backup", "--note", "pre-update"])
        self.assertEqual(run.call_args.kwargs["cwd"], self.root)

    def test_a_failed_backup_says_the_code_was_not_changed(self) -> None:
        with mock.patch.object(update_runner, "run_command", return_value=(1, "pg_dump: failed")):
            with self.assertRaises(update_runner.UpdateStepError) as caught:
                update_runner.backup_database(self.job)
        self.assertIn("کد فعلی دست نخورد", str(caught.exception))

    def test_the_operator_can_skip_the_backup(self) -> None:
        with mock.patch.dict("os.environ", {update_runner.SKIP_BACKUP_ENV: "1"}), mock.patch.object(
            update_runner, "run_command"
        ) as run:
            update_runner.backup_database(self.job)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()