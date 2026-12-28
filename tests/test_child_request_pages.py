"""Requests for sub-representation in the web panel and the Mini App: each representative sees and decides its own only."""

from __future__ import annotations

import html
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.api.child_request_pages import LIST_URL, SALES_URL, register_child_request_pages
from app.api.miniapp_child_requests import BASE, SALES, register_miniapp_child_requests
from app.db.models import BotUser, ResellerProfile
from app.services.child_application_bulk import decide_requests
from app.services.child_application_desk import request_page
from app.services.child_sales import sales_state
from app.services.child_sales_fields import AUTO_KEY, SELL_KEY, TERMS_BUTTON, TERMS_ON, TERMS_TEXT, WARN_KEY
from app.services.child_terms import SalesTerms
from app.services.miniapp_shop import SHOP_ROUTES
from app.services.representative_plan_fields import CHILD_SALES_KEY
from app.services.users import set_setting
from tests.child_sales_case import FUNDS, SalesCase
from tests.representative_family import Member

HOSTILE = "<img src=x onerror=1>"


class RequestPagesCase(SalesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.caller = self.parent
        caller = patch("app.api.miniapp_staff_access.load_mini_user", AsyncMock(side_effect=self._caller))
        caller.start()
        self.addCleanup(caller.stop)
        self.request = await self.ask(username="ali_shop")
        await self.pay(self.request)

    async def _caller(self, session, _request) -> BotUser:
        return await session.get(BotUser, self.caller.shop_id)

    async def client_for(self, member: Member) -> httpx.AsyncClient:
        from app.api.app import render

        staff = await self.staff(member)

        async def get_db():
            async with self.Session() as session:
                yield session

        async def require() -> dict:
            return staff

        app = FastAPI()
        register_child_request_pages(app, render=render, require_staff=require, get_db=get_db)
        register_miniapp_child_requests(app, get_db=get_db)
        self.routes = {route.path for route in app.routes if route.path.startswith((BASE, SALES))}
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(client.aclose)
        return client

    async def web(self, member: Member, method: str, path: str, **data: object) -> httpx.Response:
        return await (await self.client_for(member)).request(method, path, data=data or None)

    async def mini(self, member: Member, method: str, path: str, body: dict | None = None) -> httpx.Response:
        self.caller = member
        headers = {"X-Telegram-Init-Data": f"auth_date={int(time.time())}&hash=checked-elsewhere"}
        return await (await self.client_for(member)).request(method, path, json=body, headers=headers)

    def said(self, response: httpx.Response) -> str:
        self.assertEqual(response.status_code, 303, response.text)
        return unquote(response.headers["location"])


class WebTests(RequestPagesCase):
    async def test_the_list_shows_only_its_own_and_escapes_names(self) -> None:
        await self.put(BotUser, self.buyer, full_name=HOSTILE)
        page = (await self.web(self.parent, "GET", LIST_URL)).text
        self.assertIn(f"{LIST_URL}/{self.request}/approve", page)
        self.assertIn(html.escape(HOSTILE), page)
        self.assertNotIn(HOSTILE, page)
        self.assertNotIn("/approve", (await self.web(self.other, "GET", LIST_URL)).text)

    async def test_approve_and_reject_go_back_to_the_list(self) -> None:
        for action in ("approve", "reject"):
            self.assertIn("err=", self.said(await self.web(self.other, "POST", f"{LIST_URL}/{self.request}/{action}")))
        self.assertIn("err=", self.said(await self.web(self.parent, "POST", f"{LIST_URL}/{self.request}/approve", expected_amount="-1")))
        self.assertEqual((await self.app(self.request)).status, "awaiting_approval")
        self.assertIn("ok=", self.said(await self.web(self.parent, "POST", f"{LIST_URL}/{self.request}/approve", expected_amount="0")))
        self.assertEqual((await self.shop_of()).pg_admin_username, "ali_shop")
        self.assertIn("err=", self.said(await self.web(self.parent, "POST", f"{LIST_URL}/{self.request}/reject")))
        self.assertLess(await self.funds(), FUNDS)

    async def test_closed_requests_stay_below_the_open_ones(self) -> None:
        closed = [await self.ask(await self.customer(610 + n)) for n in range(2)]
        for number in closed:
            await self.web(self.parent, "POST", f"{LIST_URL}/{number}/reject")
        async with self.Session() as session:
            cards = (await request_page(session, await self.staff())).cards
        self.assertEqual([card.id for card in cards], [self.request, *reversed(closed)])
        page = (await self.web(self.parent, "GET", LIST_URL)).text
        self.assertIn("ردشده", page)
        self.assertNotIn(f"{LIST_URL}/{closed[0]}/", page)

    async def test_several_are_decided_at_once_and_only_its_own(self) -> None:
        second = await self.ask(await self.customer(620))
        await self.pay(second)
        url = f"{LIST_URL}/bulk-action"

        async def decide(member: Member, action: str, *ids: int) -> str:
            return self.said(await (await self.client_for(member)).post(url, data={"action": action, "ids": [str(i) for i in ids]}))

        self.assertIn("err=", await decide(self.other, "approve", self.request, second))
        self.assertIn("err=", await decide(self.parent, "approve"))
        self.assertIn("err=", await decide(self.parent, "delete", self.request))
        self.assertIn("err=", await decide(self.parent, "reject", *range(1, 30)))
        self.assertEqual({(await self.app(i)).status for i in (self.request, second)}, {"awaiting_approval"})
        self.assertIn("ok=۲ درخواست تأیید شد", await decide(self.parent, "approve", self.request, second))
        self.assertEqual({(await self.app(i)).status for i in (self.request, second)}, {"approved"})
        self.assertIn("err=", await decide(self.parent, "reject", self.request, second))

    async def test_one_that_fails_leaves_the_others_and_one_with_a_cost_waits(self) -> None:
        second = await self.ask(await self.customer(621))
        self.assertIn("ok=۱ درخواست رد شد · ۱ تا انجام نشد", self.said(await (await self.client_for(self.parent)).post(
            f"{LIST_URL}/bulk-action", data={"action": "reject", "ids": ["99999", str(second)]}
        )))
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == self.parent.shop_id))
            staff = await self.staff()
            profile.billing_mode = "payg"
            await session.commit()
        with patch("app.services.prepaid_shares.price_for_children", AsyncMock(return_value=700)):
            async with self.Session() as session:
                result = await decide_requests(session, staff, [self.request], "approve", reviewer_tg=0)
        self.assertEqual((result.done, result.applying, result.failed), (0, 0, 1), result.problem)
        self.assertIsNone(await self.shop_of())
        self.assertEqual((await self.app(self.request)).status, "awaiting_approval")

    async def test_settings_are_saved_together(self) -> None:
        self.assertIn("ok=", self.said(await self.web(
            self.parent, "POST", SALES_URL, **{
                f"s_{SELL_KEY}": "1", f"s_{WARN_KEY}": "7", f"s_{TERMS_ON}": "1", f"s_{TERMS_TEXT}": "</textarea><b>",
                f"s_{TERMS_BUTTON}": '"><i>',
            }
        )))
        page = (await self.web(self.parent, "GET", SALES_URL)).text
        self.assertNotIn("</textarea><b>", page)
        self.assertNotIn('"><i>', page)
        async with self.Session() as session:
            state = await sales_state(session, await self.staff())
        self.assertEqual((state.is_on, state.values[AUTO_KEY], state.values[WARN_KEY]), (True, "0", "7"))
        self.assertEqual(state.terms, SalesTerms(is_on=True, text="</textarea><b>", button='"><i>', asks_again=False))
        self.assertIn("err=", self.said(await self.web(self.parent, "POST", SALES_URL, **{f"s_{WARN_KEY}": "9"})))

    async def test_one_tap_turns_only_the_own_sales_on(self) -> None:
        async with self.Session() as session:
            for member in (self.parent, self.other):
                await set_setting(session, SELL_KEY, "0", reseller_id=member.shop_id)
        self.assertIn("ok=", self.said(await self.web(self.parent, "POST", f"{SALES_URL}/on")))
        async with self.Session() as session:
            self.assertTrue((await sales_state(session, await self.staff())).is_on)
            self.assertFalse((await sales_state(session, await self.staff(self.other))).is_on)
            await set_setting(session, CHILD_SALES_KEY, "0", reseller_id=0)
        self.assertIn("err=", self.said(await self.web(self.other, "POST", f"{SALES_URL}/on")))

    async def test_a_sub_representative_has_neither_page(self) -> None:
        async with self.Session() as session:
            from app.services.child_application_decisions import approve

            await approve(session, await self.staff(), self.request)
        shop = await self.shop_of()
        child = SimpleNamespace(shop_id=int(shop.user_id))
        staff = {"role": "reseller", "bot_user_id": child.shop_id, "permissions": ["dashboard"], "principal_depth": 2}
        with patch.object(self, "staff", AsyncMock(return_value=staff)):
            for method, url in (("GET", LIST_URL), ("GET", SALES_URL), ("POST", f"{SALES_URL}/on")):
                self.assertEqual((await self.web(child, method, url)).status_code, 403)


