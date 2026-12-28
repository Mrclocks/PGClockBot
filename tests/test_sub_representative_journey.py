"""The whole way of sub-representation with four accounts: owner, representative, customer and the sub-representative."""

from __future__ import annotations

import html
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.api.child_package_pages import LIST_URL as PLANS_URL
from app.api.child_package_pages import register_child_package_pages
from app.api.child_request_pages import LIST_URL, SALES_URL, register_child_request_pages
from app.api.login_pages import register_login_pages
from app.bot.handlers import child_apply_bot as buyer
from app.db.models import ChildPackage, OrgPrincipal, OrgPrincipalWebIdentity, PgAdminSubscription, PlanCategory, ResellerApplication
from app.services.child_sales_fields import SELL_KEY, TERMS_ON, TERMS_TEXT, WARN_KEY
from app.services.representative_plan_fields import CHILD_SALES_KEY
from app.services.users import set_setting
from tests.child_sales_case import FUNDS, SalesCase
from tests.representative_family import Member
from tests.test_child_applications_bot import BotSalesCase

PRICE = 25_000


class JourneyTests(BotSalesCase):
    async def web(self, member: Member, method: str, path: str, **data: object) -> httpx.Response:
        from app.api.app import render

        staff = await self.staff(member)

        async def get_db():
            async with self.Session() as session:
                yield session

        async def require() -> dict:
            return staff

        app = FastAPI()
        register_child_package_pages(app, render=render, require_staff=require, get_db=get_db)
        register_child_request_pages(app, render=render, require_staff=require, get_db=get_db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, data=data or None)

    async def login(self, username: str, password: str) -> tuple[int, dict]:
        """The real login form; the second value is whom the panel would let in."""
        from app.api.app import render

        async def get_db():
            async with self.Session() as session:
                yield session

        finisher = SimpleNamespace(password_accepted=AsyncMock(return_value=PlainTextResponse("in")))
        app = FastAPI()
        register_login_pages(
            app, render=render, get_db=get_db, get_session_user=lambda _request: None, login_finisher=finisher, panel_redirect=MagicMock()
        )
        with patch("app.api.login_pages.is_setup_complete", return_value=True), \
                patch("app.api.login_pages.verify_web_admin", return_value=False), \
                patch("app.services.pasarguard.get_pg", return_value=self.panel):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                answer = await client.post("/login", data={"username": username, "password": password})
        return answer.status_code, (finisher.password_accepted.await_args.args[2] if finisher.password_accepted.await_args else {})

    async def newest(self, model, *where):
        async with self.Session() as session:
            return await session.scalar(select(model).where(*where).order_by(model.id.desc()).limit(1))

    async def buy(self, customer: int, plan_id: int) -> int:
        """Tap the plan of the menu, buy it and pay from the wallet."""
        await self.home(customer)
        self.assertIn(f"resapply:plan:{plan_id}", self.buttons())
        with patch.object(buyer.kb, "any_checkout_method_enabled", return_value=True):
            await self.tap(buyer.child_buy, f"resapply:buy:{plan_id}", customer, state=self.state)
            await self.tap(buyer.name_chosen, f"{buyer.AUTO_PREFIX}{plan_id}", customer, state=self.state)
        return await self.pay_open(customer)

    async def pay_open(self, customer: int, *, ends: str = "awaiting_approval") -> int:
        app = await self.newest(ResellerApplication, ResellerApplication.user_id == customer)
        await SalesCase.pay(self, int(app.id))
        self.assertEqual((await self.app(app.id)).status, ends)
        return int(app.id)

    async def test_from_a_new_plan_to_a_renewal_and_a_refund(self) -> None:
        await self.put(ChildPackage, self.offer, is_active=False)
        async with self.Session() as session:
            category = PlanCategory(
                name="ویژه", description="برای فروشندگان", owner_reseller_id=self.parent.shop_id, audience="children", is_active=True
            )
            session.add(category)
            await session.commit()

        # The representative makes its plan and its terms in the web panel.
        answer = await self.web(
            self.parent, "POST", PLANS_URL, name="ماهانه", gb="20", users="10", duration_days="30", price=str(PRICE),
            category_id=str(category.id),
        )
        self.assertIn("ok=", answer.headers["location"])
        plan = await self.newest(ChildPackage, ChildPackage.owner_shop_id == self.parent.shop_id)
        await self.web(self.parent, "POST", SALES_URL, **{
            f"s_{SELL_KEY}": "1", f"s_{WARN_KEY}": "3", f"s_{TERMS_ON}": "0", f"s_{TERMS_TEXT}": "برگشت ندارد",
        })

        # A customer sees it under its category's description and pays.
        await self.home()
        self.assertIn("برای فروشندگان", self.text())
        request = await self.buy(self.buyer, int(plan.id))
        self.assertEqual(await self.funds(), FUNDS - PRICE)

        # Only the representative asked sees it, and approves it in the web panel.
        self.assertNotIn(f"{LIST_URL}/{request}/", (await self.web(self.other, "GET", LIST_URL)).text)
        self.assertIn(f"{LIST_URL}/{request}/approve", (await self.web(self.parent, "GET", LIST_URL)).text)
        await self.web(self.parent, "POST", f"{LIST_URL}/{request}/approve", expected_amount="0")
        self.assertEqual((await self.app(request)).status, "approved")

        # What the buyer was sent opens the web panel, as itself and below its representative.
        sent = self.to_buyer.await_args.kwargs["body"]
        username, password = map(html.unescape, re.findall(r"<code>([^<]+)</code>", sent)[:2])
        status, who = await self.login(username, password)
        self.assertEqual((status, who.get("role")), (200, "principal"))
        self.assertEqual((await self.login(username, f"{password}x"))[1], {})
        shop = await self.shop_of()
        principal = await self.newest(OrgPrincipal, OrgPrincipal.reseller_profile_id == shop.id)
        identity = await self.newest(OrgPrincipalWebIdentity, OrgPrincipalWebIdentity.id == who["web_identity_id"])
        self.assertEqual(identity.principal_id, principal.id)
        self.assertEqual((principal.depth, principal.parent_id), (2, self.parent.principal_id))
        child = SimpleNamespace(
            principal_id=int(principal.id), shop_id=self.buyer, profile_id=int(shop.id), pg_username=shop.pg_admin_username
        )
        for url in (PLANS_URL, LIST_URL, SALES_URL):
            self.assertEqual((await self.web(child, "GET", url)).status_code, 403, url)

        # The sub-representative renews in the same bot; a renewal that is surely paid waits for nobody.
        before = await self.newest(PgAdminSubscription, PgAdminSubscription.pg_username == shop.pg_admin_username)
        with patch.object(buyer.kb, "any_checkout_method_enabled", return_value=True):
            await self.tap(buyer.renew, buyer.RENEW, state=self.state)
        renewal = await self.pay_open(self.buyer, ends="approved")
        self.assertNotEqual(renewal, request)
        after = await self.newest(PgAdminSubscription, PgAdminSubscription.pg_username == shop.pg_admin_username)
        self.assertGreater(after.expires_at, before.expires_at)
        self.assertEqual(await self.funds(), FUNDS - 2 * PRICE)

        # Another customer is refused and has all its money back.
        second = await self.customer(777)
        refused = await self.buy(second, int(plan.id))
        self.assertEqual(await self.funds(second), FUNDS - PRICE)
        await self.web(self.parent, "POST", f"{LIST_URL}/{refused}/reject")
        self.assertEqual((await self.funds(second), await self.shop_of(second)), (FUNDS, None))

        # The owner closes the sales: nothing new is sold, and who already bought keeps its shop.
        async with self.Session() as session:
            await set_setting(session, CHILD_SALES_KEY, "0", reseller_id=0)
        await self.home(second)
        self.assertNotIn(f"resapply:plan:{plan.id}", self.buttons())
        self.assertIsNotNone(await self.shop_of())
