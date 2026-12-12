"""The panel certificate's paths live in .env, and existing installs get them once."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import Settings
from app.services import setup_wizard, ssl_certs

DOMAIN = "panel.example.com"


class _EnvSettings:
    """``get_settings`` reading a throwaway .env, with the cache hook the services call."""

    def __init__(self, env_path: Path) -> None:
        self.env_path = env_path

    def __call__(self) -> Settings:
        return Settings(_env_file=str(self.env_path))  # type: ignore[call-arg]

    def cache_clear(self) -> None:
        """Nothing is cached: every call reads the file again."""


class EnvPathCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cert_dir = self.root / "data" / "certs"
        self.cert_dir.mkdir(parents=True)
        self.env_path = self.root / ".env"
        self.env_path.write_text('WEB_PORT="9443"\nWEB_SECRET="' + "a" * 64 + '"\n', encoding="utf-8")
        fake_settings = _EnvSettings(self.env_path)
        patches = [
            patch.object(ssl_certs, "CERT_DIR", self.cert_dir),
            patch.object(ssl_certs, "META_PATH", self.cert_dir / "meta.json"),
            patch.object(ssl_certs, "PROGRESS_PATH", self.cert_dir / "progress.json"),
            patch.object(ssl_certs, "WEBROOT_DIR", self.cert_dir / "www"),
            patch.object(ssl_certs, "LIVE_CERT", self.cert_dir / "fullchain.pem"),
            patch.object(ssl_certs, "LIVE_KEY", self.cert_dir / "privkey.pem"),
            patch.object(ssl_certs, "get_settings", fake_settings),
            patch.object(setup_wizard, "get_settings", fake_settings),
            patch.object(setup_wizard, "ENV_PATH", self.env_path),
            patch.object(setup_wizard, "default_http_panel_url", return_value="http://203.0.113.5:9443"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def live_copy(self) -> None:
        (self.cert_dir / "fullchain.pem").write_text("cert", encoding="utf-8")
        (self.cert_dir / "privkey.pem").write_text("key", encoding="utf-8")

    def env(self) -> dict[str, str]:
        values = {}
        for line in self.env_path.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            values[key] = value.strip('"')
        return values


class EnableDisableTests(EnvPathCase):
    def test_turning_https_on_writes_the_certificate_paths_and_domain_to_env(self) -> None:
        self.live_copy()
        ssl_certs.write_meta({"domain": DOMAIN, "mode": "letsencrypt"})
        result = ssl_certs.enable_https(restart=False)
        self.assertTrue(result["ok"])
        env = self.env()
        self.assertEqual(env["SSL_CERTFILE"], str((self.cert_dir / "fullchain.pem").resolve()))
        self.assertEqual(env["SSL_KEYFILE"], str((self.cert_dir / "privkey.pem").resolve()))
        self.assertEqual(env["SSL_DOMAIN"], DOMAIN)
        self.assertEqual(env["PUBLIC_BASE_URL"], f"https://{DOMAIN}:9443")
        self.assertEqual(ssl_certs.cert_paths_source(), ssl_certs.ENV_SOURCE)

    def test_turning_https_off_clears_the_certificate_keys(self) -> None:
        self.live_copy()
        ssl_certs.write_meta({"domain": DOMAIN, "mode": "letsencrypt"})
        ssl_certs.enable_https(restart=False)
        self.assertTrue(ssl_certs.disable_https(restart=False)["ok"])
        env = self.env()
        self.assertEqual((env["SSL_CERTFILE"], env["SSL_KEYFILE"], env["SSL_DOMAIN"]), ("", "", ""))
        self.assertIsNone(ssl_certs.uvicorn_ssl_kwargs())

    def test_https_cannot_be_turned_on_without_the_panel_copy(self) -> None:
        ssl_certs.write_meta({"domain": DOMAIN})
        self.assertFalse(ssl_certs.enable_https(restart=False)["ok"])
        self.assertNotIn("SSL_CERTFILE", self.env())


class StartupSyncTests(EnvPathCase):
    def test_an_install_with_only_meta_gets_the_keys_once(self) -> None:
        self.live_copy()
        ssl_certs.write_meta({"domain": DOMAIN, "ssl_enabled": True})
        self.assertTrue(ssl_certs.sync_tls_env())
        self.assertFalse(ssl_certs.sync_tls_env())
        self.assertEqual(self.env()["SSL_DOMAIN"], DOMAIN)
        kwargs = ssl_certs.uvicorn_ssl_kwargs()
        self.assertEqual(kwargs["ssl_certfile"], str((self.cert_dir / "fullchain.pem").resolve()))

    def test_a_path_left_by_a_restore_from_another_folder_is_corrected(self) -> None:
        self.live_copy()
        ssl_certs.write_meta({"domain": DOMAIN, "ssl_enabled": True})
        setup_wizard.update_env_keys({"SSL_CERTFILE": "/old/server/data/certs/fullchain.pem",
                                      "SSL_KEYFILE": "/old/server/data/certs/privkey.pem"})
        # Served from the panel's copy straight away, and .env is rewritten at the next start.
        self.assertEqual(ssl_certs.resolve_cert_paths()[0], self.cert_dir / "fullchain.pem")
        self.assertTrue(ssl_certs.sync_tls_env())
        self.assertEqual(self.env()["SSL_CERTFILE"], str((self.cert_dir / "fullchain.pem").resolve()))

    def test_paths_an_operator_set_that_exist_are_kept_and_served(self) -> None:
        self.live_copy()
        custom = self.root / "custom"
        custom.mkdir()
        (custom / "cert.pem").write_text("c", encoding="utf-8")
        (custom / "key.pem").write_text("k", encoding="utf-8")
        ssl_certs.write_meta({"domain": DOMAIN, "ssl_enabled": True})
        setup_wizard.update_env_keys({"SSL_CERTFILE": str(custom / "cert.pem"),
                                      "SSL_KEYFILE": str(custom / "key.pem"), "SSL_DOMAIN": DOMAIN})
        self.assertFalse(ssl_certs.sync_tls_env())
        self.assertEqual(ssl_certs.uvicorn_ssl_kwargs()["ssl_keyfile"], str((custom / "key.pem").resolve()))

    def test_a_panel_with_https_off_gets_no_keys(self) -> None:
        self.live_copy()
        ssl_certs.write_meta({"domain": DOMAIN, "ssl_enabled": False})
        self.assertFalse(ssl_certs.sync_tls_env())
        self.assertNotIn("SSL_CERTFILE", self.env())


if __name__ == "__main__":
    unittest.main()
