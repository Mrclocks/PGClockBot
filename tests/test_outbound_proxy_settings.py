"""Saving proxy addresses from the web panel, the CLI and the installer: all or nothing, never leaking a password."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.cli import proxy_cmds
from app.cli.output import CliError
from app.services import outbound_proxy
from app.services.outbound_proxy import ProxyRoute, ProxyUrlError
from app.services.outbound_proxy_settings import RouteChoice, save_route_choices, save_route_proxies

PASSWORD = 'pa"ss\\word'


class EnvFileTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env_path = Path(folder.name) / ".env"
        self.env_path.write_text('WEB_SECRET="kept"\nPANEL_PROXY_URL="http://127.0.0.1:3128"\n', encoding="utf-8")
        env_patch = patch("app.services.setup_wizard.ENV_PATH", self.env_path)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def env_text(self) -> str:
        return self.env_path.read_text(encoding="utf-8")


class SaveRouteProxiesTests(EnvFileTestCase):
    def test_a_password_with_quotes_cannot_break_the_env_file(self) -> None:
        save_route_proxies({ProxyRoute.TELEGRAM: f"socks5://user:{PASSWORD}@127.0.0.1:10808"})
        self.assertIn('TELEGRAM_PROXY_URL="socks5h://user:pa%22ss%5Cword@127.0.0.1:10808"', self.env_text())
        self.assertIn('WEB_SECRET="kept"', self.env_text())

    def test_one_bad_address_saves_nothing(self) -> None:
        before = self.env_text()
        with self.assertRaises(ProxyUrlError):
            save_route_proxies({ProxyRoute.TELEGRAM: "socks5://127.0.0.1:1080", ProxyRoute.PANEL: "ftp://x"})
        self.assertEqual(self.env_text(), before)


class SaveRouteChoicesTests(EnvFileTestCase):
    def settings(self, **values: str) -> patch:
        defaults = {"telegram_proxy_url": "", "panel_proxy_url": "", "payment_proxy_url": ""}
        defaults.update(values)
        return patch.object(outbound_proxy, "get_settings", return_value=SimpleNamespace(**defaults))

    def test_a_blank_address_keeps_the_saved_one(self) -> None:
        saved = f"socks5h://u:{PASSWORD}@127.0.0.1:1080"
        with self.settings(telegram_proxy_url=saved):
            save_route_choices({ProxyRoute.TELEGRAM: RouteChoice(enabled=True, address="")})
        self.assertIn('TELEGRAM_PROXY_URL="socks5h://u:pa%22ss%5Cword@127.0.0.1:1080"', self.env_text())

    def test_turning_a_route_off_clears_its_address(self) -> None:
        with self.settings(panel_proxy_url="http://127.0.0.1:3128"):
            save_route_choices({ProxyRoute.PANEL: RouteChoice(enabled=False, address="http://127.0.0.1:9999")})
        self.assertIn('PANEL_PROXY_URL=""', self.env_text())

    def test_turning_a_route_on_without_any_address_is_refused(self) -> None:
        with self.settings(), self.assertRaises(ProxyUrlError):
            save_route_choices({ProxyRoute.PAYMENT: RouteChoice(enabled=True, address=" ")})


class ProxyCliTests(EnvFileTestCase):
    def run_set(self, route: str, address: str) -> str:
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(address + "\n")), redirect_stdout(out), redirect_stderr(out):
            proxy_cmds.cmd_proxy_set(None, route=route)  # type: ignore[arg-type]  # context is unused
        return out.getvalue()

    def test_set_reads_the_address_from_stdin_and_prints_it_masked(self) -> None:
        printed = self.run_set("payment", "http://user:secretpass@10.0.0.5:3128")
        self.assertIn('PAYMENT_PROXY_URL="http://user:secretpass@10.0.0.5:3128"', self.env_text())
        self.assertNotIn("secretpass", printed)
        self.assertIn("http://***@10.0.0.5:3128", printed)

    def test_set_rejects_an_invalid_address_without_writing(self) -> None:
        before = self.env_text()
        with self.assertRaises(CliError) as caught:
            self.run_set("telegram", "vless://id@host:443")
        self.assertEqual(caught.exception.code, proxy_cmds.INVALID_ADDRESS_EXIT)
        self.assertEqual(self.env_text(), before)

    def test_clear_all_makes_every_route_direct(self) -> None:
        with redirect_stdout(io.StringIO()):
            proxy_cmds.cmd_proxy_clear(None, route="all")  # type: ignore[arg-type]  # context is unused
        for key in ("TELEGRAM_PROXY_URL", "PANEL_PROXY_URL", "PAYMENT_PROXY_URL"):
            self.assertIn(f'{key}=""', self.env_text())


if __name__ == "__main__":
    unittest.main()
