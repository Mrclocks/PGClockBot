"""Sub-representatives in the Mini App: only a representative's own, and the same rules as in the panel and the bot."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.api.miniapp_children import register_miniapp_children
from app.db.models import BotUser, OrgPrincipal, PgAdminSubscription
from app.services.miniapp_shop import SHOP_ROUTES
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

KEY = "k" * 32
BASE = "/api/mini/staff/children"


class ChildrenCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for name, gb in (("rep", 150), ("sub", 50), ("stranger", 200), ("foreign", 5)):
            self.panel.add(name, gb=gb)
        self.launched = int(time.time())
        self.sent = AsyncMock()
        patches = [patch(f"app.services.{m}.get_pg", return_value=self.panel)
                   for m in ("pasarguard", "representative_desk", "pg_panel_access", "child_packages")]
        patches += [
            patch("app.services.representative_login.platform_bot_username", return_value="main_bot"),
            patch("app.api.miniapp_staff_access.load_mini_user", AsyncMock(side_effect=self._caller)),
            patch("app.services.child_change_notices.notify_shop", self.sent),
            patch("app.services.resellers.assert_platform_may_delete_pg_admins", AsyncMock()),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            self.parent = await add_member(session, "rep", gb=200, can_create_children=True)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50)
            self.stranger = await add_member(session, "stranger", gb=200)
            self.foreign = await add_member(session, "foreign", parent_id=self.stranger.principal_id, gb=5)
            await session.commit()
        self.caller = self.parent
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_miniapp_children(app, get_db=get_db)
        self.routes = {route.path for route in app.routes if route.path.startswith(BASE)}
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def _caller(self, session, _request) -> BotUser:
        return await session.get(BotUser, self.caller.shop_id)

    async def call(self, method: str, path: str = "", body: dict | None = None) -> httpx.Response:
        headers = {"X-Telegram-Init-Data": f"auth_date={self.launched}&hash=checked-elsewhere"}
        return await self.client.request(method, BASE + path, json=body, headers=headers)

    async def done(self, path: str, body: dict | None = None) -> dict:
        answer = await self.call("POST", path, body or {})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertIn("no-store", answer.headers["cache-control"])
        return answer.json()

    def one(self, member: Member | None = None, action: str = "") -> str:
        return f"/{(member or self.child).principal_id}{action}"

    async def base_gb(self, name: str) -> int:
        async with self.Session() as session:
            return await session.scalar(select(PgAdminSubscription.base_gb).where(PgAdminSubscription.pg_username == name))


CHANGES = {
    "/share": {"gb": 20, "users": 0}, "/take-back": {}, "/end": {"days": 5}, "/groups": {"groups": [1]}, "/permissions": {"permissions": []},
    "/renew": {"plan": 1, "generation": 0},
    "/login": {}, "/link": {}, "/switch": {"on": False}, "/delete": {"reason": "not needed"},
}


class ScopeTests(ChildrenCase):
    async def test_nobody_else_reads_or_changes_a_sub_representative(self) -> None:
        for caller, target in ((self.parent, self.foreign), (self.stranger, self.child), (self.child, self.child), (self.parent, self.stranger)):
            self.caller = caller
            with self.subTest(caller=caller.pg_username, target=target.pg_username):
                self.assertIn((await self.call("GET", self.one(target))).status_code, (403, 404))
                for action, body in CHANGES.items():
                    answer = await self.call("POST", self.one(target, action), body)
                    self.assertIn(answer.status_code, (403, 404), f"{action}: {answer.text}")
        self.assertEqual(self.panel.writes, [])
        self.sent.assert_not_awaited()

    async def test_the_list_holds_only_the_callers_own(self) -> None:
        for caller, names in ((self.parent, ["sub"]), (self.stranger, ["foreign"])):
            self.caller = caller
            page = (await self.call("GET")).json()
            self.assertEqual(([item["username"] for item in page["items"]], page["total"], page["has_more"]), (names, 1, False))
        self.caller = self.child
        self.assertEqual((await self.call("GET")).status_code, 403)

    async def test_a_window_opened_long_ago_changes_nothing(self) -> None:
        self.launched -= 2 * 3600
        self.assertEqual((await self.call("GET", self.one())).status_code, 200)
        for action, body in CHANGES.items():
            self.assertEqual((await self.call("POST", self.one(action=action), body)).status_code, 403, action)
        self.assertEqual(self.panel.writes, [])

    async def test_the_shops_own_mini_app_opens_every_route(self) -> None:
        self.assertLessEqual(self.routes, set(SHOP_ROUTES))

    async def test_numbers_out_of_range_are_refused(self) -> None:
        for body in ({"gb": -1, "users": 0}, {"gb": True, "users": 0}, {"gb": 10**10, "users": 0}, {"gb": 1.5, "users": 0}):
            self.assertEqual((await self.call("POST", self.one(action="/share"), body)).status_code, 422, body)


class ChangeTests(ChildrenCase):
    async def test_the_card_says_what_can_still_be_given(self) -> None:
        card = (await self.call("GET", self.one())).json()
        self.assertEqual((card["gigabytes"], card["room"]["gb"], card["offer"]), (50, 199, None))
        self.assertNotIn("password", str(card).lower())

    async def test_a_share_is_saved_in_the_panel_and_told_once(self) -> None:
        await self.done(self.one(action="/share"), {"gb": 80, "users": 0})
        self.assertEqual((await self.base_gb("sub"), self.panel.gb("sub"), self.panel.gb("rep")), (80, 80, 120))
        self.assertEqual(self.sent.await_count, 1)
        await self.done(self.one(action="/share"), {"gb": 80, "users": 0})
        self.assertEqual(self.sent.await_count, 1, "nothing changed, so nothing is told")

    async def test_more_than_the_parent_bought_is_refused(self) -> None:
        self.assertEqual((await self.call("POST", self.one(action="/share"), {"gb": 201, "users": 0})).status_code, 400)
        self.assertEqual(self.panel.gb("sub"), 50)
        self.sent.assert_not_awaited()

    async def test_a_telegram_that_does_not_answer_does_not_undo_the_change(self) -> None:
        self.sent.side_effect = RuntimeError("telegram is down")
        await self.done(self.one(action="/end"), {"days": 5})
        async with self.Session() as session:
            ends_at = await session.scalar(select(PgAdminSubscription.expires_at).where(PgAdminSubscription.pg_username == "sub"))
        self.assertIsNotNone(ends_at)

    async def test_creating_twice_makes_one_and_shows_the_password_once(self) -> None:
        body = {"username": "new_shop", "gb": 20, "users": 0, "groups": [], "key": KEY}
        login = (await self.done("", body))["login"]
        self.assertTrue(login["password"] and login["telegram_url"].startswith("https://t.me/main_bot?start="))
        again = await self.done("", body)
        self.assertNotIn("login", again)
        self.assertEqual((await self.call("GET")).json()["total"], 2)

    async def test_without_the_right_there_is_no_new_one_but_the_old_ones_stay_open(self) -> None:
        self.caller = self.stranger
        self.assertEqual((await self.call("GET", "/new")).status_code, 403)
        page = (await self.call("GET")).json()
        self.assertTrue(page["closed"])
        self.assertNotEqual((await self.call("POST", "", {"username": "another", "gb": 1, "users": 0, "key": KEY})).status_code, 200)
        self.assertNotIn("another", self.panel.admins)

    async def test_a_new_login_a_switch_and_a_link(self) -> None:
        self.assertTrue((await self.done(self.one(action="/login")))["login"]["password"])
        self.assertIn("main_bot", (await self.done(self.one(action="/link")))["telegram_url"])
        await self.done(self.one(action="/switch"), {"on": False})
        self.assertFalse((await self.call("GET", self.one())).json()["is_on"])

    async def test_deleting_needs_a_reason_and_gives_the_volume_back(self) -> None:
        self.assertEqual((await self.call("POST", self.one(action="/delete"), {"reason": "x"})).status_code, 422)
        self.assertEqual((await self.call("POST", self.one(action="/delete"), {"reason": "    x    "})).status_code, 400)
        self.assertIn("sub", self.panel.admins)
        answer = await self.done(self.one(action="/delete"), {"reason": "not needed"})
        self.assertIn("حذف شد", answer["message"])
        self.assertNotIn("sub", self.panel.admins)
        self.assertEqual(self.panel.gb("rep"), 200)
        async with self.Session() as session:
            self.assertIsNone(await session.scalar(select(OrgPrincipal.id).where(OrgPrincipal.pg_username == "sub", OrgPrincipal.status == "active")))
