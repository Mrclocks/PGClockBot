"""PasarGuard connection fields as the setup wizard and the panel settings save them: one sign-in method, the
web port that must not be PasarGuard's port, and the login check that names an API key's admin."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.services.link_errors import PASARGUARD_ERRORS, LinkFault
from app.services.pg_connection_form import (
    AUTH_API_KEY,
    AUTH_PASSWORD,
    PgConnectionError,
    PgCredentials,
    WebPortConflict,
    check_web_port,
    pick_auth_method,
    resolve_pg_credentials,
    saved_auth_method,
    verify_pg_login,
)
from tests.test_message_variables_entry import OWNER, _page

API_KEY = "pg_key_4f1c2a9e-3b7d-4c5e"
SAVED_BOTH = {"PG_PASSWORD": "stored-secret", "PG_API_KEY": "k" * 20}
PROBE = "app.services.pg_access.resolve_platform_pg_capabilities"


def creds(**fields: str | None) -> PgCredentials:
    base: dict = {"method": "", "username": "", "password": "", "api_key": "", "saved": {}}
    return resolve_pg_credentials(**{**base, **fields})


class CredentialRuleTests(unittest.TestCase):
    def test_the_other_methods_secret_is_refused_not_ignored(self) -> None:
        for method in (AUTH_API_KEY, AUTH_PASSWORD, ""):
            with self.subTest(method=method), self.assertRaisesRegex(PgConnectionError, "فقط یک روش اتصال"):
                creds(method=method, username="admin", password="pw", api_key=API_KEY)

    def test_an_api_key_drops_the_saved_password_and_needs_no_username(self) -> None:
        saved = creds(method=AUTH_API_KEY, api_key=API_KEY, saved=SAVED_BOTH)
        self.assertEqual((saved.username, saved.password, saved.api_key), ("", "", API_KEY))
        self.assertEqual(saved.method, AUTH_API_KEY)

    def test_a_password_drops_the_saved_api_key(self) -> None:
        saved = creds(method=AUTH_PASSWORD, username=" admin ", password="pw", saved=SAVED_BOTH)
        self.assertEqual((saved.username, saved.password, saved.api_key), ("admin", "pw", ""))

    def test_an_empty_secret_keeps_the_saved_one_of_the_picked_method(self) -> None:
        self.assertEqual(creds(method=AUTH_API_KEY, saved=SAVED_BOTH).api_key, "k" * 20)
        self.assertEqual(creds(method=AUTH_PASSWORD, username="admin", saved=SAVED_BOTH).password, "stored-secret")

    def test_missing_or_bad_fields_are_refused(self) -> None:
        cases = (
            ({"method": AUTH_API_KEY}, "کلید API پاسارگارد را وارد کنید"),
            ({"method": AUTH_API_KEY, "api_key": "short"}, "کوتاه است"),
            ({"method": AUTH_PASSWORD, "password": "pw"}, "نام کاربری پاسارگارد الزامی است"),
            ({"method": AUTH_PASSWORD, "username": "admin"}, "رمز پاسارگارد الزامی است"),
        )
        for fields, message in cases:
            with self.subTest(fields=fields), self.assertRaisesRegex(PgConnectionError, message):
                creds(**fields)

    def test_the_method_follows_the_choice_or_else_a_typed_key(self) -> None:
        self.assertEqual(pick_auth_method("API_KEY", ""), AUTH_API_KEY)
        self.assertEqual(pick_auth_method("bogus", API_KEY), AUTH_API_KEY)
        self.assertEqual(pick_auth_method(None, ""), AUTH_PASSWORD)
        self.assertEqual(saved_auth_method(SAVED_BOTH), AUTH_API_KEY)
        self.assertEqual(saved_auth_method({"PG_PASSWORD": "x"}), AUTH_PASSWORD)


class WebPortTests(unittest.TestCase):
    def test_a_port_equal_to_pasarguards_needs_confirmation(self) -> None:
        for port, base in ((8443, "https://pg.example:8443/base"), (443, "https://pg.example"), (80, "http://pg.example")):
            with self.subTest(base=base), self.assertRaises(WebPortConflict) as caught:
                check_web_port(port, base, allow_same_port="")
            self.assertEqual(caught.exception.confirm, "same_port")
            check_web_port(port, base, allow_same_port="1")

    def test_a_different_port_or_an_unreadable_address_passes(self) -> None:
        check_web_port(9000, "https://pg.example:8443", allow_same_port=None)
        check_web_port(443, "", allow_same_port=None)
        check_web_port(443, "pg.example:443", allow_same_port=None)


class LoginCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_api_key_saves_the_admin_the_panel_names(self) -> None:
        probe = AsyncMock(return_value={"ok": True, "username": "key-owner"})
        with patch(PROBE, probe):
            name = await verify_pg_login(PgCredentials("", "", API_KEY), base_url="https://pg.example")
        self.assertEqual(name, "key-owner")
        self.assertEqual(probe.await_args.kwargs["api_key"], API_KEY)
        self.assertIsNone(probe.await_args.kwargs["password"])

    async def test_a_refused_login_names_the_likely_cause_of_its_method(self) -> None:
        with patch(PROBE, AsyncMock(return_value={"ok": False, "error": "401"})):
            with self.assertRaisesRegex(PgConnectionError, "آدرس یا کلید API اشتباه"):
                await verify_pg_login(PgCredentials("", "", API_KEY), base_url="https://pg.example")
            with self.assertRaisesRegex(PgConnectionError, "نام کاربری یا رمز اشتباه"):
                await verify_pg_login(PgCredentials("admin", "pw", ""), base_url="https://pg.example")

    async def test_an_admin_the_panel_does_not_name_is_refused(self) -> None:
        with patch(PROBE, AsyncMock(return_value={"ok": True, "username": ""})), \
                self.assertRaisesRegex(PgConnectionError, "نام کاربری ادمین از پاسارگارد خوانده نشد"):
            await verify_pg_login(PgCredentials("", "", API_KEY), base_url="https://pg.example")

    async def test_a_slow_panel_fails_closed(self) -> None:
        async def slow(**_kwargs: object) -> dict:
            await asyncio.sleep(1)
            return {"ok": True, "username": "x"}

        with patch(PROBE, slow), patch("app.services.pg_access.PG_CHECK_TIMEOUT_SEC", 0.01), \
                self.assertRaisesRegex(PgConnectionError, PASARGUARD_ERRORS[LinkFault.TIMEOUT]):
            await verify_pg_login(PgCredentials("", "", API_KEY), base_url="https://pg.example")


class SettingsPageTests(unittest.TestCase):
    def page(self, tab: str, env: dict[str, str], query: bytes = b"") -> str:
        return _page("settings.html", "/settings", OWNER, query=query or f"tab={tab}".encode(), tabs=[], tab=tab,
                     is_panel_settings=True, env_values=env)

    def test_bot_settings_offer_one_sign_in_method_and_preselect_the_saved_one(self) -> None:
        html = self.page("bot", {"PG_API_KEY": "k" * 20, "PG_BASE_URL": "https://pg.example:8443"})
        self.assertIn('name="PG_AUTH_METHOD"', html)
        self.assertIn('<option value="api_key" selected>', html)
        self.assertNotIn('name="clear_pg_api_key"', html)
        self.assertIn('name="allow_same_port"', html)
        html = self.page("bot", {"PG_PASSWORD": "x"})
        self.assertIn('<option value="password" selected>', html)

    def test_general_settings_show_the_port_warning_the_server_asked_for(self) -> None:
        env = {"WEB_PORT": "8443", "PG_BASE_URL": "https://pg.example:8443"}
        quiet = self.page("general", env)
        self.assertRegex(quiet, r'data-pg-port-warn[^>]*hidden>')
        asked = self.page("general", env, b"tab=general&confirm=same_port")
        self.assertNotRegex(asked, r'data-pg-port-warn[^>]*hidden>')
        self.assertIn('name="allow_same_port"', asked)


if __name__ == "__main__":
    unittest.main()
