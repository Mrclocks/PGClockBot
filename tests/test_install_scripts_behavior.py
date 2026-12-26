"""Run get.sh and pgclock.sh against throwaway git repositories.

These tests execute the real shell code (no network, no systemd): a bare
repository stands in for GitHub, and shell functions or PATH stubs stand in for
systemctl, the database and the service.
"""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PGCLOCK_SH = ROOT / "pgclock.sh"
GET_SH = ROOT / "get.sh"

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}

# Stand-in manager: get.sh hands off to it, it reports what it was given.
STUB_MANAGER = """#!/usr/bin/env bash
echo "MANAGER head=$(git rev-parse HEAD) ref=${PGCLOCK_REF:-} args=$*"
"""


def _env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PGCLOCK_")}
    env.update(GIT_ENV)
    env.update(extra)
    return env


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args], cwd=cwd, env=_env(), check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


class _RepoFixture(unittest.TestCase):
    """A bare 'origin' plus a scratch checkout used to publish commits to it."""

    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git not installed")
        self.tmp = Path(tempfile.mkdtemp(prefix="pgclock-scripts-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = self.tmp / "origin.git"
        _git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(self.origin, "config", "uploadpack.allowReachableSHA1InWant", "true")
        self.author = self.tmp / "author"
        _git(self.tmp, "clone", "-q", str(self.origin), str(self.author))
        _git(self.author, "checkout", "-q", "-b", "main")
        (self.author / "pgclock.sh").write_text(STUB_MANAGER, encoding="utf-8")
        (self.author / "run.py").write_text("", encoding="utf-8")

    def publish(self, label: str) -> str:
        (self.author / "VERSION").write_text(label + "\n", encoding="utf-8")
        _git(self.author, "add", "-A")
        _git(self.author, "commit", "-q", "-m", label)
        _git(self.author, "push", "-q", "origin", "main")
        return _git(self.author, "rev-parse", "HEAD")

    def tag(self, name: str) -> None:
        _git(self.author, "tag", "-a", name, "-m", name)
        _git(self.author, "push", "-q", "origin", name)

    def clone_install(self, name: str = "PGClockBot") -> Path:
        install = self.tmp / name
        _git(self.tmp, "clone", "-q", "-b", "main", "--single-branch", str(self.origin), str(install))
        return install


class PgclockShellHarness(_RepoFixture):
    """Source pgclock.sh, move into the install dir, then run a snippet."""

    def run_pgclock(self, install: Path, snippet: str, **env: str) -> subprocess.CompletedProcess[str]:
        script = (
            f'source "{PGCLOCK_SH}"\n'
            f'cd "{install}"\n'
            f'SCRIPT_DIR="{install}"\n'
            f"{snippet}\n"
        )
        return subprocess.run(
            ["bash", "-c", script],
            env=_env(**{"PGCLOCK_REPO": str(self.origin), **env}),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            timeout=120,
        )


class SyncCodeTests(PgclockShellHarness):
    def test_pinned_tag_checks_out_tag_commit_and_keeps_runtime_files(self) -> None:
        tagged = self.publish("one")
        self.tag("v1.0.0")
        install = self.clone_install()
        self.publish("two")
        (install / ".env").write_text('WEB_PORT="9000"\n', encoding="utf-8")
        (install / "data").mkdir()
        (install / "data" / "keep.txt").write_text("x", encoding="utf-8")
        (install / "stray.txt").write_text("x", encoding="utf-8")

        res = self.run_pgclock(install, "sync_code_to_channel main", PGCLOCK_REF="v1.0.0")

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(_git(install, "rev-parse", "HEAD"), tagged)
        self.assertTrue((install / ".env").exists())
        self.assertTrue((install / "data" / "keep.txt").exists())
        self.assertFalse((install / "stray.txt").exists())

    def test_pinned_full_sha_checks_out_that_commit(self) -> None:
        first = self.publish("one")
        install = self.clone_install()
        self.publish("two")

        res = self.run_pgclock(install, "sync_code_to_channel main", PGCLOCK_REF=first)

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(_git(install, "rev-parse", "HEAD"), first)

    def test_option_like_ref_is_rejected_without_touching_tree(self) -> None:
        first = self.publish("one")
        install = self.clone_install()
        self.publish("two")

        res = self.run_pgclock(
            install, "sync_code_to_channel main || echo REJECTED", PGCLOCK_REF="--upload-pack=x"
        )

        self.assertIn("REJECTED", res.stdout)
        self.assertEqual(_git(install, "rev-parse", "HEAD"), first)

    def test_channel_sync_follows_tip_of_configured_repo(self) -> None:
        self.publish("one")
        install = self.clone_install()
        _git(install, "remote", "set-url", "origin", str(self.tmp / "missing.git"))
        tip = self.publish("two")

        res = self.run_pgclock(install, "sync_code_to_channel main")

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(_git(install, "rev-parse", "HEAD"), tip)
        self.assertEqual(_git(install, "remote", "get-url", "origin"), str(self.origin))


    def test_a_failed_download_changes_nothing(self) -> None:
        first = self.publish("one")
        install = self.clone_install()
        shutil.rmtree(self.origin)
        res = self.run_pgclock(install, "sync_code_to_channel main && echo RC=0 || echo RC=1")
        self.assertIn("RC=1", res.stdout)
        self.assertEqual(_git(install, "rev-parse", "HEAD"), first)

    def test_a_shallow_single_branch_install_can_move_to_dev(self) -> None:
        self.publish("one")
        install = self.tmp / "shallow"
        _git(self.tmp, "clone", "-q", "-b", "main", "--single-branch", "--depth", "1",
             f"file://{self.origin}", str(install))
        (self.author / "dev.txt").write_text("x", encoding="utf-8")
        _git(self.author, "add", "-A")
        _git(self.author, "commit", "-q", "-m", "dev work")
        _git(self.author, "push", "-q", "origin", "HEAD:refs/heads/dev")

        res = self.run_pgclock(install, "sync_code_to_channel dev", PGCLOCK_REPO=f"file://{self.origin}")

        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((install / "dev.txt").exists())
        self.assertEqual(_git(install, "rev-parse", "--abbrev-ref", "HEAD"), "dev")
        self.assertEqual(_git(install, "rev-list", "--count", "HEAD"), "1")


class WebHostTests(PgclockShellHarness):
    def setUp(self) -> None:
        super().setUp()
        self.publish("one")
        self.install = self.clone_install()
        (self.install / "data").mkdir()
        (self.install / ".env").write_text('WEB_HOST="127.0.0.1"\n', encoding="utf-8")

    def test_a_loopback_address_chosen_after_setup_is_kept(self) -> None:
        (self.install / "data" / "setup_complete.flag").write_text("1", encoding="utf-8")
        res = self.run_pgclock(self.install, "ensure_public_web_host")
        self.assertEqual((self.install / ".env").read_text(encoding="utf-8"), 'WEB_HOST="127.0.0.1"\n')
        self.assertIn("127.0.0.1 only", res.stdout)

    def test_an_install_that_never_finished_is_made_reachable(self) -> None:
        self.run_pgclock(self.install, "ensure_public_web_host")
        self.assertIn('WEB_HOST="0.0.0.0"', (self.install / ".env").read_text(encoding="utf-8"))


class VenvInstallTests(PgclockShellHarness):
    def test_a_failed_package_install_is_reported_and_tried_again(self) -> None:
        self.publish("one")
        install = self.clone_install()
        (install / "requirements.txt").write_text("nothing==0\n", encoding="utf-8")
        venv_bin = install / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        (venv_bin / "activate").write_text("", encoding="utf-8")
        (venv_bin / "python").symlink_to("/bin/true")
        res = self.run_pgclock(
            install,
            "SYSTEM_PY=/bin/true; _python_is_supported() { return 0; }; pip() { return 1; }\n"
            "ensure_venv && echo RC=0 || echo RC=1",
        )
        self.assertIn("RC=1", res.stdout, res.stdout + res.stderr)
        self.assertFalse((install / ".venv" / ".requirements.sha256").exists())


# Stubs for everything cmd_update touches outside git. Each records a call so the
# test can see the order; the schema revision is read from a file the stubs move.
UPDATE_STUBS = r"""
calls="$SCRIPT_DIR/../calls.log"
schema_file="$SCRIPT_DIR/../schema.txt"
banner_small() { :; }
print_success() { echo "SUCCESS $1" >> "$calls"; }
ensure_pg_client_tools() { :; }
backup_before_update() { echo backup >> "$calls"; [[ "${FAIL_AT:-}" != backup ]]; }
stop_service_if_any() { echo stop >> "$calls"; }
ensure_python() { :; }
ensure_venv() { echo "venv $(git rev-parse --short HEAD)" >> "$calls"; [[ "${FAIL_AT:-}" != venv ]]; }
ensure_public_web_host() { :; }
db_schema_revision() { cat "$schema_file"; }
ensure_db_schema() {
  [[ -n "${MIGRATE_TO:-}" ]] && echo "$MIGRATE_TO" > "$schema_file"
  [[ "${FAIL_AT:-}" != schema ]]
}
service_installed() { return 1; }
restart_service_if_any() {
  echo "restart $(git rev-parse --short HEAD)" >> "$calls"
  if [[ "${FAIL_AT:-}" == restart && ! -e "$SCRIPT_DIR/../restarted_once" ]]; then
    touch "$SCRIPT_DIR/../restarted_once"
    return 1
  fi
  return 0
}
ensure_monitor_xray() { :; }
PY=/bin/true
"""


class _UpdateFixture(PgclockShellHarness):
    def setUp(self) -> None:
        super().setUp()
        self.old = self.publish("old")
        self.install = self.clone_install()
        (self.install / ".env").write_text(
            'DEPLOYED_CHANNEL="main"\nDATABASE_URL="postgresql+asyncpg://pgclock:pw@127.0.0.1:5432/pgclock"\n',
            encoding="utf-8",
        )
        self.new = self.publish("new")
        (self.tmp / "schema.txt").write_text("0100\n", encoding="utf-8")

    def update(self, **env: str) -> tuple[int, list[str]]:
        res = self.run_pgclock(
            self.install,
            UPDATE_STUBS + 'cmd_update main && echo "RC=0" || echo "RC=1"',
            **env,
        )
        calls_file = self.tmp / "calls.log"
        calls = calls_file.read_text(encoding="utf-8").split("\n")[:-1] if calls_file.exists() else []
        rc = 0 if "RC=0" in res.stdout else 1
        self.assertIn("RC=", res.stdout, res.stdout + res.stderr)
        return rc, calls

    def head(self) -> str:
        return _git(self.install, "rev-parse", "HEAD")

    def _publish_migration(self, revision: str) -> str:
        versions = self.author / "alembic" / "versions"
        versions.mkdir(parents=True, exist_ok=True)
        (versions / f"{revision}.py").write_text(f'revision: str = "{revision}"\n', encoding="utf-8")
        return self.publish(f"with {revision}")


class SafeUpdateTests(_UpdateFixture):
    def test_successful_update_backs_up_first_and_starts_new_code(self) -> None:
        rc, calls = self.update(MIGRATE_TO="0101")
        self.assertEqual(rc, 0)
        self.assertEqual(calls[:2], ["backup", "stop"])
        self.assertIn(f"restart {self.new[:7]}", calls)
        self.assertEqual(self.head(), self.new)

    def test_a_database_that_is_not_postgres_stops_the_update_before_anything_runs(self) -> None:
        (self.install / ".env").write_text(
            'DEPLOYED_CHANNEL="main"\nDATABASE_URL="mysql://root:pw@db/pgclock"\n', encoding="utf-8"
        )
        rc, calls = self.update()
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [], "no backup, stop, download or restart")
        self.assertEqual(self.head(), self.old)

    def test_failed_backup_leaves_running_panel_untouched(self) -> None:
        rc, calls = self.update(FAIL_AT="backup")
        self.assertEqual(rc, 1)
        self.assertEqual(calls, ["backup"])
        self.assertEqual(self.head(), self.old)

    def test_failed_migration_with_unchanged_schema_restores_previous_version(self) -> None:
        rc, calls = self.update(FAIL_AT="schema")
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(calls[-1], f"restart {self.old[:7]}")
        env_text = (self.install / ".env").read_text(encoding="utf-8")
        self.assertNotIn("UPDATE_CHANNEL", env_text)

    def test_failed_migration_with_changed_schema_does_not_restore_old_code(self) -> None:
        rc, calls = self.update(FAIL_AT="schema", MIGRATE_TO="0101")
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.new)
        self.assertFalse(any(c.startswith("restart") for c in calls))

    def test_failed_package_install_restores_previous_version(self) -> None:
        rc, calls = self.update(FAIL_AT="venv")
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(calls[-1], f"restart {self.old[:7]}")

    def test_new_version_that_does_not_start_is_replaced_by_previous(self) -> None:
        rc, calls = self.update(FAIL_AT="restart")
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(
            [c for c in calls if c.startswith("restart")],
            [f"restart {self.new[:7]}", f"restart {self.old[:7]}"],
        )

    def test_new_version_that_migrated_and_did_not_start_is_left_in_place(self) -> None:
        rc, calls = self.update(FAIL_AT="restart", MIGRATE_TO="0101")
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.new)
        self.assertEqual([c for c in calls if c.startswith("restart")], [f"restart {self.new[:7]}"])

    def test_an_unreachable_repository_costs_no_downtime(self) -> None:
        shutil.rmtree(self.origin)
        rc, calls = self.update()
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [], "the service was never stopped")
        self.assertEqual(self.head(), self.old)

    def test_code_older_than_the_database_is_refused_before_the_service_stops(self) -> None:
        self._publish_migration("0099")
        rc, calls = self.update()
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        self.assertEqual(self.head(), self.old)

    def test_code_that_knows_the_database_revision_is_installed(self) -> None:
        tip = self._publish_migration("0100")
        rc, _calls = self.update()
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(), tip)

    def test_hangup_during_update_restores_previous_version(self) -> None:
        # A dropped SSH session sends SIGHUP; the exit trap must bring the old version back.
        stubs = UPDATE_STUBS.replace(
            'ensure_venv() {',
            'ensure_venv() { [[ "${FAIL_AT:-}" == hangup ]] && kill -HUP $$; ',
            1,
        )
        res = self.run_pgclock(self.install, stubs + "cmd_update main", FAIL_AT="hangup")
        calls = (self.tmp / "calls.log").read_text(encoding="utf-8").split("\n")[:-1]
        self.assertEqual(res.returncode, 129, res.stdout + res.stderr)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(calls[-1], f"restart {self.old[:7]}")
        self.assertFalse((self.install / "data" / ".update-in-progress").exists())

    def test_hangup_after_migration_keeps_new_code_and_does_not_restart_old(self) -> None:
        stubs = UPDATE_STUBS.replace(
            "ensure_db_schema() {",
            'ensure_db_schema() { echo 0101 > "$schema_file"; kill -HUP $$; ',
            1,
        )
        res = self.run_pgclock(self.install, stubs + "cmd_update main")
        calls = (self.tmp / "calls.log").read_text(encoding="utf-8").split("\n")[:-1]
        self.assertEqual(res.returncode, 129, res.stdout + res.stderr)
        self.assertEqual(self.head(), self.new)
        self.assertFalse(any(c.startswith("restart") for c in calls))

    def test_second_update_is_refused_while_one_is_running(self) -> None:
        if shutil.which("flock") is None:
            self.skipTest("flock not installed")
        (self.install / "data").mkdir(exist_ok=True)
        lock = self.install / "data" / ".update.lock"
        snippet = (
            UPDATE_STUBS
            + f'exec 8>"{lock}"; flock -n 8\n'
            + '( cmd_update main ) && echo "RC=0" || echo "RC=1"'
        )
        res = self.run_pgclock(self.install, snippet)
        self.assertIn("RC=1", res.stdout)
        self.assertIn("Another update is already running", res.stdout + res.stderr)
        self.assertFalse((self.tmp / "calls.log").exists())
        self.assertEqual(self.head(), self.old)

    def test_leftover_marker_is_reported_as_interrupted_and_cleared_by_update(self) -> None:
        if shutil.which("flock") is None:
            self.skipTest("flock not installed")
        data = self.install / "data"
        data.mkdir(exist_ok=True)
        (data / ".update-in-progress").write_text("t\n", encoding="utf-8")
        (data / ".update.lock").write_text("", encoding="utf-8")
        before = self.run_pgclock(self.install, "update_progress_state")
        self.assertEqual(before.stdout.strip().splitlines()[-1], "interrupted")
        rc, _calls = self.update(MIGRATE_TO="0101")
        self.assertEqual(rc, 0)
        self.assertFalse((data / ".update-in-progress").exists())
        after = self.run_pgclock(self.install, "update_progress_state")
        self.assertEqual(after.stdout.strip().splitlines()[-1], "none")


