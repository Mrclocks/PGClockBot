"""Finance export in the bot: only the Owner or a permitted shop operator gets a file, with their own rows only."""

from __future__ import annotations

import io
import unittest
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from openpyxl import load_workbook
from sqlalchemy import func, select

from app.bot.handlers import finance_export_bot as handler
from app.db.models import BotUser, Order, ShopStaffAction
from app.services.finance_export import period_dates
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 7


def _callback(data: str) -> MagicMock:
    callback = MagicMock(data=data, answer=AsyncMock())
    callback.message = MagicMock(answer_document=AsyncMock(), answer=AsyncMock())
    return callback


class PeriodTests(unittest.TestCase):
    def test_quick_periods(self) -> None:
        today = date(2026, 12, 2)
        self.assertEqual(period_dates("7", today), ("2026-11-26", "2026-12-02"))
        self.assertEqual(period_dates("m", today), ("2026-12-01", "2026-12-02"))
        self.assertEqual(period_dates("pm", today), ("2026-11-01", "2026-11-30"))
        with self.assertRaises(ValueError):
            period_dates("year", today)


class BotExportTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP)
        now = datetime.now(timezone.utc)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add_all([Order(id=1, user_id=1, amount=100, status="delivered", created_at=now),
                             Order(id=2, user_id=1, amount=200, status="delivered", reseller_id=SHOP, created_at=now)])
            await session.commit()

    async def send(self, scope: tuple[bool, int | None]) -> MagicMock:
        callback = _callback("fxp:p:orders:7")
        with patch.object(handler, "review_scope", AsyncMock(return_value=scope)):
            async with self.Session() as session:
                await handler.export_send(callback, session, await session.get(BotUser, 1))
        return callback

    async def audits(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(ShopStaffAction)) or 0)

    async def test_owner_gets_platform_rows_and_a_shop_its_own(self) -> None:
        for scope, expected in (((True, None), [1]), ((True, SHOP), [2])):
            callback = await self.send(scope)
            document = callback.message.answer_document.await_args.args[0]
            sheet = load_workbook(io.BytesIO(document.data)).active
            self.assertEqual([row[0].value for row in sheet.iter_rows(min_row=2)], expected)
        self.assertEqual(await self.audits(), 2)

    async def test_without_permission_nothing_is_built_or_sent(self) -> None:
        callback = await self.send((False, None))
        callback.message.answer_document.assert_not_awaited()
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual(await self.audits(), 0)

    async def test_the_dataset_permission_is_asked_for(self) -> None:
        scope = AsyncMock(return_value=(True, SHOP))
        with patch.object(handler, "review_scope", scope):
            async with self.Session() as session:
                await handler.export_send(_callback("fxp:p:payments:30"), session, await session.get(BotUser, 1))
        self.assertEqual(scope.await_args.kwargs["permissions"], ("finance_export", "payments"))
