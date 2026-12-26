"""Emergency service in the bot: the customer's request alerts staff once; only allowed staff decide."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery
from sqlalchemy import select

from app.bot.handlers import service_emergency as handler
from app.db.models import BotChatMessage, BotUser, Order, Plan, ServiceEmergency, Setting, UserService
from app.services.emergency_notices import remove_staff_cards
from app.services.replaceable_notices import KIND_NOTICE, emergency_replace_key
from app.services.service_emergency import reject_emergency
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

    async def test_a_decision_deletes_the_alert_from_every_staff_chat(self) -> None:
        await self.tap(handler.emergency_request, "svc:emgok:10")
        [row] = await self.rows()
        async with self.Session() as session:
            session.add_all(
                BotChatMessage(bot_id=1, chat_id=chat, message_id=7, kind=KIND_NOTICE,
                               sent_at=datetime.now(timezone.utc), replace_key=emergency_replace_key(row.id))
                for chat in (10, 20)
            )
            await session.commit()
        callback = _callback(f"emg:no:{row.id}")
        callback.bot.id = 1
        with patch("app.bot.handlers.cancellation_review.require_bot_owner", AsyncMock(return_value=True)):
            async with self.Session() as session:
                await handler.emergency_decide(callback, session, await session.get(BotUser, 1))
        self.assertEqual((await self.rows())[0].status, "rejected")
        deleted = {c.kwargs["chat_id"] for c in callback.bot.delete_message.await_args_list}
        self.assertEqual(deleted, {10, 20})

    async def test_an_expired_tap_still_tells_the_customer(self) -> None:
        await self.tap(handler.emergency_request, "svc:emgok:10")
        [row] = await self.rows()
        callback = _callback(f"emg:no:{row.id}")
        callback.bot.id = 1
        callback.answer.side_effect = TelegramBadRequest(method=MagicMock(), message="query is too old")
        with patch("app.bot.handlers.cancellation_review.require_bot_owner", AsyncMock(return_value=True)):
            async with self.Session() as session:
                await handler.emergency_decide(callback, session, await session.get(BotUser, 1))
        self.tell_customer.assert_awaited_once()

    async def test_a_request_decided_while_the_alert_goes_out_leaves_no_card(self) -> None:
        async def decided_meanwhile(_bot, _session, row) -> int:
            async with self.Session() as session:
                await reject_emergency(session, row.id, shop_id=None, actor="other")
            return 1

        self.notify_service_emergency.side_effect = decided_meanwhile
        with patch.object(handler, "remove_staff_cards", AsyncMock()) as removed:
            await self.tap(handler.emergency_request, "svc:emgok:10")
        self.assertEqual(removed.await_args.args[1].status, "rejected")

    async def test_a_request_in_review_keeps_its_alerts(self) -> None:
        bot = AsyncMock(id=1)
        async with self.Session() as session:
            await remove_staff_cards(session, ServiceEmergency(id=5, user_id=1, status="review"), bot=bot)
        bot.delete_message.assert_not_awaited()
