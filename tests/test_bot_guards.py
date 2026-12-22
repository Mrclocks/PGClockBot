"""The bot drops flooding updates and only accepts a Stars checkout for the customer's own pending payment."""

from __future__ import annotations

import unittest
from collections import OrderedDict
from unittest.mock import MagicMock, patch

from aiogram.methods import AnswerPreCheckoutQuery, SendInvoice
from aiogram.types import PreCheckoutQuery, Update
from sqlalchemy import select

from app.bot.middlewares import RATE_LIMIT_NOTICE, RATE_LIMIT_TOAST
from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentMethod, PaymentStatus, Setting
from app.services.users import clear_settings_cache
from tests.chat_sim import ChatSim, Shown
from tests.postgres_support import add_rows

CUSTOMER_TG = 6401
STARS = PaymentMethod.STARS.value
PENDING = PaymentStatus.PENDING.value


class GuardedChatCase:
    """Mixin: one customer chat on the platform bot with the flood limiter under test control."""

    limited: MagicMock

    async def open_chat(self) -> ChatSim:
        self.limited = MagicMock(return_value=False)
        patcher = patch("app.bot.middlewares._rate_limited", self.limited)
        patcher.start()
        self.addCleanup(patcher.stop)
        sim = ChatSim(CUSTOMER_TG, name="Customer")
        await sim.start(owner=False)
        self.addAsyncCleanup(sim.stop)
        return sim


class RateLimitTests(GuardedChatCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = await self.open_chat()

    async def test_a_message_within_the_limit_is_answered(self) -> None:
        await self.sim.type("/start")
        self.assertTrue(any(shown.from_bot for shown in self.sim.telegram.visible()))

    async def test_a_flood_of_messages_is_dropped_with_one_notice(self) -> None:
        self.enterContext(patch("app.bot.middlewares._last_notice", OrderedDict()))
        self.limited.return_value = True
        for _ in range(3):
            await self.sim.type("/start")
        answers = [shown.text for shown in self.sim.telegram.visible() if shown.from_bot]
        self.assertEqual(answers, [RATE_LIMIT_NOTICE])

    async def test_a_flooding_tap_gets_only_a_short_toast(self) -> None:
        self.limited.return_value = True
        await self.sim._tap(Shown(999, True, "menu"), "menu:main")
        self.assertEqual(self.sim.telegram.alerts, [RATE_LIMIT_TOAST])
        self.assertFalse(any(shown.from_bot for shown in self.sim.telegram.visible() if shown.message_id != 999))


class StarsCheckoutTests(GuardedChatCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = await self.open_chat()
        await self.sim.type("/start")
        async with self.sim.Session() as session:
            customer_id = await session.scalar(select(BotUser.id).where(BotUser.telegram_id == CUSTOMER_TG))
            await add_rows(session, [
                BotUser(id=500, telegram_id=6402, referral_code="other"),
                Payment(id=1, user_id=customer_id, amount=100, method=STARS, status=PENDING),
                Payment(id=2, user_id=500, amount=100, method=STARS, status=PENDING),
                Payment(id=3, user_id=customer_id, amount=100, method=PaymentMethod.CARD.value, status=PENDING),
                Payment(id=4, user_id=customer_id, amount=100, method=STARS,
                        status=PaymentStatus.APPROVED.value),
            ])
            await session.commit()

    async def checkout(self, payload: str, *, total: int = 50) -> AnswerPreCheckoutQuery:
        query = PreCheckoutQuery(id="q1", from_user=self.sim.person, currency="XTR",
                                 total_amount=total, invoice_payload=payload)
        await self.sim._feed(Update(update_id=next(self.sim.update_ids), pre_checkout_query=query))
        return [r for r in self.sim.telegram.requests if isinstance(r, AnswerPreCheckoutQuery)][-1]

    async def test_the_customers_own_pending_payment_is_accepted(self) -> None:
        self.assertTrue((await self.checkout("stars:1:50")).ok)

    async def test_any_other_payment_is_refused(self) -> None:
        cases = {"another customer's": "stars:2", "a card": "stars:3", "an approved": "stars:4",
                 "a missing": "stars:99", "a malformed": "stars:x", "a foreign": "card:1"}
        for label, payload in cases.items():
            with self.subTest(payment=label):
                self.assertFalse((await self.checkout(payload)).ok)

    async def test_a_changed_amount_is_refused(self) -> None:
        self.assertFalse((await self.checkout("stars:1:50", total=1)).ok)


class StarsInvoiceTests(GuardedChatCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = await self.open_chat()
        await self.sim.type("/start")
        async with self.sim.Session() as session:
            customer_id = await session.scalar(select(BotUser.id).where(BotUser.telegram_id == CUSTOMER_TG))
            await add_rows(session, [
                Setting(key="pay_stars_enabled", value="1"),
                Setting(key="stars_toman_per_star", value="500"),
                Order(id=70, user_id=customer_id, amount=10_000, status=OrderStatus.PENDING.value),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def test_the_invoice_names_the_amount_the_checkout_must_match(self) -> None:
        await self.sim._tap(Shown(998, True, "pay"), "pay:stars:70")
        invoice = next(r for r in self.sim.telegram.requests if isinstance(r, SendInvoice))
        stars = invoice.prices[0].amount
        self.assertEqual(stars, 20)
        self.assertTrue(invoice.payload.endswith(f":{stars}"), invoice.payload)
        checkout = StarsCheckoutTests.checkout
        self.assertTrue((await checkout(self, invoice.payload, total=stars)).ok)
        self.assertFalse((await checkout(self, invoice.payload, total=stars - 1)).ok)