INSTALL_STUBS = UPDATE_STUBS + r"""
require_ubuntu_22_plus() { :; }
ensure_apt_packages() { :; }
ensure_postgresql() { [[ "${FAIL_AT:-}" != postgres ]]; }
install_systemd() { :; }
service_installed() { return 0; }
service_active() { return 0; }
sudo_wrap() { echo "sudo $*" >> "$calls"; }
wait_port_listen() { :; }
probe_panel_health() { health_ok=1; }
detect_server_ip() { echo 203.0.113.5; }
systemctl() { :; }
"""


class ServiceUnitTests(_UpdateFixture):
    def test_the_service_may_open_enough_files_for_many_shop_bots(self) -> None:
        unit = self.tmp / "unit.service"
        stubs = (
            'sudo_wrap() { if [[ "$1" == cp ]]; then cp "$2" "$UNIT"; fi; }\n'
            "install_restart_helper() { :; }\n"
            "install_systemd nobody 0"
        )
        res = self.run_pgclock(self.install, stubs, UNIT=str(unit))
        self.assertTrue(unit.is_file(), res.stdout + res.stderr)
        parsed = configparser.ConfigParser(strict=False, interpolation=None)
        parsed.optionxform = str
        parsed.read_string(unit.read_text(encoding="utf-8"))
        self.assertGreaterEqual(int(parsed["Service"]["LimitNOFILE"]), 65536)
        self.assertEqual(parsed["Service"]["User"], "nobody")


