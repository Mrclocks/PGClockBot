"""Web panel sessions and public endpoints: what a visitor can reach and which session cookies are honoured."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from itsdangerous import URLSafeTimedSerializer
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.requests import Request

from app.api import app as app_module
from app.api.login_guard import client_ip
from app.db.models import ResellerProfile
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness


class PanelSessionCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        data_dir = tempfile.TemporaryDirectory()
        self.addCleanup(data_dir.cleanup)
        self.data_dir = Path(data_dir.name)
        patcher = patch.object(app_module, "DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        await super().asyncSetUp()

    async def open_home(self, cookie: str):
        return await self.client.get("/home", headers={"cookie": f"session={cookie}"})

    def is_signed_in(self, response) -> bool:
        return response.status_code == 200


class PublicEndpointTests(PanelSessionCase):
    async def test_the_health_probe_says_only_ok(self) -> None:
        response = await self.client.get("/health")
        self.assertEqual(response.json(), {"ok": True})

    async def test_uploads_are_public_but_the_data_folder_is_not(self) -> None:
        (self.data_dir / "uploads" / "logo.txt").write_text("logo", encoding="utf-8")
        (self.data_dir / "web_admin.json").write_text('{"password": "x"}', encoding="utf-8")
        self.assertEqual((await self.client.get("/media/uploads/logo.txt")).text, "logo")
        for path in ("/media/uploads/../web_admin.json", "/media/uploads/%2e%2e/web_admin.json",
                     "/media/web_admin.json"):
            with self.subTest(path=path):
                self.assertNotIn("password", (await self.client.get(path)).text)


class SessionCookieTests(PanelSessionCase):
    async def test_a_current_owner_session_is_honoured(self) -> None:
        self.assertTrue(self.is_signed_in(await self.open_home(self.signer.dumps(OWNER_SESSION))))

    async def test_a_cookie_signed_with_a_known_default_secret_is_refused(self) -> None:
        forged = URLSafeTimedSerializer("pgclock-secret", salt="pgclock-session").dumps(OWNER_SESSION)
        self.assertFalse(self.is_signed_in(await self.open_home(forged)))

    async def test_an_expired_session_is_refused(self) -> None:
        with patch("itsdangerous.timed.time.time", return_value=time.time() - app_module.SESSION_MAX_AGE - 60):
            old = self.signer.dumps(OWNER_SESSION)
        self.assertFalse(self.is_signed_in(await self.open_home(old)))

    async def test_a_deactivated_shop_is_signed_out(self) -> None:
        cookie = self.signer.dumps(SHOP_SESSION)
        self.assertTrue(self.is_signed_in(await self.open_home(cookie)))
        async with async_sessionmaker(self.engine)() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(is_active=False))
            await session.commit()
        self.assertFalse(self.is_signed_in(await self.open_home(cookie)))


def request_from(peer: str, forwarded: str) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/login", "query_string": b"",
                    "headers": [(b"x-forwarded-for", forwarded.encode())], "client": (peer, 5000)})


class ClientAddressTests(unittest.TestCase):
    def address(self, *, trust_proxy: bool) -> str:
        settings = SimpleNamespace(trust_proxy=trust_proxy, trust_proxy_hops=1)
        with patch("app.api.login_guard.get_settings", return_value=settings):
            return client_ip(request_from("10.0.0.2", "6.6.6.6, 203.0.113.9"))

    def test_a_forwarded_address_is_ignored_unless_the_proxy_is_trusted(self) -> None:
        self.assertEqual(self.address(trust_proxy=False), "10.0.0.2")

    def test_behind_a_trusted_proxy_the_hop_it_added_is_used_not_the_spoofed_one(self) -> None:
        self.assertEqual(self.address(trust_proxy=True), "203.0.113.9")
