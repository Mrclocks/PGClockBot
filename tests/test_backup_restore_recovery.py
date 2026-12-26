"""A restore finishes completely or puts everything back, also after a crash or a failed start.

Each test restores into its own throwaway PostgreSQL database (tests/postgres_support.py) with
isolated data, backup and .env paths from the shared ``pg_install`` fixture.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command

from app.db.alembic_runner import alembic_config
from app.services import backup as backup_mod
from app.services import backup_env
from app.services import backup_postgres as pg_backup
from app.services import backup_restore
from app.services import restore_files, restore_journal, restore_recovery
from app.services.restore_gate import gate_closed
from app.services.restore_review import REVIEW_FILE_NAME
from tests.test_backup_postgres_restore import (  # noqa: F401 - pytest fixture, used by name
    _execute,
    _probe,
    _scalar,
    pg_install,
    pg_url,
)


class Crash(BaseException):
    """Stands in for the process dying: no ``except Exception`` handler sees it."""


def _restore(path: Path, **kwargs):
    kwargs.setdefault("restore_env", False)
    kwargs.setdefault("restart", False)
    return backup_mod.restore_backup(path, actor="test", **kwargs)


def _journal():
    return restore_journal.load_journal(backup_mod.DATA_DIR)


def _leftovers(data_dir: Path) -> list[str]:
    return sorted(p.name for p in data_dir.iterdir() if ".restore-" in p.name and p.name != ".restore-work")


def _head() -> str:
    return _scalar("SELECT version_num FROM alembic_version")


def _upload(data_dir: Path, content: str) -> None:
    (data_dir / "uploads").mkdir(exist_ok=True)
    (data_dir / "uploads" / "logo.txt").write_text(content, encoding="utf-8")


def _upload_content(data_dir: Path) -> str | None:
    path = data_dir / "uploads" / "logo.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else None


@pytest.mark.usefixtures("pg_install")
def test_backup_of_an_older_version_restores_onto_a_newer_schema_and_is_migrated():
    head = _head()
    command.downgrade(alembic_config(pg_url()), "-3")
    older = _head()
    assert older != head
    created = backup_mod.create_backup(note="old version", created_by="test")
    command.upgrade(alembic_config(pg_url()), "head")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    result = _restore(Path(created["path"]))

    assert result["ok"] is True, result
    assert _probe() == "snapshot"
    assert _head() == head


@pytest.mark.usefixtures("pg_install")
def test_backup_records_exact_row_counts_and_the_web_secret():
    (backup_mod.ROOT_DIR / ".env").write_text(
        f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="server-secret-0123456789"\n', encoding="utf-8",
    )
    created = backup_mod.create_backup(note="t", created_by="test")
    manifest = backup_mod.read_manifest(Path(created["path"]))
    assert manifest["table_rows"]["settings"] == _scalar("SELECT count(*) FROM settings")
    with zipfile.ZipFile(created["path"]) as archive:
        assert archive.read(backup_restore.WEB_SECRET_MEMBER).decode().strip() == "server-secret-0123456789"


@pytest.mark.usefixtures("pg_install")
def test_files_are_swapped_in_and_nothing_is_left_behind():
    data_dir = backup_mod.DATA_DIR
    _upload(data_dir, "from backup")
    created = backup_mod.create_backup(note="t", created_by="test")
    _upload(data_dir, "live")
    (data_dir / "uploads" / "added-later.txt").write_text("x", encoding="utf-8")

    result = _restore(Path(created["path"]))

    assert result["ok"] is True, result
    assert _upload_content(data_dir) == "from backup"
    assert not (data_dir / "uploads" / "added-later.txt").exists()
    assert _leftovers(data_dir) == []
    assert _journal() is None
    assert not gate_closed()


@pytest.mark.usefixtures("pg_install")
def test_failed_migration_puts_database_and_files_back():
    data_dir = backup_mod.DATA_DIR
    _upload(data_dir, "from backup")
    created = backup_mod.create_backup(note="t", created_by="test")
    _upload(data_dir, "live")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with patch.object(backup_restore, "upgrade_head", side_effect=RuntimeError("migration broke")):
        result = _restore(Path(created["path"]))

    assert result["ok"] is False
    assert "به حالت قبل" in result["error"]
    assert backup_restore.MIGRATE_FAILED_MESSAGE in result["error"]
    assert _probe() == "live"
    assert _upload_content(data_dir) == "live"
    assert _journal() is None
    assert _leftovers(data_dir) == []
    assert not gate_closed()
    assert backup_mod.read_restore_status()["state"] == "error"


@pytest.mark.usefixtures("pg_install")
def test_failure_while_swapping_files_puts_everything_back():
    data_dir = backup_mod.DATA_DIR
    _upload(data_dir, "from backup")
    (data_dir / "web_admin.json").write_text('{"who": "backup"}', encoding="utf-8")
    created = backup_mod.create_backup(note="t", created_by="test")
    _upload(data_dir, "live")
    (data_dir / "web_admin.json").write_text('{"who": "live"}', encoding="utf-8")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    real_apply = restore_files.apply_swap
    calls = []

    def fail_second(swap):
        calls.append(swap)
        if len(calls) == 2:
            raise OSError("disk went away")
        real_apply(swap)

    with patch.object(backup_restore, "apply_swap", side_effect=fail_second):
        result = _restore(Path(created["path"]))

    assert result["ok"] is False
    assert _probe() == "live"
    assert _upload_content(data_dir) == "live"
    assert (data_dir / "web_admin.json").read_text(encoding="utf-8") == '{"who": "live"}'
    assert _leftovers(data_dir) == []


@pytest.mark.usefixtures("pg_install")
def test_a_rollback_that_fails_is_finished_by_the_next_start():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with (
        patch.object(backup_restore, "upgrade_head", side_effect=RuntimeError("migration broke")),
        patch.object(backup_restore, "roll_back", side_effect=OSError("rollback broke")),
        patch.object(backup_mod, "_schedule_rollback_retry") as retry,
    ):
        result = _restore(Path(created["path"]))

    assert result["ok"] is False
    retry.assert_called_once()
    assert _journal().phase == restore_journal.PHASE_ROLLBACK_FAILED
    assert _probe() == "snapshot"
    assert backup_mod.start_restore_async(Path(created["path"]))["ok"] is False

    assert restore_recovery.recover_interrupted_restore() is False
    assert _probe() == "live"
    assert _journal() is None
    assert backup_mod.read_restore_status()["state"] == "error"


@pytest.mark.usefixtures("pg_install")
def test_a_crash_while_applying_is_rolled_back_on_the_next_start():
    data_dir = backup_mod.DATA_DIR
    _upload(data_dir, "from backup")
    created = backup_mod.create_backup(note="t", created_by="test")
    _upload(data_dir, "live")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with patch.object(backup_restore, "_apply", side_effect=Crash()), pytest.raises(Crash):
        _restore(Path(created["path"]))
    assert _journal().phase == restore_journal.PHASE_APPLYING
    assert _probe() == "snapshot"

    assert restore_recovery.recover_interrupted_restore() is False
    assert _probe() == "live"
    assert _upload_content(data_dir) == "live"
    assert _journal() is None


@pytest.mark.usefixtures("pg_install")
def test_a_crash_before_anything_changed_is_discarded_on_the_next_start():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with patch.object(backup_restore, "_replace_database", side_effect=Crash()), pytest.raises(Crash):
        _restore(Path(created["path"]))
    assert _journal().phase == restore_journal.PHASE_PREPARED

    assert restore_recovery.recover_interrupted_restore() is False
    assert _probe() == "live"
    assert _journal() is None
    work = backup_restore.work_root(backup_mod.DATA_DIR)
    assert not work.exists() or not any(work.iterdir())


@pytest.mark.usefixtures("pg_install")
def test_restored_data_the_service_cannot_start_on_is_rolled_back():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with patch("app.services.service_control.schedule_panel_restart", return_value=True):
        result = _restore(Path(created["path"]), restart=True)
    assert result["ok"] is True, result
    assert _journal().phase == restore_journal.PHASE_COMMITTED
    assert _probe() == "snapshot"

    # Each start that never reaches confirm_restore_boot counts; past the limit the restore is undone.
    for _ in range(restore_journal.MAX_BOOT_ATTEMPTS):
        assert restore_recovery.recover_interrupted_restore() is False
        assert _probe() == "snapshot"
    restore_recovery.recover_interrupted_restore()

    assert _probe() == "live"
    assert _journal() is None
    assert backup_mod.read_restore_status()["message"] == restore_recovery.BOOT_FAILED_ROLLED_BACK_MESSAGE


@pytest.mark.usefixtures("pg_install")
def test_a_successful_start_confirms_the_restore():
    data_dir = backup_mod.DATA_DIR
    _upload(data_dir, "from backup")
    created = backup_mod.create_backup(note="t", created_by="test")
    _upload(data_dir, "live")

    with patch("app.services.service_control.schedule_panel_restart", return_value=True):
        assert _restore(Path(created["path"]), restart=True)["ok"] is True
    assert _leftovers(data_dir), "the previous files are kept until the restored service starts"

    assert restore_recovery.recover_interrupted_restore() is False
    restore_recovery.confirm_restore_boot()

    assert _journal() is None
    assert _leftovers(data_dir) == []
    assert _upload_content(data_dir) == "from backup"


@pytest.mark.usefixtures("pg_install")
def test_a_lost_lock_race_is_retried():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    real_apply = pg_backup._apply_dump
    attempts = []

    def deadlock_once(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise pg_backup._TransientRestoreError(pg_backup.BUSY_MESSAGE)
        return real_apply(*args, **kwargs)

    with (
        patch.object(pg_backup, "_apply_dump", side_effect=deadlock_once),
        patch.object(pg_backup, "TRANSIENT_RETRY_DELAYS_SEC", (0, 0, 0)),
    ):
        result = _restore(Path(created["path"]))

    assert result["ok"] is True, result
    assert len(attempts) == 2
    assert _probe() == "snapshot"


@pytest.mark.usefixtures("pg_install")
def test_restore_waits_for_no_stuck_session_and_gives_up_cleanly():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    with (
        patch.object(pg_backup, "_apply_dump", side_effect=pg_backup._TransientRestoreError(pg_backup.BUSY_MESSAGE)),
        patch.object(pg_backup, "TRANSIENT_RETRY_DELAYS_SEC", (0, 0, 0)),
    ):
        result = _restore(Path(created["path"]))

    assert result["ok"] is False
    assert result["error"] == pg_backup.BUSY_MESSAGE
    assert _probe() == "live"
    assert _journal() is None
    assert not gate_closed()


@pytest.mark.usefixtures("pg_install")
def test_the_gate_is_closed_while_the_database_is_replaced():
    created = backup_mod.create_backup(note="t", created_by="test")
    seen = []
    real_restore = backup_restore.restore_database

    def watch(*args, **kwargs):
        seen.append(gate_closed())
        return real_restore(*args, **kwargs)

    with patch.object(backup_restore, "restore_database", side_effect=watch):
        assert _restore(Path(created["path"]))["ok"] is True
    assert seen == [True]
    assert not gate_closed()


@pytest.mark.usefixtures("pg_install")
def test_too_little_disk_space_is_refused_before_anything_changes():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    full = type("Usage", (), {"free": 1024})()

    with patch.object(backup_restore.shutil, "disk_usage", return_value=full):
        result = _restore(Path(created["path"]))

    assert result["ok"] is False
    assert "فضای خالی دیسک" in result["error"]
    assert _probe() == "live"
    assert _journal() is None


@pytest.mark.usefixtures("pg_install")
def test_old_safety_backups_are_removed_to_make_room_but_admin_backups_are_kept():
    own = backup_mod.create_backup(note="mine", created_by="test")
    safeties = [backup_mod.create_backup(note=f"s{i}", created_by="safety:test") for i in range(3)]
    usage = iter([type("U", (), {"free": 1})(), type("U", (), {"free": 10**15})()])

    with patch.object(backup_restore.shutil, "disk_usage", side_effect=lambda _p: next(usage)):
        backup_restore.ensure_disk_space(
            backup_restore.RestoreRequest(zip_path=Path(own["path"]), manifest={}, restore_env=False, actor="t"),
            backup_mod._restore_paths(),
        )

    remaining = {p.name for p in backup_mod.BACKUP_DIR.glob("*.zip")}
    assert Path(own["path"]).name in remaining
    assert sum(Path(s["path"]).name in remaining for s in safeties) == 1


@pytest.mark.usefixtures("pg_install")
def test_a_restore_on_a_new_server_adopts_the_backup_web_secret():
    env = backup_mod.ROOT_DIR / ".env"
    env.write_text(f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="old-server-secret-123"\n', encoding="utf-8")
    created = backup_mod.create_backup(note="t", created_by="test")
    env.write_text(f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="new-server-secret-456"\n', encoding="utf-8")

    with patch.object(backup_restore, "stored_secrets_readable", side_effect=lambda _url, s: s == "old-server-secret-123"):
        result = _restore(Path(created["path"]))

    assert result["ok"] is True, result
    assert result["web_secret_adopted"] is True
    assert backup_env.env_value(env.read_text(encoding="utf-8"), "WEB_SECRET") == "old-server-secret-123"
    assert backup_env.env_value(env.read_text(encoding="utf-8"), "DATABASE_URL") == pg_url()
    assert result["warnings"] == []


@pytest.mark.usefixtures("pg_install")
def test_the_web_secret_is_kept_when_stored_secrets_already_open_with_it():
    env = backup_mod.ROOT_DIR / ".env"
    env.write_text(f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="old-server-secret-123"\n', encoding="utf-8")
    created = backup_mod.create_backup(note="t", created_by="test")
    env.write_text(f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="new-server-secret-456"\n', encoding="utf-8")

    with patch.object(backup_restore, "stored_secrets_readable", return_value=True):
        result = _restore(Path(created["path"]))

    assert result["web_secret_adopted"] is False
    assert backup_env.env_value(env.read_text(encoding="utf-8"), "WEB_SECRET") == "new-server-secret-456"


@pytest.mark.usefixtures("pg_install")
def test_a_malformed_web_secret_in_an_archive_is_never_written_to_env(tmp_path):
    extract = tmp_path / "x"
    (extract / "secrets").mkdir(parents=True)
    (extract / backup_restore.WEB_SECRET_MEMBER).write_text('abc"\nBOT_TOKEN=evil-0123456789', encoding="utf-8")
    assert backup_restore._backup_web_secret(extract) is None


@pytest.mark.usefixtures("pg_install")
def test_a_second_restore_is_refused_while_another_process_holds_the_journal():
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    other = restore_journal.RestoreJournal(
        restore_id="other", phase=restore_journal.PHASE_PREPARED, work_dir=str(backup_mod.DATA_DIR / "x"),
        source="", actor="cli", started_at="",
    )
    assert restore_journal.claim_journal(backup_mod.DATA_DIR, other) is True
    assert restore_journal.claim_journal(backup_mod.DATA_DIR, other) is False

    paths = backup_mod._restore_paths()
    request = backup_restore.RestoreRequest(
        zip_path=Path(created["path"]), manifest=backup_mod.read_manifest(Path(created["path"])),
        restore_env=False, actor="web",
    )
    with pytest.raises(backup_restore.BackupRestoreRefused):
        backup_restore.run_restore(request, paths, report=lambda *_a, **_k: None, safety_backup=None)

    assert _probe() == "live"
    assert _journal().restore_id == "other"


@pytest.mark.usefixtures("pg_install")
def test_customers_are_not_held_when_no_restart_can_be_scheduled():
    created = backup_mod.create_backup(note="t", created_by="test")

    with patch("app.services.service_control.schedule_panel_restart", return_value=False):
        result = _restore(Path(created["path"]), restart=True)

    assert result["ok"] is True
    assert result["restart_required"] is True
    assert not gate_closed()
    assert _journal().phase == restore_journal.PHASE_COMMITTED


def _cut_off_after_commit(monkeypatch, *, timed_out: bool) -> None:
    """psql finishes its work, but the panel only sees a timeout or a lost connection."""
    real_popen = pg_backup.subprocess.Popen
    done = []

    class CutOff(real_popen):
        def wait(self, timeout=None):
            code = super().wait(timeout)
            if "ON_ERROR_STOP=1" in self.args and not done:
                done.append(True)
                if timed_out:
                    raise pg_backup.subprocess.TimeoutExpired(self.args, timeout)
                self.returncode = 2
                return 2
            return code

    monkeypatch.setattr(pg_backup.subprocess, "Popen", CutOff)


@pytest.mark.usefixtures("pg_install")
@pytest.mark.parametrize("timed_out", [True, False])
def test_a_restore_cut_off_after_its_commit_is_recognised_as_done(monkeypatch, timed_out):
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    _cut_off_after_commit(monkeypatch, timed_out=timed_out)

    result = _restore(Path(created["path"]), safety_backup=False)

    assert result["ok"] is True, result
    assert _probe() == "snapshot"


@pytest.mark.usefixtures("pg_install")
def test_an_unknown_outcome_is_brought_back_to_the_safety_backup(monkeypatch):
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    _cut_off_after_commit(monkeypatch, timed_out=True)
    monkeypatch.setattr(pg_backup, "COMMIT_CHECK_SEC", 0)
    monkeypatch.setattr(pg_backup, "_transaction_state", lambda txid: None)

    result = _restore(Path(created["path"]))

    assert result["ok"] is False
    assert "به حالت قبل" in result["error"]
    assert _probe() == "live"
    assert _journal() is None


@pytest.mark.usefixtures("pg_install")
def test_an_unknown_outcome_without_a_safety_backup_never_claims_nothing_changed(monkeypatch):
    created = backup_mod.create_backup(note="t", created_by="test")
    _cut_off_after_commit(monkeypatch, timed_out=True)
    monkeypatch.setattr(pg_backup, "COMMIT_CHECK_SEC", 0)
    monkeypatch.setattr(pg_backup, "_transaction_state", lambda txid: None)

    result = _restore(Path(created["path"]), safety_backup=False)

    assert result["ok"] is False
    assert result["error"] == pg_backup.UNKNOWN_OUTCOME_MESSAGE
    assert not gate_closed()


@pytest.mark.usefixtures("pg_install")
def test_a_backup_a_restore_would_refuse_is_not_kept(monkeypatch):
    monkeypatch.setattr(backup_mod, "MAX_EXPANDED_BYTES", 10)
    with pytest.raises(pg_backup.BackupDatabaseError, match="حجم بازشده"):
        backup_mod.create_backup(note="t", created_by="test")
    assert list(backup_mod.BACKUP_DIR.iterdir()) == []


@pytest.mark.usefixtures("pg_install")
def test_a_backup_near_the_limits_says_so(monkeypatch):
    assert backup_mod.create_backup(note="t", created_by="test")["limit_warning"] == ""
    _upload(backup_mod.DATA_DIR, "x")
    for number in range(10):
        (backup_mod.DATA_DIR / "uploads" / f"{number}.txt").write_text("x", encoding="utf-8")
    members = backup_mod.create_backup(note="t", created_by="test")["file_count"]
    monkeypatch.setattr(backup_mod, "MAX_ARCHIVE_MEMBERS", members + 1)
    assert "نزدیک است" in backup_mod.create_backup(note="t", created_by="test")["limit_warning"]


@pytest.mark.usefixtures("pg_install")
def test_a_full_disk_is_refused_before_the_database_is_dumped(monkeypatch):
    usage = type("Usage", (), {"free": 1024})()
    monkeypatch.setattr(backup_mod.shutil, "disk_usage", lambda _path: usage)
    with patch.object(backup_mod, "dump_database") as dump, pytest.raises(pg_backup.BackupDatabaseError, match="فضای خالی"):
        backup_mod.create_backup(note="t", created_by="test")
    dump.assert_not_called()


@pytest.mark.usefixtures("pg_install")
def test_folders_of_killed_builds_are_cleared_but_a_running_one_is_kept():
    old, running = backup_mod.BACKUP_DIR / ".build-old", backup_mod.BACKUP_DIR / ".build-new"
    old.mkdir()
    running.mkdir()
    os.utime(old, (1_000_000, 1_000_000))
    backup_mod.create_backup(note="t", created_by="test")
    assert not old.exists()
    assert running.exists()


def _review() -> dict | None:
    path = backup_mod.DATA_DIR / REVIEW_FILE_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _add_period(ends: str) -> None:
    _execute(
        "INSERT INTO pg_admin_subscriptions (pg_username, access_status, expires_at, base_gb, base_users, extra_gb_purchased, extra_users_purchased, renew_generation) "
        f"VALUES ('shop', 'active', '{ends}', 100, 0, 0, 0, 0)"
    )


@pytest.mark.usefixtures("pg_install")
def test_a_restore_leaves_a_review_with_what_only_the_replaced_database_knew():
    _add_period("2026-01-01")
    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE pg_admin_subscriptions SET expires_at = '2026-02-01', renew_generation = 1")

    assert _restore(Path(created["path"]))["ok"] is True

    period = _review()["facts"]["periods"]["shop"]
    assert (period["renew_generation"], period["expires_at"][:10]) == (1, "2026-02-01")
    assert _scalar("SELECT renew_generation FROM pg_admin_subscriptions") == 0


@pytest.mark.usefixtures("pg_install")
def test_a_failed_restore_leaves_no_review():
    created = backup_mod.create_backup(note="t", created_by="test")
    with patch.object(backup_restore, "upgrade_head", side_effect=RuntimeError("migration broke")):
        assert _restore(Path(created["path"]))["ok"] is False
    assert _review() is None


@pytest.mark.usefixtures("pg_install")
def test_restored_data_that_cannot_start_takes_its_review_with_it():
    created = backup_mod.create_backup(note="t", created_by="test")
    assert _restore(Path(created["path"]), restart=True)["ok"] is True
    assert _review() is not None
    for _start in range(restore_journal.MAX_BOOT_ATTEMPTS):
        assert restore_recovery.recover_interrupted_restore() is False
    restore_recovery.recover_interrupted_restore()
    assert _probe() == "snapshot"
    assert _review() is None
