"""«تمدید» on the customer card names the service it renews instead of guessing the most urgent one."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Plan, ResellerProfile, UserService
from app.services.users_quick import quick_renew_user
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

CUSTOMER, SHOP = 100, 5


class CardServiceRenewTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        ends = datetime.now(timezone.utc) + timedelta(days=9)
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                BotUser(id=CUSTOMER, telegram_id=9100, referral_code="c100", full_name="مشتری"),
                Plan(id=1, name="ماهانه", price=1, duration_days=30, data_limit_gb=10),
                Plan(id=2, name='<img src=x onerror="a()">', price=1, duration_days=90, data_limit_gb=10),
            ])
            await session.flush()
            session.add_all([
                UserService(id=11, bot_user_id=CUSTOMER, plan_id=1, pg_username="svc11", quota_expire_at=ends),
                UserService(id=12, bot_user_id=CUSTOMER, plan_id=2, pg_username="svc12", quota_expire_at=ends),
            ])
            await session.commit()

    async def forms(self, cookie: dict = OWNER_SESSION) -> list[str]:
        page = (await self.call(cookie, "GET", f"/users/{CUSTOMER}/card")).text
        self.page = page
        return re.findall(rf'<form method="post" action="/users/{CUSTOMER}/quick-renew".*?</form>', page, re.S)

    @patch("app.services.user_card.customer_service_actions", return_value={"update": True})
    async def test_each_service_has_its_own_renew_and_names_itself_in_the_question(self, _actions: object) -> None:
        forms = await self.forms()
        asked = {
            re.search(r'name="service_id" value="(\d+)"', form)[1]: html.unescape(re.search(r'data-confirm="([^"]*)"', form)[1])
            for form in forms
        }
        self.assertEqual(sorted(asked), ["11", "12"])
        self.assertIn("«ماهانه»", asked["11"])
        self.assertIn("<img src=x", asked["12"])

    @patch("app.services.user_card.customer_service_actions", return_value={"update": True})
    async def test_a_cancelled_a_trial_and_a_planless_service_offer_no_renew(self, _actions: object) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add(Plan(id=3, name="تست", price=0, duration_days=1, data_limit_gb=1, is_trial=True))
            await session.flush()
            session.add_all([
                UserService(id=13, bot_user_id=CUSTOMER, plan_id=1, pg_username="svc13", is_cancelled=True),
                UserService(id=14, bot_user_id=CUSTOMER, plan_id=3, pg_username="svc14"),
                UserService(id=15, bot_user_id=CUSTOMER, pg_username="svc15"),
            ])
            await session.commit()
        offered = {re.search(r'name="service_id" value="(\d+)"', form)[1] for form in await self.forms()}
        self.assertIn("svc13", self.page)
        self.assertEqual(offered, {"11", "12"})

    async def test_a_cancelled_service_is_not_renewed_even_when_it_is_asked_for(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            customer = await session.get(BotUser, CUSTOMER)
            for service_id in (11, 12):
                (await session.get(UserService, service_id)).is_cancelled = True
            await session.commit()
            await session.refresh(customer)
            with patch("app.services.bot_user_admin.admin_renew_service") as renew:
                for asked in (11, None):
                    with self.assertRaises(ValueError):
                        await quick_renew_user(session, customer, service_id=asked, shop_id=None)
            renew.assert_not_called()

    async def test_a_plan_name_is_escaped_in_the_card_and_in_the_question(self) -> None:
        await self.forms()
        self.assertNotIn("<img src=x", self.page)
        self.assertIn("&lt;img src=x", self.page)

    async def test_no_renew_without_the_panel_update_permission(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            if await session.get(BotUser, SHOP) is None:
                session.add(BotUser(id=SHOP, telegram_id=9005, referral_code="s5", role="reseller"))
                await session.flush()
                session.add(ResellerProfile(user_id=SHOP, web_permissions="dashboard"))
            customer = await session.get(BotUser, CUSTOMER)
            customer.reseller_id = SHOP
            for service_id in (11, 12):
                (await session.get(UserService, service_id)).shop_id = SHOP
            await session.commit()
        forms = await self.forms({**SHOP_SESSION, "permissions": ["dashboard"]})
        self.assertIn("svc11", self.page)
        self.assertEqual(forms, [])

    @patch("app.services.user_card.customer_service_actions", return_value={"update": True})
    async def test_renew_stands_in_the_box_of_its_service_and_is_the_main_button_only_when_it_is_due(self, _actions: object) -> None:
        async with async_sessionmaker(self.engine)() as session:
            for service_id, left in ((11, timedelta(hours=20)), (12, timedelta(days=60))):
                service = await session.get(UserService, service_id)
                service.quota_status, service.quota_synced_at = "active", datetime.now(timezone.utc)
                service.quota_expire_at = datetime.now(timezone.utc) + left
            await session.commit()
        forms = {re.search(r'name="service_id" value="(\d+)"', form)[1]: form for form in await self.forms()}
        self.assertEqual({service: "btn-pale" in form for service, form in forms.items()}, {"11": False, "12": True})
        for name in ("svc11", "svc12"):
            box = next(part for part in self.page.split('class="card-rows"') if name in part)
            self.assertIn("/quick-renew", box)

    async def test_the_answer_names_the_renewed_account(self) -> None:
        with (
            patch("app.api.user_pages.staff_user_actions", return_value={"update": True}),
            patch("app.services.bot_user_admin.admin_renew_service"),
            patch("app.api.user_pages.notify_customers"),
        ):
            answer = await self.call(OWNER_SESSION, "POST", f"/users/{CUSTOMER}/quick-renew", data={"service_id": "11", "reason": "درخواست مشتری"})
        said = parse_qs(urlsplit(answer.headers["location"]).query)
        self.assertEqual(said.get("ok"), ["سرویس ماهانه تمدید شد\nsvc11"], said)
        page = (await self.call(OWNER_SESSION, "GET", answer.headers["location"])).text
        self.assertIn('<bdi class="toast-sub">svc11</bdi>', page)