class InstallOnExistingServerTests(_UpdateFixture):
    def setUp(self) -> None:
        super().setUp()
        (self.install / "data").mkdir()
        (self.install / "data" / "setup_complete.flag").write_text("1", encoding="utf-8")

    def install_run(self, snippet: str = "", **env: str) -> tuple[str, list[str]]:
        res = self.run_pgclock(self.install, INSTALL_STUBS + snippet + "\ncmd_install main; echo RC=$?", **env)
        calls_file = self.tmp / "calls.log"
        calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
        return res.stdout + res.stderr, calls

    def test_a_repair_backs_up_and_stops_before_it_changes_code(self) -> None:
        out, calls = self.install_run()
        self.assertIn("RC=0", out)
        self.assertEqual(calls[:3], ["backup", "stop", f"venv {self.new[:7]}"])
        self.assertEqual(self.head(), self.new)
        self.assertEqual(len(list(self.install.glob(".env.bak.*"))), 1)

    def test_a_repair_that_fails_halfway_puts_the_old_version_back(self) -> None:
        out, calls = self.install_run(FAIL_AT="postgres")
        self.assertNotIn("RC=0", out)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(calls[-1], f"restart {self.old[:7]}")

    def test_backing_out_changes_nothing(self) -> None:
        out, calls = self.install_run("choose_existing_install_action() { echo cancel; }")
        self.assertIn("RC=0", out)
        self.assertEqual(calls, [])
        self.assertEqual(self.head(), self.old)

    def test_choosing_update_runs_the_normal_update(self) -> None:
        out, calls = self.install_run(
            "choose_existing_install_action() { echo update; }\ncmd_update() { echo \"update $*\" >> \"$calls\"; }"
        )
        self.assertIn("RC=0", out)
        self.assertEqual(calls, ["update main"])

    def test_an_older_version_is_not_installed_over_a_newer_database(self) -> None:
        self._publish_migration("0099")
        out, calls = self.install_run()
        self.assertNotIn("RC=0", out)
        self.assertEqual([c for c in calls if not c.startswith("sudo")], [])
        self.assertEqual(self.head(), self.old)


