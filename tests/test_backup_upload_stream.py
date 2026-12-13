"""A backup uploaded through the panel is received on disk, kept privately, or deleted when invalid."""

from __future__ import annotations

import json
import stat
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.services import backup as backup_mod


def test_a_received_upload_file_is_kept_privately_without_being_read_into_memory(tmp_path: Path):
    backups = tmp_path / "backups"
    with patch.object(backup_mod, "BACKUP_DIR", backups), patch.object(
        backup_mod, "read_restore_status", return_value={"state": "idle"}
    ):
        received = backup_mod.new_upload_temp_path()
        with zipfile.ZipFile(received, "w") as archive:
            archive.writestr(backup_mod.MANIFEST_NAME, json.dumps({"magic": backup_mod.MAGIC, "files": []}))
            archive.writestr(backup_mod.POSTGRES_DUMP_MEMBER, b"PGDMP" + b"x" * 200)

        result = backup_mod.save_uploaded_backup_file(received, filename="in.zip")

        assert result["ok"] is True, result
        assert not received.exists()
        assert stat.S_IMODE(Path(result["path"]).stat().st_mode) == 0o600
        assert [p.name for p in backups.glob(".upload-*")] == []


def test_a_received_upload_that_is_not_a_backup_is_deleted(tmp_path: Path):
    backups = tmp_path / "backups"
    with patch.object(backup_mod, "BACKUP_DIR", backups), patch.object(
        backup_mod, "read_restore_status", return_value={"state": "idle"}
    ):
        received = backup_mod.new_upload_temp_path()
        received.write_bytes(b"not a zip" * 100)

        result = backup_mod.save_uploaded_backup_file(received)

        assert result["ok"] is False
        assert list(backups.iterdir()) == []
