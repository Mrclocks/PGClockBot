"""The «پروکسی خروجی» page: owner only, never shows a proxy password, saves all routes or none, then restarts."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.services import outbound_proxy
from app.services.setup_wizard import ensure_web_secret
from tests.test_update_owner_only import (
    OWNER_SESSION,
    PG_STAFF_SESSION,
    PRINCIPAL_SESSION,
    SHOP_SESSION,
    RoutesHarness,
)

PAGE = "/settings/proxy"
PROXY_PASSWORD = "Sup3r-Secret-Proxy"
SAVED = {
    "telegram_proxy_url": f"socks5h://user:{PROXY_PASSWORD}@127.0.0.1:10808",
    "panel_proxy_url": "",
    "payment_proxy_url": "",
}


class ProxyPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env_path = Path(folder.name) / ".env"
        # The session cookies are signed with the current secret, so the stand-in .env keeps it.
        self.env_path.write_text(f'WEB_SECRET="{ensure_web_secret()}"\n', encoding="utf-8")
        self.restart = AsyncMock()
        for target, value in (
            ("app.services.setup_wizard.ENV_PATH", self.env_path),
            ("app.api.proxy_pages.request_panel_restart", self.restart),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        settings = patch.object(outbound_proxy, "get_settings", return_value=SimpleNamespace(**SAVED))
        settings.start()
        self.addCleanup(settings.stop)

    async def post(self, session: dict, fields: dict[str, str], *, csrf: str = "token") -> httpx.Response:
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        return await self.client.post(
            PAGE, data={"csrf_token": csrf, **fields}, headers={"cookie": cookie, "origin": "http://panel.test"}
        )

    def env_text(self) -> str:
        return self.env_path.read_text(encoding="utf-8")

    async def test_the_owner_sees_every_route_with_the_password_hidden(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", PAGE)
        self.assertEqual(response.status_code, 200)
        self.assertIn("socks5://***@127.0.0.1:10808", response.text)
        self.assertIn("درگاه‌های پرداخت", response.text)
        self.assertNotIn(PROXY_PASSWORD, response.text)

    async def test_a_failing_route_is_shown_as_an_error(self) -> None:
        health = outbound_proxy._health[outbound_proxy.ProxyRoute.TELEGRAM]
        self.addCleanup(setattr, health, "last_error_at", health.last_error_at)
        self.addCleanup(setattr, health, "last_ok_at", health.last_ok_at)
        health.last_ok_at = None
        outbound_proxy.record_failure(outbound_proxy.ProxyRoute.TELEGRAM, OSError(PROXY_PASSWORD))
        response = await self.call(OWNER_SESSION, "GET", PAGE)
        self.assertIn("اتصال ناموفق", response.text)
        self.assertNotIn(PROXY_PASSWORD, response.text)

    async def test_after_saving_the_page_shows_the_restart_progress(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", PAGE + "?restarting=oldboot")
        self.assertIn('data-restart-wait="oldboot"', response.text)
        self.assertIn('role="progressbar"', response.text)
        self.assertIn("/static/restart-wait.js", response.text)

    async def test_no_other_role_can_open_or_save_the_page(self) -> None:
        for session in (SHOP_SESSION, PRINCIPAL_SESSION, PG_STAFF_SESSION):
            page = await self.call(session, "GET", PAGE)
            saved = await self.post(session, {"payment_enabled": "1", "payment_address": "http://10.0.0.1:3128"})
            self.assertNotEqual(page.status_code, 200)
            self.assertEqual(saved.status_code, 303)
            self.assertNotEqual(saved.headers["location"].split("?")[0], PAGE)
        self.assertNotIn("PAYMENT_PROXY_URL", self.env_text())
        self.restart.assert_not_awaited()

    async def test_a_post_without_the_csrf_token_changes_nothing(self) -> None:
        response = await self.post(OWNER_SESSION, {"payment_enabled": "1", "payment_address": "http://10.0.0.1:3128"}, csrf="")
        self.assertNotEqual(response.status_code, 200)
        self.assertNotIn("PAYMENT_PROXY_URL", self.env_text())
        self.restart.assert_not_awaited()

    async def test_saving_keeps_the_hidden_address_and_restarts(self) -> None:
        response = await self.post(OWNER_SESSION, {
            "telegram_enabled": "1", "telegram_address": "",
            "payment_enabled": "1", "payment_address": "http://10.0.0.1:3128",
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("restarting=", response.headers["location"])
        env = self.env_text()
        self.assertIn(f'TELEGRAM_PROXY_URL="socks5h://user:{PROXY_PASSWORD}@127.0.0.1:10808"', env)
        self.assertIn('PANEL_PROXY_URL=""', env)
        self.assertIn('PAYMENT_PROXY_URL="http://10.0.0.1:3128"', env)
        self.restart.assert_awaited_once()

    async def test_an_invalid_address_saves_nothing_and_says_why(self) -> None:
        response = await self.post(OWNER_SESSION, {
            "panel_enabled": "1", "panel_address": "http://127.0.0.1:3128",
            "payment_enabled": "1", "payment_address": '"><script>alert(1)</script>',
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("err=", response.headers["location"])
        self.assertNotIn("PANEL_PROXY_URL", self.env_text())
        self.restart.assert_not_awaited()
        page = await self.client.get(response.headers["location"], headers={
            "cookie": f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token",
        })
        self.assertNotIn("<script>alert(1)</script>", page.text)

    async def test_a_blocked_restart_still_reports_the_saved_settings(self) -> None:
        self.restart.side_effect = ValueError("آپدیت پنل در جریان است")
        response = await self.post(OWNER_SESSION, {"panel_enabled": "1", "panel_address": "http://127.0.0.1:3128"})
        self.assertIn("err=", response.headers["location"])
        self.assertIn('PANEL_PROXY_URL="http://127.0.0.1:3128"', self.env_text())
