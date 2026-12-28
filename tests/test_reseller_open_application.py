"""An open agency application is shown with what can still be done about it, and never blocks its customer for nothing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import func, select

from app.bot.handlers import reseller, reseller_open_application as screens
from app.db.models import BotUser, Order, Payment, ResellerApplication, ResellerPlan
from app.services.reseller_open_application import open_application
from app.services.resellers import create_application
from tests.postgres_support import PostgresTestCase

NAME = "<b>طلایی</b>"
CARD_ON = {"menu_order": "reseller_apply", "pay_card_enabled": "1"}


class OpenApplicationCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                BotUser(id=7, telegram_id=77, role="user", referral_code="r7"),
                BotUser(id=8, telegram_id=88, role="user", referral_code="r8"),
                ResellerPlan(id=1, name=NAME, price=900_000, billing_mode="fixed", included_gb=10, pg_group_ids="1"),
            ])
            await session.commit()
        self.shown = AsyncMock()
        self.pay = AsyncMock()
        for target, value in (("present_inline_only", self.shown), ("present_order_pay", self.pay), ("safe_edit_text", self.shown)):
            patcher = patch.object(screens, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def apply(self, user_id: int = 7) -> int:
        async with self.Session() as session:
            user, plan = await session.get(BotUser, user_id), await session.get(ResellerPlan, 1)
            _app, order = await create_application(session, user=user, plan=plan)
            return int(order.id)

    async def found(self, user_id: int = 7):
        async with self.Session() as session:
            return await open_application(session, user_id)

    async def pays(self, order_id: int, **fields: object) -> None:
        async with self.Session() as session:
            session.add(Payment(order_id=order_id, user_id=7, amount=900_000, **{"method": "card", "status": "pending", **fields}))
            await session.commit()

    async def tap(self, handler, data: str, user_id: int = 7, **more: object) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        async with self.Session() as session:
            await handler(callback, session, await session.get(BotUser, user_id), **more)
        return callback

    async def status(self) -> str:
        async with self.Session() as session:
            return str(await session.scalar(select(ResellerApplication.status).order_by(ResellerApplication.id.desc()).limit(1)))


class WhatIsLeftToDoTests(OpenApplicationCase):
    async def test_unpaid_offers_payment_and_cancel(self) -> None:
        self.assertIsNone(await self.found())
        order_id = await self.apply()
        found = await self.found()
        self.assertEqual((found.order_id, found.may_cancel, found.amount), (order_id, True, 900_000))
        buttons = [b.callback_data for row in screens.application_markup(found, {}).inline_keyboard for b in row]
        self.assertEqual(buttons, [screens.PAY_CALLBACK, f"{screens.CANCEL_PREFIX}{order_id}", "menu:home"])
        self.assertNotIn(NAME, screens.application_text(found))
        self.assertIsNone(await self.found(8), "another customer sees nothing of it")

    async def test_a_sent_receipt_leaves_only_the_status(self) -> None:
        order_id = await self.apply()
        await self.pays(order_id, receipt_file_id="f")
        found = await self.found()
        self.assertEqual((found.order_id, found.may_cancel), (None, False))
        self.assertIn("در حال بررسی", screens.application_text(found))

    async def test_an_online_payment_still_open_can_be_repeated_but_not_cancelled(self) -> None:
        order_id = await self.apply()
        await self.pays(order_id, method="gateway")
        found = await self.found()
        self.assertEqual((found.order_id, found.may_cancel), (order_id, False))

    async def test_a_dead_order_frees_the_customer(self) -> None:
        order_id = await self.apply()
        async with self.Session() as session:
            (await session.get(Order, order_id)).status = "cancelled"
            await session.commit()
        self.assertIsNone(await self.found())
        self.assertEqual(await self.status(), "cancelled")


class ScreenTests(OpenApplicationCase):
    async def test_cancel_ends_only_the_customers_own_application(self) -> None:
        order_id = await self.apply()
        refused = await self.tap(screens.confirm_cancel, f"{screens.CONFIRM_PREFIX}{order_id}", 8)
        self.assertTrue(refused.answer.await_args.kwargs["show_alert"])
        self.assertEqual(await self.status(), "pending_payment")
        await self.tap(screens.confirm_cancel, f"{screens.CONFIRM_PREFIX}{order_id}")
        self.assertEqual(await self.status(), "cancelled")
        again = await self.tap(screens.confirm_cancel, f"{screens.CONFIRM_PREFIX}{order_id}")
        self.assertTrue(again.answer.await_args.kwargs["show_alert"])
        await self.apply()

    async def test_a_receipt_sent_before_the_answer_stops_the_cancel(self) -> None:
        order_id = await self.apply()
        await self.pays(order_id, receipt_file_id="f")
        await self.tap(screens.confirm_cancel, f"{screens.CONFIRM_PREFIX}{order_id}")
        self.assertEqual(await self.status(), "pending_payment")

    async def test_pay_opens_the_same_order(self) -> None:
        order_id = await self.apply()
        with patch.object(screens, "get_all_settings", AsyncMock(return_value=CARD_ON)):
            await self.tap(screens.pay_open_application, screens.PAY_CALLBACK, state=MagicMock())
        self.assertEqual(self.pay.await_args.args[3], order_id)
        with patch.object(screens, "get_all_settings", AsyncMock(return_value={"pay_wallet_enabled": "0"})), \
                patch.object(screens.kb, "any_checkout_method_enabled", return_value=False):
            closed = await self.tap(screens.pay_open_application, screens.PAY_CALLBACK, state=MagicMock())
        self.assertTrue(closed.answer.await_args.kwargs["show_alert"])
        self.assertEqual(self.pay.await_count, 1)

    async def test_the_menu_shows_it_instead_of_the_plans(self) -> None:
        await self.apply()
        with patch.object(reseller, "get_all_settings", AsyncMock(return_value=CARD_ON)):
            await self.tap(reseller.resapply_home, "resapply:home")
        self.assertIn("هنوز پرداخت نشده", self.shown.await_args.kwargs["text"])

    async def test_without_a_payment_method_nothing_is_registered(self) -> None:
        callback = MagicMock(data="x", answer=AsyncMock(), message=MagicMock())
        async with self.Session() as session:
            with patch.object(reseller.kb, "any_checkout_method_enabled", return_value=False):
                done = await reseller.submit_reseller_application(
                    callback, session, await session.get(BotUser, 7), SimpleNamespace(), plan_id=1, requested_username=None,
                )
            self.assertFalse(done)
            self.assertEqual(await session.scalar(select(func.count()).select_from(ResellerApplication)), 0)
