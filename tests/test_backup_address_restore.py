"""After a restore the panel announces only an address this server can really serve."""

from __future__ import annotations

import json
from pathlib import Path

from app.services import backup_env, backup_restore

BACKUP_ENV = 'BOT_TOKEN=111:old\nPUBLIC_BASE_URL=https://panel.example.com\nWEBHOOK_URL=https://panel.example.com/tg\n'
CURRENT_ENV = 'BOT_TOKEN=222:new\nPUBLIC_BASE_URL=http://203.0.113.9:9000\n'


def _extract(tmp_path: Path, *, cert_domain: str | None, env: str = BACKUP_ENV) -> Path:
    root = tmp_path / "extract"
    (root / "env").mkdir(parents=True)
    (root / "env" / ".env").write_text(env, encoding="utf-8")
    if cert_domain is not None:
        certs = root / "data" / "certs"
        certs.mkdir(parents=True)
        (certs / "fullchain.pem").write_text("cert", encoding="utf-8")
        (certs / "privkey.pem").write_text("key", encoding="utf-8")
        (certs / "meta.json").write_text(json.dumps({"domain": cert_domain}), encoding="utf-8")
    return root


def _request(restore_env: bool = True) -> backup_restore.RestoreRequest:
    return backup_restore.RestoreRequest(zip_path=Path("x.zip"), manifest={}, restore_env=restore_env, actor="t")


def test_the_backup_domain_follows_when_its_certificate_comes_along(tmp_path):
    root = _extract(tmp_path, cert_domain="panel.example.com")
    text, restored, _adopted = backup_restore._env_after_restore(root, _request(), CURRENT_ENV)
    assert restored
    assert backup_env.env_value(text, "PUBLIC_BASE_URL") == "https://panel.example.com"
    assert backup_env.env_value(text, "WEBHOOK_URL") == "https://panel.example.com/tg"
    assert backup_restore.address_warnings(root, _request(), CURRENT_ENV) == []


def test_a_domain_without_its_certificate_keeps_this_servers_address_and_drops_the_old_webhook(tmp_path):
    root = _extract(tmp_path, cert_domain=None)
    text, _restored, _adopted = backup_restore._env_after_restore(root, _request(), CURRENT_ENV)
    assert backup_env.env_value(text, "PUBLIC_BASE_URL") == "http://203.0.113.9:9000"
    assert backup_env.env_value(text, "WEBHOOK_URL") is None
    assert backup_env.env_value(text, "BOT_TOKEN") == "111:old"
    warnings = backup_restore.address_warnings(root, _request(), CURRENT_ENV)
    assert len(warnings) == 1 and "panel.example.com" in warnings[0]


def test_a_certificate_for_another_domain_does_not_carry_the_address(tmp_path):
    root = _extract(tmp_path, cert_domain="other.example.com")
    text, _restored, _adopted = backup_restore._env_after_restore(root, _request(), CURRENT_ENV)
    assert backup_env.env_value(text, "PUBLIC_BASE_URL") == "http://203.0.113.9:9000"


def test_the_old_servers_ip_address_never_follows(tmp_path):
    root = _extract(tmp_path, cert_domain="panel.example.com", env="PUBLIC_BASE_URL=http://198.51.100.4:9000\n")
    text, _restored, _adopted = backup_restore._env_after_restore(root, _request(), CURRENT_ENV)
    assert backup_env.env_value(text, "PUBLIC_BASE_URL") == "http://203.0.113.9:9000"


def test_nothing_is_said_when_env_is_not_restored(tmp_path):
    root = _extract(tmp_path, cert_domain=None)
    assert backup_restore.address_warnings(root, _request(restore_env=False), CURRENT_ENV) == []
