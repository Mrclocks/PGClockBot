"""Web panel sessions and public endpoints: what a visitor can reach and which session cookies are honoured."""

from __future__ import annotations

import re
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
from app.api import login_pages
from app.api.login_guard import client_ip
from app.db.models import BotUser, Order, Payment, ResellerProfile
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

    async def test_an_uploaded_page_opens_sandboxed_without_scripts(self) -> None:
        (self.data_dir / "uploads" / "page.html").write_text("<script>steal()</script>", encoding="utf-8")
        response = await self.client.get("/media/uploads/page.html")
        policy = response.headers["content-security-policy"]
        self.assertIn("sandbox", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("script-src", policy)

    async def test_the_retired_shop_setup_link_opens_nothing(self) -> None:
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                response = await self.client.request(method, "/rsetup/some-token")
                self.assertEqual(response.status_code, 404)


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


class SignInOutTests(PanelSessionCase):
    async def test_the_session_cookie_is_http_only_and_same_site_lax(self) -> None:
        with (
            patch.object(login_pages, "verify_web_admin", return_value=True),
            patch.object(login_pages, "load_web_admin", return_value={"username": "owner"}),
        ):
            response = await self.client.post("/login", data={"username": "owner", "password": "a-password"},
                                              headers={"origin": "http://panel.test"})
        self.assertEqual(response.status_code, 303)
        cookie = next(v for k, v in response.headers.multi_items() if k == "set-cookie" and v.startswith("session="))
        self.assertIn("httponly", cookie.lower())
        self.assertIn("samesite=lax", cookie.lower())

    async def _login_cookie(self, *, trust_proxy: bool, headers: dict[str, str]):
        real_settings = app_module.get_settings

        def settings_with_proxy():
            return real_settings().model_copy(update={"trust_proxy": trust_proxy})

        with (
            patch.object(login_pages, "verify_web_admin", return_value=True),
            patch.object(login_pages, "load_web_admin", return_value={"username": "owner"}),
            patch.object(app_module, "get_settings", settings_with_proxy),
        ):
            response = await self.client.post("/login", data={"username": "owner", "password": "a-password"},
                                              headers={"origin": "http://panel.test", **headers})
        cookie = next(v for k, v in response.headers.multi_items() if k == "set-cookie" and v.startswith("session="))
        return response, cookie.lower()

    async def test_behind_a_trusted_tls_proxy_the_session_cookie_is_secure(self) -> None:
        response, cookie = await self._login_cookie(trust_proxy=True, headers={"x-forwarded-proto": "https"})
        self.assertIn("; secure", cookie)
        # HSTS stays tied to the panel's own certificate, which is off here.
        self.assertNotIn("strict-transport-security", response.headers)

    async def test_a_forwarded_proto_header_is_ignored_unless_the_proxy_is_trusted(self) -> None:
        _response, cookie = await self._login_cookie(trust_proxy=False, headers={"x-forwarded-proto": "https"})
        self.assertNotIn("; secure", cookie)

    async def test_plain_http_keeps_the_cookie_usable(self) -> None:
        _response, cookie = await self._login_cookie(trust_proxy=True, headers={})
        self.assertNotIn("; secure", cookie)

    async def test_the_panel_signs_out_with_a_post_form(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        settings = await self.client.get("/panel-settings", headers={"cookie": cookie})
        self.assertRegex(settings.text, r'<form method="post" action="/logout"')
        response = await self.client.post("/logout", headers={"cookie": cookie, "x-csrf-token": "token",
                                                              "origin": "http://panel.test"})
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/login"))
        cleared = next(v for k, v in response.headers.multi_items() if k == "set-cookie" and v.startswith("session="))
        self.assertIn("max-age=0", cleared.lower())


class CsrfTests(PanelSessionCase):
    """A signed-in POST needs the double-submit token and a same-site origin; signing in again does not."""

    async def sign_out(self, *, token: str | None, origin: str = "http://panel.test"):
        headers = {"cookie": f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token", "origin": origin}
        if token is not None:
            headers["x-csrf-token"] = token
        return await self.client.post("/logout", headers=headers)

    async def test_a_missing_or_wrong_token_is_refused(self) -> None:
        for token in (None, "", "other"):
            with self.subTest(token=token):
                self.assertEqual((await self.sign_out(token=token)).status_code, 403)

    async def test_a_post_from_another_site_is_refused_even_with_the_token(self) -> None:
        self.assertEqual((await self.sign_out(token="token", origin="http://evil.test")).status_code, 403)

    async def test_the_matching_token_is_accepted(self) -> None:
        self.assertEqual((await self.sign_out(token="token")).status_code, 303)

    async def test_signing_in_over_a_stale_session_needs_no_token(self) -> None:
        stale = URLSafeTimedSerializer("an-old-secret", salt="pgclock-session").dumps(OWNER_SESSION)
        with (
            patch.object(login_pages, "verify_web_admin", return_value=True),
            patch.object(login_pages, "load_web_admin", return_value={"username": "owner"}),
        ):
            response = await self.client.post("/login", data={"username": "owner", "password": "a-password"},
                                              headers={"cookie": f"session={stale}", "origin": "http://panel.test"})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].endswith("/home"), response.headers["location"])


class CspNonceTests(PanelSessionCase):
    async def test_every_script_on_a_page_carries_the_policy_nonce(self) -> None:
        response = await self.client.get("/login")
        nonce = re.search(r"'nonce-([^']+)'", response.headers["content-security-policy"]).group(1)
        scripts = re.findall(r"<script\b[^>]*>", response.text)
        self.assertTrue(scripts)
        for tag in scripts:
            self.assertIn(f'nonce="{nonce}"', tag)

    async def test_a_compressed_page_keeps_its_nonces(self) -> None:
        response = await self.client.get("/login", headers={"accept-encoding": "gzip"})
        nonce = re.search(r"'nonce-([^']+)'", response.headers["content-security-policy"]).group(1)
        self.assertEqual(response.headers["content-encoding"], "gzip")
        for tag in re.findall(r"<script\b[^>]*>", response.text):
            self.assertIn(f'nonce="{nonce}"', tag)

    async def test_each_response_gets_a_fresh_nonce(self) -> None:
        first, second = (await self.client.get("/login"), await self.client.get("/login"))
        self.assertNotEqual(first.headers["content-security-policy"], second.headers["content-security-policy"])


class ShopPermissionTests(PanelSessionCase):
    async def set_permissions(self, value: str) -> None:
        async with async_sessionmaker(self.engine)() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5)
                                  .values(web_permissions=value))
            await session.commit()

    async def open_users(self) -> int:
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}"
        return (await self.client.get("/users", headers={"cookie": cookie})).status_code

    async def test_the_customer_list_needs_the_dashboard_permission(self) -> None:
        await self.set_permissions('["tickets"]')
        self.assertEqual(await self.open_users(), 200)  # dashboard is always added to a non-empty set
        await self.set_permissions("")
        self.assertNotEqual(await self.open_users(), 200)

    async def test_orders_permission_alone_cannot_approve_a_pending_receipt(self) -> None:
        await self.set_permissions('["orders"]')
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            session.add(BotUser(id=9, telegram_id=109, referral_code="c9", reseller_id=5))
            await session.flush()
            session.add(Order(id=91, user_id=9, amount=1_000, status="awaiting_receipt", reseller_id=5))
            await session.flush()
            session.add(Payment(user_id=9, order_id=91, amount=1_000, status="pending", receipt_file_id="f"))
            await session.commit()
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}; csrf=token"
        response = await self.client.post(
            "/orders/91/approve", data={"csrf_token": "token"},
            headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"})
        self.assertIn("err=", response.headers["location"])
        async with async_sessionmaker(self.engine)() as session:
            self.assertEqual((await session.get(Order, 91)).status, "awaiting_receipt")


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