class MenuOptionTests(PgclockShellHarness):
    def setUp(self) -> None:
        super().setUp()
        self.publish("one")
        self.install = self.clone_install()

    def test_a_failing_option_returns_to_the_menu(self) -> None:
        res = self.run_pgclock(
            self.install,
            "broken() { echo start; false; echo AFTER-ERROR; }\nrun_option broken\necho MENU-STILL-OPEN",
        )
        self.assertIn("start", res.stdout)
        self.assertNotIn("AFTER-ERROR", res.stdout)
        self.assertIn("MENU-STILL-OPEN", res.stdout)

    def test_an_option_that_exits_does_not_close_the_menu(self) -> None:
        res = self.run_pgclock(self.install, "gone() { exit 3; }\nrun_option gone\necho MENU-STILL-OPEN")
        self.assertIn("MENU-STILL-OPEN", res.stdout)
        self.assertIn("code 3", res.stdout)


class UninstallTests(PgclockShellHarness):
    STUBS = r"""
banner_small() { :; }
service_installed() { return 1; }
SERVICE_PATH=/nonexistent/unit
sudo_wrap() { :; }
pkill() { :; }
fuser() { echo "FUSER $*"; }
prompt_read() { printf -v "$1" '%s' "$WORD"; }
ask_yn() { [[ "$KEEP" == yes ]]; }
"""

    def setUp(self) -> None:
        super().setUp()
        self.publish("one")
        self.install = self.clone_install()
        backups = self.install / "data" / "backups"
        backups.mkdir(parents=True)
        (backups / "b.zip").write_text("backup", encoding="utf-8")
        (self.install / ".env").write_text("WEB_PORT=9000\n", encoding="utf-8")

    def kept(self) -> list[Path]:
        return list(self.tmp.glob("PGClockBot-kept-*"))

    def test_backups_and_env_are_kept_by_default(self) -> None:
        res = self.run_pgclock(self.install, self.STUBS + "cmd_uninstall", WORD="uninstall", KEEP="yes")
        self.assertFalse(self.install.exists(), res.stdout + res.stderr)
        (kept,) = self.kept()
        self.assertEqual((kept / "backups" / "b.zip").read_text(encoding="utf-8"), "backup")
        self.assertEqual(kept.stat().st_mode & 0o777, 0o700)
        self.assertTrue((kept / ".env").exists())
        self.assertNotIn("FUSER", res.stdout, "another program on the port is not ours to stop")

    def test_a_wrong_word_changes_nothing(self) -> None:
        self.run_pgclock(self.install, self.STUBS + "cmd_uninstall", WORD="y", KEEP="yes")
        self.assertTrue((self.install / "data" / "backups" / "b.zip").exists())
        self.assertEqual(self.kept(), [])

    def test_the_folder_is_not_deleted_when_the_backups_cannot_be_moved(self) -> None:
        self.run_pgclock(self.install, self.STUBS + "mv() { return 1; }\ncmd_uninstall || true",
                         WORD="uninstall", KEEP="yes")
        self.assertTrue((self.install / "data" / "backups" / "b.zip").exists())


