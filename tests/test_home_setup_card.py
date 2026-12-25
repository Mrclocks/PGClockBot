"""«راه‌اندازی» on the owner's home page: its steps come from the shop's real state and it leaves once it is done."""

from __future__ import annotations

import json
import re
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Order, Plan
from app.services.setup_steps import ShopFacts, build_setup_card, load_setup_card
from app.services.users import set_setting
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

UP, DOWN = {"ok": True, "username": "shop_bot"}, {"ok": False, "error": "توکن ربات اشتباه است."}
NEW = ShopFacts(has_plan=False, has_delivered_order=False, has_paid_order=False)
CARDS = {"payment_cards": json.dumps([{"id": "a", "number": "6037991234567890", "holder": "x", "enabled": True, "sort": 0}])}


def ticks(card) -> dict[str, bool]:
    return {step.key: step.done for step in card.steps}


class SetupStepTests(unittest.TestCase):
    def test_a_new_shop_has_every_step_open_and_each_leads_to_its_page(self) -> None:
        card = build_setup_card(NEW, {"pay_card_enabled": "1"}, bot=DOWN, pg={"ok": False})
        self.assertEqual(ticks(card), dict.fromkeys(("bot", "pg", "payment", "plan", "order"), False))
        self.assertEqual([step.href for step in card.steps], [
            "/settings?tab=bot", "/settings?tab=bot", "/finance?tab=orders&settings=payment", "/plans", "/finance?tab=orders"])
        self.assertEqual(card.steps[0].hint, "توکن ربات اشتباه است.", "the reason is told here, not in a second warning")

    def test_a_step_is_ticked_by_what_the_shop_has(self) -> None:
        facts = ShopFacts(has_plan=True, has_delivered_order=False, has_paid_order=False)
        card = build_setup_card(facts, {"pay_card_enabled": "1", **CARDS}, bot=UP, pg={"ok": True})
        self.assertEqual(card.open_keys, {"order"})
        self.assertEqual(card.done, 4)
        self.assertEqual(card.steps[-1].href, "https://t.me/shop_bot")

    def test_a_card_that_is_switched_off_takes_no_payment_but_an_online_gateway_does(self) -> None:
        facts = ShopFacts(has_plan=True, has_delivered_order=False, has_paid_order=False)
        off = build_setup_card(facts, {"pay_card_enabled": "0", **CARDS}, bot=UP, pg=UP)
        online = build_setup_card(facts, {"pay_card_enabled": "0", "pay_psp_enabled": "1"}, bot=UP, pg=UP)
        self.assertIn("payment", off.open_keys)
        self.assertNotIn("payment", online.open_keys)

    def test_an_unanswered_check_is_neither_done_nor_an_error(self) -> None:
        card = build_setup_card(NEW, {"x": "1"}, bot={"ok": None, "unchecked": True}, pg=UP)
        self.assertFalse(card.steps[0].done)
        self.assertEqual(card.steps[0].hint, "هنوز بررسی نشده است.")

    def test_a_working_shop_never_sees_it_even_while_its_bot_is_down(self) -> None:
        facts = ShopFacts(has_plan=True, has_delivered_order=True, has_paid_order=True)
        self.assertIsNone(build_setup_card(facts, {"x": "1"}, bot=DOWN, pg=DOWN))


class SetupCardPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        for target, value in (
            ("app.api.home_pages.SessionLocal", self.sessions),
            ("app.api.home_pages._safe_pg_health", AsyncMock(return_value={"ok": True, "version": "1"})),
            ("app.services.home_overview.check_bot_connection", AsyncMock(return_value=dict(DOWN))),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def home(self, who: dict = OWNER_SESSION) -> str:
        response = await self.call(who, "GET", "/home/body")
        self.assertEqual(response.status_code, 200)
        return response.text

    async def finish(self, *, shop: int | None = None) -> None:
        async with self.sessions() as session:
            session.add_all([BotUser(id=50, telegram_id=5050, referral_code="c50"), Plan(id=1, name="ماهانه", price=1)])
            await session.flush()
            session.add(Order(user_id=50, plan_id=1, amount=1, status="delivered", payment_method="card", reseller_id=shop))
            await session.commit()

    async def test_the_card_names_the_problem_and_the_warning_does_not_repeat_it(self) -> None:
        page = await self.home()
        self.assertIn('id="home-setup-title">راه‌اندازی · ۱ از ۵</h2>', page)
        self.assertIn('<a class="hub-row" href="/plans">', page)
        self.assertNotIn("پاسارگارد: ", page)
        self.assertNotIn("ربات تلگرام: توکن ربات اشتباه است.", page)

    async def test_hiding_it_brings_the_plain_warning_back_and_survives_an_inbox_visit(self) -> None:
        hidden = await self.call(OWNER_SESSION, "POST", "/inbox/dismiss",
                                 data={"alert_key": "home_setup", "mode": "forever", "return_to": "/home"})
        self.assertEqual(hidden.status_code, 303)
        await self.call(OWNER_SESSION, "GET", "/inbox")
        page = await self.home()
        self.assertNotIn("home-setup-title", page)
        self.assertIn("ربات تلگرام: توکن ربات اشتباه است.", page)

    async def test_the_first_delivered_paid_order_ends_it(self) -> None:
        await self.finish()
        self.assertNotIn("home-setup-title", await self.home())

    async def test_another_shops_sale_does_not_tick_the_platforms_steps(self) -> None:
        async with self.sessions() as session:
            session.add(BotUser(id=60, telegram_id=6060, referral_code="c60", role="reseller"))
            await session.commit()
        await self.finish(shop=60)
        page = await self.home()
        self.assertIn("راه‌اندازی · ۲ از ۵", page)
        self.assertRegex(page, re.compile(r'target="_blank"|href="/finance\?tab=orders">'))

    async def test_only_the_owner_has_the_card(self) -> None:
        response = await self.call(SHOP_SESSION, "GET", "/home/body")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("home-setup-title", response.text)

    async def test_unread_settings_show_no_card(self) -> None:
        async with self.sessions() as session:
            self.assertIsNone(await load_setup_card(session, {}, {}, bot=UP, pg=UP))
            await set_setting(session, "pay_card_enabled", "1")
