"""The report shown before a restore: what will happen here, without changing anything."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from app.services import backup as backup_mod
from app.services import restore_preflight as pre
from app.services.backup_restore import BackupRestoreRefused
from tests.test_backup_postgres_restore import (  # noqa: F401 - pytest fixture, used by name
    pg_install,
    pg_url,
)

SERVER_IP = "203.0.113.9"


def _server_ip() -> str:
    return SERVER_IP


def _titles(report: pre.Preflight, level: str) -> list[str]:
    return [check.title for check in report.checks if check.level == level]


def _backup_with_env(domain: str = "panel.example.com") -> Path:
    root = backup_mod.ROOT_DIR
    (root / ".env").write_text(
        f'DATABASE_URL="{pg_url()}"\nWEB_SECRET="server-secret-0123456789"\nPUBLIC_BASE_URL=https://{domain}\n',
        encoding="utf-8",
    )
    certs = backup_mod.DATA_DIR / "certs"
    certs.mkdir(parents=True, exist_ok=True)
    for name in ("fullchain.pem", "privkey.pem"):
        (certs / name).write_text("x", encoding="utf-8")
    with patch.object(backup_mod.get_settings(), "public_base_url", f"https://{domain}"):
        created = backup_mod.create_backup(note="move", created_by="test", include_env=True)
    return Path(created["path"])


@pytest.mark.usefixtures("pg_install")
def test_a_backup_without_env_can_be_restored_but_says_what_stays_behind():
    created = backup_mod.create_backup(note="t", created_by="test")
    report = pre.preflight(Path(created["path"]), server_ip=_server_ip)

    assert report.can_restore
    assert "این بکاپ .env ندارد" in _titles(report, pre.WARN)
    assert "ربات سرور قبلی را خاموش کنید" in _titles(report, pre.WARN)
    assert report.as_dict()["facts"]["include_env"] is False


def _panel_check(report: pre.Preflight) -> pre.Check:
    return next(check for check in report.checks if check.code == "panel_not_included")


@pytest.mark.usefixtures("pg_install")
def test_the_report_says_pasarguard_is_not_in_the_backup():
    created = backup_mod.create_backup(note="t", created_by="test")
    check = _panel_check(pre.preflight(Path(created["path"]), server_ip=_server_ip))
    assert check.level == pre.WARN
    assert "همان پاسارگاردی وصل می‌ماند" in check.detail
    assert check.params == {"panel_host": ""}


@pytest.mark.usefixtures("pg_install")
@pytest.mark.parametrize(("address", "expected"), [
    ("https://old-panel.example.com:8000/secret-path/", "پاسارگارد old-panel.example.com وصل می‌شود"),
    ("http://127.0.0.1:8000", "پاسارگارد روی همین سرور وصل می‌شود"),
    ("not an address", "همان پاسارگاردی وصل می‌ماند"),
])
def test_a_backup_with_env_names_the_panel_the_bot_will_use_but_not_its_path(address, expected):
    with patch.object(pre, "env_value", return_value=address), patch.object(pre, "_resolve", return_value=set()):
        check = _panel_check(pre.preflight(_backup_with_env(), server_ip=_server_ip))
    assert expected in check.detail
    assert "secret-path" not in check.detail + str(check.params)


@pytest.mark.usefixtures("pg_install")
def test_a_domain_that_points_here_is_confirmed():
    path = _backup_with_env()
    with patch.object(pre, "_resolve", return_value={SERVER_IP}):
        report = pre.preflight(path, server_ip=_server_ip)
    assert "دامنهٔ panel.example.com به این سرور اشاره می‌کند" in _titles(report, pre.OK)
    assert "تنظیمات و توکن ربات منتقل می‌شوند" in _titles(report, pre.OK)


@pytest.mark.usefixtures("pg_install")
def test_a_domain_that_still_points_at_the_old_server_is_a_warning_not_a_block():
    path = _backup_with_env()
    with patch.object(pre, "_resolve", return_value={"198.51.100.4"}):
        report = pre.preflight(path, server_ip=_server_ip)
    assert report.can_restore
    assert "دامنهٔ panel.example.com هنوز به این سرور اشاره نمی‌کند" in _titles(report, pre.WARN)


@pytest.mark.usefixtures("pg_install")
def test_a_backup_of_a_newer_panel_is_blocked_with_the_channel_to_update_to():
    created = backup_mod.create_backup(note="t", created_by="test")
    refused = BackupRestoreRefused("newer")
    with patch.object(pre, "ensure_backup_not_newer", side_effect=refused):
        report = pre.preflight(Path(created["path"]), server_ip=_server_ip)
    assert not report.can_restore
    assert report.update_channel in {"main", "dev"}


@pytest.mark.usefixtures("pg_install")
def test_a_missing_postgresql_client_is_announced_as_installed_automatically():
    created = backup_mod.create_backup(note="t", created_by="test")
    with patch.object(pre, "newest_restore_client", return_value=12), \
            patch.object(pre, "client_major_for", return_value=17):
        report = pre.preflight(Path(created["path"]), server_ip=_server_ip)
    assert report.can_restore
    assert "ابزار PostgreSQL خودکار نصب می‌شود" in _titles(report, pre.INFO)


def test_a_damaged_file_is_blocked_and_nothing_else_is_checked(tmp_path):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip at all, just bytes")
    report = pre.preflight(broken, server_ip=_server_ip)
    assert not report.can_restore
    assert report.facts is None
    assert len(report.checks) == 1
