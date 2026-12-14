"""Emergency service in the bot: the customer's request alerts staff once; only allowed staff decide."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import CallbackQuery
from sqlalchemy import select

from app.bot.handlers import service_emergency as handler
from app.db.models import BotUser, Order, Plan, ServiceEmergency, Setting, UserService
from app.services.users import clear_settings_cache
from tests.postgres_support import PostgresTestCase
from tests.test_service_emergency import FakePanel


def _callback(data: str) -> MagicMock:
    callback = MagicMock(spec=CallbackQuery)
    callback.data = data
    callback.answer = AsyncMock()
    callback.bot = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    return callback


class EmergencyBotTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=1001, referral_code="c1"),
                BotUser(id=2, telegram_id=1002, referral_code="c2"),
                Plan(id=1, name="m", price=100_000, duration_days=30, data_limit_gb=10),
                Setting(key="service_emergency_enabled", value="1"),
                Setting(key="service_emergency_plans", value="all"),
            ])
            await session.flush()
            session.add_all([
                Order(id=1, user_id=1, plan_id=1, amount=100_000, status="delivered"),
                UserService(id=10, bot_user_id=1, plan_id=1, pg_user_id=500, pg_username="<a>", remark="order:1"),
            ])
            await session.commit()
        self.panel = FakePanel()
        for target, value in (
            ("app.services.service_emergency.get_pg", MagicMock(return_value=self.panel)),
            ("app.bot.handlers.service_emergency.notify_service_emergency", AsyncMock(return_value=1)),
            ("app.bot.handlers.service_emergency.tell_customer", AsyncMock()),
            ("app.bot.handlers.service_emergency.safe_edit_text", AsyncMock()),
        ):
            patcher = patch(target, value)
            setattr(self, target.rsplit(".", 1)[1], patcher.start())
            self.addCleanup(patcher.stop)

    async def tap(self, fn, data: str, user_id: int = 1, **kw) -> MagicMock:
        callback = _callback(data)
        async with self.Session() as session:
            await fn(callback, session, await session.get(BotUser, user_id), **kw)
        return callback

    async def rows(self) -> list[ServiceEmergency]:
        async with self.Session() as session:
            return list(await session.scalars(select(ServiceEmergency)))

    async def test_request_waits_for_staff_and_alerts_them_once(self) -> None:
        await self.tap(handler.emergency_request, "svc:emgok:10")
        [row] = await self.rows()
        self.assertEqual(row.status, "pending")
        self.notify_service_emergency.assert_awaited_once()
        again = await self.tap(handler.emergency_request, "svc:emgok:10")
        self.assertTrue(again.answer.await_args.kwargs.get("show_alert"))
        self.notify_service_emergency.assert_awaited_once()

    async def test_another_customer_cannot_ask_for_this_service(self) -> None:
        callback = await self.tap(handler.emergency_request, "svc:emgok:10", user_id=2)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual(await self.rows(), [])

    async def test_a_customer_cannot_approve_their_own_request(self) -> None:
        await self.tap(handler.emergency_request, "svc:emgok:10")
        [row] = await self.rows()
        with patch("app.bot.handlers.cancellation_review.require_bot_owner", AsyncMock(return_value=False)):
            callback = await self.tap(handler.emergency_decide, f"emg:ok:{row.id}")
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual((await self.rows())[0].status, "pending")
        self.assertEqual(self.panel.writes, [])

    async def test_the_owner_approves_from_the_alert_and_the_customer_is_told(self) -> None:
        await self.tap(handler.emergency_request, "svc:emgok:10")
        [row] = await self.rows()
        with patch("app.bot.handlers.cancellation_review.require_bot_owner", AsyncMock(return_value=True)):
            await self.tap(handler.emergency_decide, f"emg:ok:{row.id}")
        self.assertEqual((await self.rows())[0].status, "applied")
        self.tell_customer.assert_awaited_once()
        self.assertEqual(len(self.panel.writes), 1)
