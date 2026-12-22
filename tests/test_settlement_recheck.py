"""Staff re-check of a card gateway payment that waits for a person: one shop's payments only, applied once."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import settlement_recheck_bot
from app.bot.settlement_recheck_entries import RECHECK_PREFIX
from app.db.models import PaymentStatus
from app.services import notifications, payment_settlement
from app.services import settlement_recheck as recheck
from app.services.payment_providers import bezanbecard as bbc
from tests import test_bezanbecard_settlement as bbc_tests
from tests.chat_sim import ChatSim

SHOP = 5
STAFF_TG = 7730


class RecheckTests(bbc_tests._Db):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        payment_settlement._recent_psp_checks.clear()
        self.addCleanup(payment_settlement._recent_psp_checks.clear)

    async def _run(self, session, row, order, *, shop: int | None = SHOP):
        answer = AsyncMock(side_effect=order) if isinstance(order, Exception) else AsyncMock(return_value=order)
        payment_settlement._recent_psp_checks.clear()
        with patch.object(bbc, "get_order", answer):
            return await recheck.recheck_settlement(session, settlement_id=int(row.id), shop_id=shop)

    async def test_the_payment_is_applied_once_when_the_gateway_finishes_its_review(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=SHOP)
            row = await self._checkout(session, payment)
            waiting = bbc_tests._order(payment.id, status="needs_review")
            self.assertIs(await self._run(session, row, waiting), recheck.RecheckOutcome.WAITING)
            self.assertEqual(self.reviewed.await_args.kwargs["recheck_settlement_id"], int(row.id))
            for _ in range(2):
                self.assertIs(
                    await self._run(session, row, bbc_tests._order(payment.id)), recheck.RecheckOutcome.SETTLED
                )
            await session.refresh(payment)
        self.assertEqual(payment.status, PaymentStatus.APPROVED.value)
        self.delivered.assert_awaited_once()

    async def test_a_mismatch_is_closed_and_offers_no_second_check(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=SHOP)
            row = await self._checkout(session, payment)
            wrong = bbc_tests._order(payment.id, base=400_000)
            self.assertIs(await self._run(session, row, wrong), recheck.RecheckOutcome.CLOSED)
            await session.refresh(payment)
        self.assertEqual(payment.status, PaymentStatus.PENDING.value)
        self.assertIsNone(self.reviewed.await_args.kwargs["recheck_settlement_id"])

    async def test_another_shop_and_the_platform_do_not_reach_it(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=SHOP)
            row = await self._checkout(session, payment)
            for shop in (None, 1):
                with self.subTest(shop=shop), self.assertRaisesRegex(ValueError, recheck.NOT_FOUND):
                    await self._run(session, row, bbc_tests._order(payment.id), shop=shop)
            await session.refresh(payment)
        self.assertEqual(payment.status, PaymentStatus.PENDING.value)

    async def test_no_answer_changes_nothing_and_a_quick_second_tap_does_not_call_again(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=SHOP)
            row = await self._checkout(session, payment)
            with self.assertRaisesRegex(ValueError, "درگاه پاسخ نداد"):
                await self._run(session, row, bbc.BbcUnreachable(bbc.UNREACHABLE_TEXT))
            answer = AsyncMock()
            with patch.object(bbc, "get_order", answer), self.assertRaisesRegex(ValueError, "چند ثانیه"):
                await recheck.recheck_settlement(session, settlement_id=int(row.id), shop_id=SHOP)
        answer.assert_not_awaited()


class NoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_a_payment_the_gateway_still_reviews_carries_the_button(self) -> None:
        sent = AsyncMock(return_value=1)
        bot = MagicMock()
        bot.session.close = AsyncMock()
        payment = MagicMock(id=3, order_id=None, amount=10, user_id=None)
        with patch.object(notifications, "_dispatch_dual_notify", sent), patch("app.bot.create_bot", return_value=bot):
            for settlement_id in (12, None):
                await notifications.notify_settlement_review(
                    MagicMock(), payment, shop_id=SHOP, reason="r", recheck_settlement_id=settlement_id
                )
        first, second = (call.kwargs["markup"] for call in sent.await_args_list)
        self.assertEqual(first.inline_keyboard[0][0].callback_data, f"{RECHECK_PREFIX}12")
        self.assertIsNone(second)


class TapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.check = AsyncMock(return_value=recheck.RecheckOutcome.WAITING)
        for patcher in (
            patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            patch.object(settlement_recheck_bot, "recheck_settlement", self.check),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(STAFF_TG)
        self.addAsyncCleanup(self.sim.stop)

    async def _tap(self) -> None:
        await self.sim.type("/start")
        await self.sim._tap(self.sim.telegram.visible()[-1], f"{RECHECK_PREFIX}4")

    async def test_the_shop_comes_from_the_bot(self) -> None:
        await self.sim.start_shop(staff=True)
        await self._tap()
        self.assertEqual(self.check.await_args.kwargs, {"settlement_id": 4, "shop_id": 900})

    async def test_the_owner_checks_platform_payments(self) -> None:
        await self.sim.start()
        await self._tap()
        self.assertEqual(self.check.await_args.kwargs, {"settlement_id": 4, "shop_id": None})

    async def test_staff_without_the_payment_permission_are_refused(self) -> None:
        await self.sim.start_shop(staff=True)
        await self.sim.grant_shop("dashboard,tickets")
        await self._tap()
        self.check.assert_not_awaited()

    async def test_a_customer_is_refused(self) -> None:
        await self.sim.start_shop(staff=False)
        await self._tap()
        self.check.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