class BackupBeforeUpdateTests(PgclockShellHarness):
    def setUp(self) -> None:
        super().setUp()
        self.publish("one")
        self.install = self.clone_install()
        self.fake_py = self.tmp / "fake_py"

    def _fake_python(self, exit_code: int) -> None:
        self.fake_py.write_text(
            f'#!/usr/bin/env bash\necho "$*" >> "{self.tmp}/py.log"\nexit {exit_code}\n',
            encoding="utf-8",
        )
        self.fake_py.chmod(0o755)

    def test_backup_runs_cli_backup_for_this_install(self) -> None:
        self._fake_python(0)
        res = self.run_pgclock(self.install, f'PY="{self.fake_py}"; backup_before_update && echo OK')
        self.assertIn("OK", res.stdout)
        logged = (self.tmp / "py.log").read_text(encoding="utf-8")
        self.assertIn(f"-m app.cli --root {self.install} backup --note pre-update", logged)

    def test_backup_failure_is_reported(self) -> None:
        self._fake_python(1)
        res = self.run_pgclock(self.install, f'PY="{self.fake_py}"; backup_before_update || echo FAILED')
        self.assertIn("FAILED", res.stdout)

    def test_skip_flag_bypasses_backup(self) -> None:
        self._fake_python(1)
        res = self.run_pgclock(
            self.install,
            f'PY="{self.fake_py}"; backup_before_update && echo OK',
            PGCLOCK_SKIP_BACKUP="1",
        )
        self.assertIn("OK", res.stdout)
        self.assertFalse((self.tmp / "py.log").exists())


