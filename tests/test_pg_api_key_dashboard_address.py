"""An API key works with a dashboard address, and no key or password is saved before the panel accepted it."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.config import Settings
from app.services import pasarguard, pg_read_cache
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.pg_connection_form import (
    PgConnectionError,
    PgCredentials,
    checked_api_key,
    connection_changed,
    verify_admin_api_key,
    verify_pg_login,
)

ROOT = "https://127.0.0.1:8443"
DASHBOARD = f"{ROOT}/dashboard"
KEY = "pg_key_11111111-1111-4111-8111-111111111111"
OTHER_KEY = "pg_key_22222222-2222-4222-8222-222222222222"
OWNER = {"id": 1, "username": "boss", "role": {"id": 1, "name": "owner", "is_owner": True, "permissions": {}}}


class FakePanel:
    """PasarGuard with its default settings: no openapi.json, the dashboard's HTML under /dashboard."""

    def __init__(self) -> None:
        self.keys = {KEY: OWNER}
        self.passwords = {"boss": "right"}
        self.requests: list[tuple[str, str]] = []
        self.dashboard_status = 404

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.url.host, request.url.path))
        path = request.url.path
        if path.startswith("/dashboard"):
            return httpx.Response(self.dashboard_status, text="<html>dashboard</html>")
        if path == "/api/admin/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            if self.passwords.get(form.get("username", "")) != form.get("password"):
                return httpx.Response(401, json={"detail": "Incorrect username or password"})
            return httpx.Response(200, json={"access_token": "token"})
        if path not in ("/api/admin", "/api/users"):
            return httpx.Response(404, json={"detail": "Not Found"})
        admin = self.keys.get(request.headers.get("x-api-key", ""))
        if request.headers.get("authorization") == "Bearer token":
            admin = OWNER
        if admin is None:
            return httpx.Response(401, json={"detail": "Could not validate credentials"})
        return httpx.Response(200, json=admin if path == "/api/admin" else {"users": []})


