"""A full backup carries every data folder the panel needs on a new server, and secrets only with .env."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.services import backup as backup_mod
from tests.test_backup_postgres_restore import (  # noqa: F401 - pytest fixture, used by name
    pg_install,
    pg_url,
)

DATA_FILES = {
    "guide_media/v2rayng.mp4": "guide",
    "broadcast_media/post.jpg": "broadcast",
    "pwa/icon.png": "icon",
    "private/tickets/7/receipt.pdf": "ticket file",
    "uploads/logo.txt": "logo",
}
SECRET_FILES = {
    "certs/fullchain.pem": "cert",
    "certs/privkey.pem": "key",
    "certs/meta.json": "{}",
    "webhook_secret.token": "hook-secret",
}


def _write(data_dir: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = data_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _members(path: str) -> set[str]:
    with zipfile.ZipFile(path) as archive:
        return set(archive.namelist())


def _with_env() -> None:
    (backup_mod.ROOT_DIR / ".env").write_text(
        f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="server-secret-0123456789"\n', encoding="utf-8",
    )


@pytest.mark.usefixtures("pg_install")
def test_every_data_folder_is_in_the_backup_but_not_the_photo_cache():
    data_dir = backup_mod.DATA_DIR
    _write(data_dir, DATA_FILES)
    _write(data_dir, {"user_photos/1/2.jpg": "cached"})

    members = _members(backup_mod.create_backup(note="t", created_by="test")["path"])

    assert {f"data/{rel}" for rel in DATA_FILES} <= members
    assert not any(name.startswith("data/user_photos/") for name in members)


@pytest.mark.usefixtures("pg_install")
def test_certificates_and_the_webhook_key_stay_out_of_a_backup_without_env():
    data_dir = backup_mod.DATA_DIR
    _with_env()
    _write(data_dir, SECRET_FILES)

    members = _members(backup_mod.create_backup(note="t", created_by="test")["path"])

    assert not any(name.startswith("data/certs/") for name in members)
    assert "data/webhook_secret.token" not in members


@pytest.mark.usefixtures("pg_install")
def test_a_backup_with_env_moves_certificates_and_every_folder_to_a_new_server():
    data_dir = backup_mod.DATA_DIR
    _with_env()
    _write(data_dir, DATA_FILES)
    _write(data_dir, SECRET_FILES)
    _write(data_dir, {"certs/progress.json": "{\"pct\": 40}"})
    created = backup_mod.create_backup(note="t", created_by="test", include_env=True)
    assert "data/certs/progress.json" not in _members(created["path"])

    for rel in [*DATA_FILES, *SECRET_FILES]:
        (data_dir / rel).unlink()
    (data_dir / "certs" / "progress.json").unlink()

    result = backup_mod.restore_backup(Path(created["path"]), actor="test", restore_env=False, restart=False)

    assert result["ok"] is True, result
    for rel, content in {**DATA_FILES, **SECRET_FILES}.items():
        assert (data_dir / rel).read_text(encoding="utf-8") == content, rel


@pytest.mark.usefixtures("pg_install")
def test_an_older_backup_without_the_new_folders_keeps_the_ones_on_this_server():
    data_dir = backup_mod.DATA_DIR
    created = backup_mod.create_backup(note="t", created_by="test")
    _write(data_dir, {"guide_media/kept.mp4": "kept"})

    result = backup_mod.restore_backup(Path(created["path"]), actor="test", restore_env=False, restart=False)

    assert result["ok"] is True, result
    assert (data_dir / "guide_media" / "kept.mp4").read_text(encoding="utf-8") == "kept"


@pytest.mark.usefixtures("pg_install")
def test_the_backup_records_which_postgresql_wrote_it():
    created = backup_mod.create_backup(note="t", created_by="test")
    manifest = backup_mod.read_manifest(Path(created["path"]))
    assert isinstance(manifest["pg_dump_major"], int) and manifest["pg_dump_major"] >= 12
    assert isinstance(manifest["pg_server_major"], int) and manifest["pg_server_major"] >= 12
    assert manifest["app_channel"] in {"main", "dev"}
