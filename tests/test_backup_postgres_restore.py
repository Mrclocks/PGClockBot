"""PostgreSQL backups restore all or nothing, and refuse what this install cannot run.

Each test restores into its own throwaway PostgreSQL database, made by
tests/postgres_support.py; pg_dump and pg_restore must be installed.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services import backup as backup_mod
from app.services import backup_postgres as pg_backup
from app.services.restore_gate import open_gate
from tests.postgres_support import scoped_database_url


def pg_url() -> str:
    """This test's own empty PostgreSQL database (tests/postgres_support.py)."""
    return scoped_database_url(tables=False)


def _sync_engine():
    from sqlalchemy import create_engine

    from app.db.engine_url import to_sync_url

    return create_engine(to_sync_url(pg_url()))


def _scalar(sql: str):
    from sqlalchemy import text

    engine = _sync_engine()
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    finally:
        engine.dispose()


def _execute(*statements: str) -> None:
    from sqlalchemy import text

    engine = _sync_engine()
    try:
        with engine.begin() as conn:
            for sql in statements:
                conn.execute(text(sql))
    finally:
        engine.dispose()


@pytest.fixture
def pg_install(tmp_path, monkeypatch):
    """A fresh schema at head plus isolated data/backup directories."""
    from app.db.alembic_runner import upgrade_head
    import app.config as config

    url = pg_url()
    monkeypatch.setenv("DATABASE_URL", url)
    config.get_settings.cache_clear()
    upgrade_head(url)
    data_dir = tmp_path / "data"
    (data_dir / "backups").mkdir(parents=True)
    (tmp_path / ".env").write_text(f'DATABASE_URL="{url}"\n', encoding="utf-8")
    monkeypatch.setattr(backup_mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(backup_mod, "DATA_DIR", data_dir)
    monkeypatch.setattr(backup_mod, "BACKUP_DIR", data_dir / "backups")
    monkeypatch.setattr(backup_mod, "RESTORE_STATUS_FILE", data_dir / "backup_restore.json")
    monkeypatch.setattr(backup_mod, "RESTORE_NOTICE_FILE", data_dir / "backup_restore_notice.json")
    _execute("INSERT INTO settings (key, value) VALUES ('backup_probe', 'snapshot')")
    yield data_dir
    open_gate()
    config.get_settings.cache_clear()


def _probe() -> str | None:
    return _scalar("SELECT value FROM settings WHERE key = 'backup_probe'")


def _restore(path: Path, **kwargs):
    return backup_mod.restore_backup(path, restore_env=False, restart=False, actor="test", **kwargs)


def test_restore_brings_back_the_snapshot_and_records_the_schema(pg_install):
    created = backup_mod.create_backup(note="t", created_by="test")
    manifest = backup_mod.read_manifest(Path(created["path"]))
    assert manifest["alembic_revision"] == _scalar("SELECT version_num FROM alembic_version")
    # The dump is named by its place inside the archive, never by a path on this server.
    with zipfile.ZipFile(created["path"]) as archive:
        assert manifest["db_path"] in archive.namelist()
    assert not Path(manifest["db_path"]).is_absolute()
    _execute("UPDATE settings SET value = 'changed' WHERE key = 'backup_probe'")

    result = _restore(Path(created["path"]), safety_backup=True)

    assert result["ok"] is True, result
    assert _probe() == "snapshot"
    assert result["safety_id"]
    assert backup_mod.read_restore_status()["state"] == "done"


def test_failing_restore_leaves_the_database_unchanged(pg_install):
    created = backup_mod.create_backup(note="t", created_by="test")
    # Row counts that do not match the dump make the restore transaction fail at its last step.
    tampered = _with_manifest(Path(created["path"]), table_rows={"settings": 999_999})
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    result = _restore(tampered, safety_backup=False)

    assert result["ok"] is False
    assert result["error"] == pg_backup.VERIFY_MESSAGE
    assert _probe() == "live"
    assert _scalar("SELECT count(*) FROM settings") >= 1
    status = backup_mod.read_restore_status()
    assert status["state"] == "error"
    assert "pg_restore" not in status["message"]


def test_live_objects_missing_from_the_backup_do_not_block_the_restore(pg_install):
    created = backup_mod.create_backup(note="t", created_by="test")
    # What a newer migration adds after the backup: a view and a table referencing backed-up tables.
    _execute(
        "UPDATE settings SET value = 'live' WHERE key = 'backup_probe'",
        "CREATE VIEW settings_probe AS SELECT key FROM settings",
        "CREATE TABLE later_feature (id serial PRIMARY KEY, setting_key varchar REFERENCES settings(key))",
        "INSERT INTO later_feature (setting_key) VALUES ('backup_probe')",
    )

    result = _restore(Path(created["path"]), safety_backup=False)

    assert result["ok"] is True, result
    assert _probe() == "snapshot"
    assert _scalar("SELECT to_regclass('public.later_feature')") is None
    assert _scalar("SELECT to_regclass('public.settings_probe')") is None


def test_unreadable_dump_is_refused_before_any_change(pg_install):
    created = backup_mod.create_backup(note="t", created_by="test")
    broken = _with_replaced_dump(Path(created["path"]), os.urandom(4096))
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    before = {p.name for p in backup_mod.BACKUP_DIR.glob("*.zip")}

    result = _restore(broken, safety_backup=True)

    assert result["ok"] is False
    assert result["error"] == pg_backup.UNREADABLE_MESSAGE
    assert _probe() == "live"
    assert {p.name for p in backup_mod.BACKUP_DIR.glob("*.zip")} == before, "no safety backup for a bad archive"


def test_session_left_open_on_a_table_does_not_block_the_restore(pg_install):
    from sqlalchemy import text

    created = backup_mod.create_backup(note="t", created_by="test")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")
    engine = _sync_engine()
    holder = engine.connect()
    holder.begin()
    holder.execute(text("SELECT * FROM settings LIMIT 1"))
    try:
        with patch.object(pg_backup, "RESTORE_BASE_TIMEOUT_SEC", 60):
            result = _restore(Path(created["path"]), safety_backup=False)
    finally:
        holder.invalidate()
        engine.dispose()

    assert result["ok"] is True, result
    assert _probe() == "snapshot"


def test_backup_from_a_newer_schema_is_refused(pg_install):
    created = backup_mod.create_backup(note="t", created_by="test")
    newer = _with_manifest(Path(created["path"]), alembic_revision="9999_from_the_future", app_version="99.0.0")
    _execute("UPDATE settings SET value = 'live' WHERE key = 'backup_probe'")

    result = _restore(newer, safety_backup=True)

    assert result["ok"] is False
    assert "99.0.0" in result["error"]
    assert _probe() == "live"


def _with_replaced_dump(path: Path, payload: bytes) -> Path:
    import hashlib
    import json
    import zipfile

    out = path.with_name(path.stem + "-broken.zip")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        manifest = json.loads(src.read(backup_mod.MANIFEST_NAME))
        for entry in manifest["files"]:
            if entry["path"] == backup_mod.POSTGRES_DUMP_MEMBER:
                entry["sha256"] = hashlib.sha256(payload).hexdigest()
        for item in src.infolist():
            if item.filename == backup_mod.MANIFEST_NAME:
                dst.writestr(item, json.dumps(manifest))
            elif item.filename == backup_mod.POSTGRES_DUMP_MEMBER:
                dst.writestr(item, payload)
            else:
                dst.writestr(item, src.read(item))
    return out


def _with_manifest(path: Path, **changes) -> Path:
    import json
    import zipfile

    out = path.with_name(path.stem + "-edited.zip")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        manifest = json.loads(src.read(backup_mod.MANIFEST_NAME))
        manifest.update(changes)
        for item in src.infolist():
            data = json.dumps(manifest).encode() if item.filename == backup_mod.MANIFEST_NAME else src.read(item)
            dst.writestr(item, data)
    return out


class TestVersionGuard:
    def test_known_revision_is_accepted(self):
        from app.db.alembic_runner import heads

        backup_mod.ensure_backup_not_newer({"alembic_revision": heads()[0], "app_version": "0.0.1"})

    def test_unknown_revision_is_refused(self):
        with pytest.raises(backup_mod.BackupRestoreRefused):
            backup_mod.ensure_backup_not_newer({"alembic_revision": "9999_unknown", "app_version": "1.0"})

    def test_old_archive_without_revision_uses_the_app_version(self):
        backup_mod.ensure_backup_not_newer({"app_version": "0.0.1"})
        with pytest.raises(backup_mod.BackupRestoreRefused):
            backup_mod.ensure_backup_not_newer({"app_version": "999.0.0"})

    def test_archive_without_any_version_is_allowed(self):
        backup_mod.ensure_backup_not_newer({})


class TestSafeMessages:
    def test_tool_output_maps_to_persian_causes(self):
        assert pg_backup._failure_message("pg_restore: error: unsupported version (1.16) in file header", "x") == pg_backup.VERSION_MESSAGE
        assert pg_backup._failure_message("ERROR:  canceling statement due to lock timeout", "x") == pg_backup.BUSY_MESSAGE
        assert pg_backup._failure_message("could not connect to 10.0.0.5", "default") == "default"
        assert pg_backup._failure_message("input file does not appear to be a valid archive", "x") == "x"

    def test_unexpected_errors_never_reach_the_admin(self):
        assert backup_mod._restore_error_text(OSError("/srv/pgclock/data: denied")) == backup_mod.RESTORE_FAILED_MESSAGE
        refused = backup_mod.BackupRestoreRefused("روشن")
        assert backup_mod._restore_error_text(refused) == "روشن"

    def test_password_is_passed_by_environment_not_argv(self, monkeypatch):
        import app.config as config

        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:s3cret@db.local:6543/shop")
        config.get_settings.cache_clear()
        try:
            args, env = pg_backup._connection()
        finally:
            config.get_settings.cache_clear()
        assert "s3cret" not in " ".join(args)
        assert env["PGPASSWORD"] == "s3cret"
        assert args[args.index("--port") + 1] == "6543"