class PanelCase(unittest.IsolatedAsyncioTestCase):
    saved: dict[str, str] = {}

    async def asyncSetUp(self) -> None:
        self.panel = FakePanel()
        pasarguard._discovered_api_bases.clear()
        pg_read_cache.clear_store()
        self.addCleanup(pasarguard._discovered_api_bases.clear)
        self.use_settings(DASHBOARD)

        def client_for(base: str, **_kwargs: object) -> httpx.AsyncClient:
            return httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(self.panel.answer))

        async def same_base(base: str, **_kwargs: object) -> str:
            return base

        for patcher in (
            patch("app.services.pasarguard.new_panel_http_client", client_for),
            patch("app.services.pasarguard.validate_panel_base", same_base),
            patch("app.services.pasarguard.assert_safe_pg_base_url", side_effect=lambda url, **_kw: url),
            patch("app.services.pg_access.assert_safe_pg_base_url", side_effect=lambda url, **_kw: url),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def use_settings(self, base: str, **secrets: str) -> None:
        settings = Settings(_env_file=None, **{
            "PG_BASE_URL": base, "PG_USERNAME": "boss", "PG_PASSWORD": "", "PG_API_KEY": "", "PG_ACCESS_TOKEN": "",
            **secrets,
        })
        for target in ("app.services.pasarguard.get_settings", "app.config.get_settings",
                       "app.services.pg_connection_form.get_settings"):
            patcher = patch(target, return_value=settings)
            patcher.start()
            self.addCleanup(patcher.stop)


class ApiRootTests(PanelCase):
    async def test_a_key_finds_the_api_root_behind_a_dashboard_address(self) -> None:
        for status in (404, 200):
            with self.subTest(dashboard_status=status):
                pasarguard._discovered_api_bases.clear()
                self.panel.dashboard_status = status
                client = PasarGuardClient(username="boss", api_key=KEY)
                self.assertEqual(await client.request("GET", "/api/users"), {"users": []})
                self.assertEqual(client.base_url, ROOT)
                await client.close()

    async def test_the_found_root_is_shared_with_the_next_client(self) -> None:
        first = PasarGuardClient(username="boss", api_key=KEY)
        await first.request("GET", "/api/users")
        self.panel.requests.clear()
        second = PasarGuardClient(username="shop", api_key=KEY)
        await second.request("GET", "/api/users")
        self.assertEqual(self.panel.requests, [("127.0.0.1", "/api/users")])
        await first.close()
        await second.close()

    async def test_a_refused_key_is_reported_as_refused(self) -> None:
        client = PasarGuardClient(username="boss", api_key=OTHER_KEY)
        with self.assertRaises(PasarGuardError) as caught:
            await client.request("GET", "/api/users")
        self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(pasarguard._discovered_api_bases, {}, "a refused key proves nothing to later clients")
        await client.close()

    async def test_another_service_on_the_origin_is_not_taken_for_the_api(self) -> None:
        answers = (
            httpx.Response(401), httpx.Response(401, json={"detail": "Unauthorized"}),
            httpx.Response(200, json={"status": "ok"}), httpx.Response(200, json=["boss"]),
            httpx.Response(200, text="<html></html>"), httpx.Response(302, headers={"location": "http://10.0.0.1/"}),
        )
        for answer in answers:
            with self.subTest(status=answer.status_code, body=answer.text):
                self.panel.answer = lambda _request, answer=answer: answer
                client = PasarGuardClient(username="boss", api_key=KEY)
                await client._ensure_api_base()
                self.assertEqual(client.base_url, DASHBOARD)
                self.assertEqual(pasarguard._discovered_api_bases, {})
                await client.close()


class LoginCheckTests(PanelCase):
    async def test_a_key_is_checked_at_the_real_api(self) -> None:
        self.assertEqual(await verify_pg_login(PgCredentials("", "", KEY), base_url=DASHBOARD), "boss")
        for name in ("", "boss"):
            with self.subTest(name=name), self.assertRaisesRegex(PgConnectionError, "پذیرفته نشد"):
                await verify_pg_login(PgCredentials(name, "", OTHER_KEY), base_url=DASHBOARD)

    async def test_the_panel_names_the_keys_admin_not_the_form(self) -> None:
        self.assertEqual(await verify_pg_login(PgCredentials("someone", "", KEY), base_url=ROOT), "boss")

    async def test_an_address_without_the_api_never_passes(self) -> None:
        self.panel.answer = lambda _request: httpx.Response(404, text="nothing here")
        with self.assertRaisesRegex(PgConnectionError, "این آدرس API پاسارگارد نیست"):
            await verify_pg_login(PgCredentials("boss", "", KEY), base_url=ROOT)

    async def test_a_password_is_never_judged_by_the_saved_key(self) -> None:
        self.use_settings(ROOT, PG_API_KEY=OTHER_KEY)
        self.assertEqual(await verify_pg_login(PgCredentials("boss", "right", ""), base_url=ROOT), "boss")
        self.use_settings(ROOT, PG_API_KEY=KEY)
        with self.assertRaises(PgConnectionError):
            await verify_pg_login(PgCredentials("boss", "wrong", ""), base_url=ROOT)

    async def test_new_credentials_reach_only_the_address_being_checked(self) -> None:
        self.use_settings("https://10.9.9.9/dashboard")
        for credentials in (PgCredentials("", "", KEY), PgCredentials("boss", "right", "")):
            with self.subTest(method=credentials.method):
                self.panel.requests.clear()
                await verify_pg_login(credentials, base_url=DASHBOARD)
                self.assertEqual({host for host, _path in self.panel.requests}, {"127.0.0.1"})

    async def test_a_key_without_any_permission_is_refused(self) -> None:
        role = {"id": 3, "name": "seller", "is_owner": False, "permissions": {}}
        self.panel.keys[OTHER_KEY] = {"id": 2, "username": "seller", "role": role}
        with self.assertRaisesRegex(PgConnectionError, "هیچ دسترسی ندارد"):
            await verify_pg_login(PgCredentials("", "", OTHER_KEY), base_url=ROOT)
        # The admin reached its own limit: the key is fine and works again once the limit is lifted.
        self.panel.keys[OTHER_KEY] = {"id": 2, "username": "seller", "status": "limited", "role": role}
        self.assertEqual(await verify_pg_login(PgCredentials("", "", OTHER_KEY), base_url=ROOT), "seller")


class StoredAdminKeyTests(PanelCase):
    async def test_a_key_must_belong_to_the_admin_it_is_stored_for(self) -> None:
        self.assertEqual(await verify_admin_api_key(f" {KEY}\r", "BOSS"), KEY)
        with self.assertRaisesRegex(PgConnectionError, "برای ادمین «shop» نیست"):
            await verify_admin_api_key(KEY, "shop")
        with self.assertRaisesRegex(PgConnectionError, "اول ادمین"):
            await verify_admin_api_key(KEY, "")
        self.assertEqual(await verify_admin_api_key("", None), "")

    async def test_a_shortened_key_from_the_list_is_refused_without_asking_the_panel(self) -> None:
        for raw in ("pg_key_abc***xyz", "short"):
            with self.subTest(raw=raw), self.assertRaisesRegex(PgConnectionError, "مقدار کامل"):
                checked_api_key(raw)
        self.assertEqual(self.panel.requests, [])


class ConnectionChangeTests(unittest.TestCase):
    def test_only_a_change_of_address_or_login_asks_the_panel(self) -> None:
        saved = {"PG_USERNAME": "boss", "PG_PASSWORD": "right", "PG_API_KEY": "", "PG_BASE_URL": f"{ROOT}/"}
        self.assertFalse(connection_changed(PgCredentials("boss", "right", ""), ROOT, saved))
        for credentials, base in (
            (PgCredentials("boss", "", KEY), ROOT), (PgCredentials("boss", "new", ""), ROOT),
            (PgCredentials("other", "right", ""), ROOT), (PgCredentials("boss", "right", ""), DASHBOARD),
        ):
            with self.subTest(credentials=credentials, base=base):
                self.assertTrue(connection_changed(credentials, base, saved))


class SaveRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_edit_page_stores_nothing_when_the_key_is_another_admins(self) -> None:
        from types import SimpleNamespace

        from fastapi import FastAPI

        from app.api.reseller_edit_pages import register_reseller_edit_pages

        app = FastAPI()
        register_reseller_edit_pages(app, staff_dep=lambda: {}, render=None, require_admin=lambda: {}, get_db=lambda: None)
        save = next(r.endpoint for r in app.routes if r.path == "/resellers/{user_id}/edit" and "POST" in r.methods)
        profile = SimpleNamespace(pg_admin_username="shop", web_permissions="kept", user_id=3)
        session = AsyncMock()
        session.get.return_value = SimpleNamespace(id=3)
        session.execute.return_value = SimpleNamespace(scalar_one_or_none=lambda: profile)
        request = SimpleNamespace(form=AsyncMock(return_value={"pg_api_key": KEY}))
        with patch("app.services.pg_connection_form.verify_pg_login", AsyncMock(return_value="boss")), \
                patch("app.services.resellers.apply_reseller_pg_api_key", AsyncMock()) as store:
            response = await save(3, request, staff={}, session=session)
        self.assertEqual(response.status_code, 303)
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(profile.web_permissions, "kept")
        store.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