class MiniAppTests(RequestPagesCase):
    async def test_the_shops_own_mini_app_opens_every_route(self) -> None:
        await self.client_for(self.parent)
        self.assertTrue(self.routes)
        self.assertLessEqual(self.routes, set(SHOP_ROUTES))

    async def test_only_the_representative_itself_reads_and_decides(self) -> None:
        self.assertEqual((await self.mini(self.other, "GET", BASE)).json()["items"], [])
        for action in ("approve", "reject"):
            answer = await self.mini(self.other, "POST", f"{BASE}/{self.request}/{action}", {})
            self.assertEqual(answer.status_code, 404)
        [item] = (await self.mini(self.parent, "GET", BASE)).json()["items"]
        self.assertEqual((item["username"], item["can_approve"], item["cost"]), ("ali_shop", True, 0))
        answer = await self.mini(self.parent, "POST", f"{BASE}/{self.request}/reject", {})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(await self.funds(), FUNDS)
        self.assertEqual((await self.mini(self.parent, "POST", f"{BASE}/{self.request}/approve", {})).status_code, 400)

    async def test_settings_take_only_known_values(self) -> None:
        good = {"on": True, "auto": True, "warn": 5, "terms": "قانون"}
        self.assertEqual((await self.mini(self.parent, "POST", SALES, good)).status_code, 200)
        page = (await self.mini(self.parent, "GET", SALES)).json()
        self.assertEqual((page["auto"], page["warn"], page["terms"]), (True, 5, "قانون"))
        full = {**good, "terms_on": False, "terms_button": "قبول", "terms_again": False}
        self.assertEqual((await self.mini(self.parent, "POST", SALES, full)).status_code, 200)
        # A page opened before these settings existed sends none of them.
        self.assertEqual((await self.mini(self.parent, "POST", SALES, good)).status_code, 200)
        page = (await self.mini(self.parent, "GET", SALES)).json()
        self.assertEqual((page["terms_on"], page["terms_button"], page["terms_again"]), (True, "قبول", False))
        for bad in ({**good, "terms_button": "x" * 65}, {**good, "warn": 9}, {**good, "on": 1}, {**good, "extra": 1}, {**good, "terms": "x" * 3001}):
            self.assertIn((await self.mini(self.parent, "POST", SALES, bad)).status_code, (400, 422))