class HealthBodyTests(PgclockShellHarness):
    def test_only_ok_true_counts_as_healthy(self) -> None:
        self.publish("one")
        install = self.clone_install()
        cases = {
            '{"ok": true}': "yes",
            '{"ok":true}': "yes",
            '{"ok": false}': "no",
            "<html>ok, true story</html>": "no",
            "": "no",
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                res = self.run_pgclock(
                    install, "health_body_is_ok \"$BODY\" && echo yes || echo no", BODY=body
                )
                self.assertEqual(res.stdout.strip().splitlines()[-1], expected)


class GetShTests(_RepoFixture):
    def setUp(self) -> None:
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        systemctl = self.bin / "systemctl"
        # is-active succeeds only when the test says the panel is running.
        systemctl.write_text(
            '#!/usr/bin/env bash\n[[ "$1" == is-active && "${FAKE_ACTIVE:-0}" == 1 ]]\n',
            encoding="utf-8",
        )
        systemctl.chmod(0o755)
        self.tmpdir = self.tmp / "tmp"
        self.tmpdir.mkdir()

    def run_get(self, *args: str, expect: int = 0, **env: str) -> subprocess.CompletedProcess[str]:
        res = subprocess.run(
            ["bash", str(GET_SH), *args],
            cwd=self.tmp,
            env=_env(
                PGCLOCK_REPO=str(self.origin),
                PATH=f"{self.bin}:{os.environ['PATH']}",
                TMPDIR=str(self.tmpdir),
                **env,
            ),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            timeout=120,
        )
        self.assertEqual(res.returncode, expect, res.stdout + res.stderr)
        return res

    def _folder_without_git(self) -> Path:
        install = self.clone_install()
        shutil.rmtree(install / ".git")
        (install / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (install / "data").mkdir()
        (install / "data" / "db.txt").write_text("rows", encoding="utf-8")
        return install

    def test_a_folder_without_git_is_replaced_and_the_old_one_kept(self) -> None:
        self.publish("one")
        install = self._folder_without_git()
        (install / "mine.txt").write_text("custom", encoding="utf-8")
        tip = self.publish("two")
        res = self.run_get()
        self.assertIn(f"MANAGER head={tip}", res.stdout)
        self.assertEqual((install / ".env").read_text(encoding="utf-8"), "SECRET=1\n")
        self.assertEqual((install / "data" / "db.txt").read_text(encoding="utf-8"), "rows")
        (previous,) = self.tmp.glob("PGClockBot.old.*")
        self.assertTrue((previous / "mine.txt").exists())

    def test_a_failed_clone_leaves_the_folder_as_it_was(self) -> None:
        self.publish("one")
        install = self._folder_without_git()
        shutil.rmtree(self.origin)
        self.run_get(expect=1)
        self.assertEqual((install / "data" / "db.txt").read_text(encoding="utf-8"), "rows")
        self.assertTrue((install / ".env").exists())
        self.assertEqual([p.name for p in self.tmp.glob("PGClockBot*")], ["PGClockBot"])

    def test_a_failed_runtime_copy_stops_before_any_change(self) -> None:
        old = self.publish("one")
        install = self.clone_install()
        (install / ".env").write_text("SECRET=1\n", encoding="utf-8")
        self.publish("two")
        broken_cp = self.bin / "cp"
        broken_cp.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        broken_cp.chmod(0o755)
        self.run_get(expect=1, PGCLOCK_CHANNEL="main")
        self.assertEqual(_git(install, "rev-parse", "HEAD"), old)

    def test_fresh_server_clones_and_hands_off_to_manager(self) -> None:
        tip = self.publish("one")
        res = self.run_get("status")
        self.assertIn(f"MANAGER head={tip}", res.stdout)
        self.assertIn("args=status", res.stdout)

    def test_running_panel_code_is_not_changed_by_bootstrap(self) -> None:
        old = self.publish("one")
        install = self.clone_install()
        self.publish("two")
        res = self.run_get(FAKE_ACTIVE="1")
        self.assertEqual(_git(install, "rev-parse", "HEAD"), old)
        self.assertIn(f"MANAGER head={old}", res.stdout)

    def test_running_panel_gets_fresh_manager_script_but_keeps_other_code(self) -> None:
        self.publish("one")
        install = self.clone_install()
        (self.author / "pgclock.sh").write_text(
            STUB_MANAGER.replace("MANAGER ", "MANAGER2 "), encoding="utf-8"
        )
        self.publish("two")
        res = self.run_get(FAKE_ACTIVE="1")
        self.assertIn("MANAGER2 head=", res.stdout)
        self.assertEqual((install / "VERSION").read_text(encoding="utf-8").strip(), "one")

    def test_running_panel_keeps_installed_manager_when_fetch_fails(self) -> None:
        old = self.publish("one")
        self.clone_install()
        shutil.rmtree(self.origin)
        res = self.run_get(FAKE_ACTIVE="1")
        self.assertIn(f"MANAGER head={old}", res.stdout)

    def test_stopped_panel_is_brought_to_branch_tip(self) -> None:
        self.publish("one")
        install = self.clone_install()
        tip = self.publish("two")
        self.run_get()
        self.assertEqual(_git(install, "rev-parse", "HEAD"), tip)

    def test_forced_channel_sync_keeps_runtime_files_and_leaves_no_temp_copy(self) -> None:
        self.publish("one")
        install = self.clone_install()
        (install / ".env").write_text('BOT_TOKEN="secret"\n', encoding="utf-8")
        (install / "data").mkdir()
        (install / "data" / "db.txt").write_text("rows", encoding="utf-8")
        tip = self.publish("two")
        self.run_get(PGCLOCK_CHANNEL="main")
        self.assertEqual(_git(install, "rev-parse", "HEAD"), tip)
        self.assertEqual((install / ".env").read_text(encoding="utf-8"), 'BOT_TOKEN="secret"\n')
        self.assertEqual((install / "data" / "db.txt").read_text(encoding="utf-8"), "rows")
        self.assertEqual(list(self.tmpdir.glob("pgclock-runtime.*")), [])

    def test_pinned_tag_on_fresh_server_runs_manager_from_tag(self) -> None:
        tagged = self.publish("one")
        self.tag("v1.0.0")
        self.publish("two")
        res = self.run_get(PGCLOCK_REF="v1.0.0")
        self.assertIn(f"MANAGER head={tagged} ref=v1.0.0", res.stdout)


if __name__ == "__main__":
    unittest.main()
