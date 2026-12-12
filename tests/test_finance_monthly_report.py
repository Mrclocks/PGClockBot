"""Monthly finance report: only on the first of a month, once per desk and month, only the desk's rows."""

from __future__ import annotations

import asyncio
import io
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from openpyxl import load_workbook
from sqlalchemy import update

from app.db.models import BotUser, Order, Setting
from app.services import finance_monthly_report as monthly
from app.services.finance_monthly_report import claim_month, deliver_monthly_reports, month_to_report
from app.services.users import clear_settings_cache
from tests.postgres_support import PostgresTestCase, add_shop_users

FIRST = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)  # 13:00 in Tehran on 1 Dec
SHOP = 7


class MonthlyReportTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add_all([BotUser(id=1, telegram_id=1001, referral_code="c1"),
                             Setting(key="finance_monthly_report_enabled", value="1"),
                             Setting(key="admin_daily_report_hour", value="9")])
            await session.flush()
            november = datetime(2026, 11, 15, tzinfo=timezone.utc)
            session.add_all([Order(id=1, user_id=1, amount=100, status="delivered", created_at=november),
                             Order(id=2, user_id=1, amount=200, status="delivered", created_at=FIRST),
                             Order(id=3, user_id=1, amount=300, status="delivered", reseller_id=SHOP, created_at=november)])
            await session.commit()
        settings = patch.object(monthly, "get_settings", return_value=MagicMock(admin_ids=[501]))
        settings.start()
        self.addCleanup(settings.stop)

    async def run_once(self, now: datetime = FIRST) -> AsyncMock:
        bot = MagicMock(send_document=AsyncMock())
        with patch.object(monthly, "SEND_PAUSE_SECONDS", 0):
            async with self.Session() as session:
                await deliver_monthly_reports(session, bot, now=now)
        return bot.send_document

    def test_only_the_first_day_of_a_month(self) -> None:
        self.assertIsNone(month_to_report(datetime(2026, 12, 2, 9, tzinfo=timezone.utc)))
        month = month_to_report(FIRST)
        self.assertEqual((month.key, month.first.isoformat(), month.last.isoformat()), ("2026-11", "2026-11-01", "2026-11-30"))

    async def test_last_months_platform_rows_go_out_once(self) -> None:
        sent = await self.run_once()
        sent.assert_awaited_once()
        book = load_workbook(io.BytesIO(sent.await_args.args[1].data))
        self.assertEqual([row[0].value for row in book.worksheets[0].iter_rows(min_row=2)], [1])
        self.assertEqual(len(book.worksheets), 3)
        self.assertFalse((await self.run_once()).await_count, "a second run sends nothing")

    async def test_off_or_before_the_hour_sends_nothing(self) -> None:
        early = datetime(2026, 11, 30, 21, tzinfo=timezone.utc)  # 00:30 on 1 Dec in Tehran, before 09:00
        self.assertFalse((await self.run_once(early)).await_count)
        async with self.Session() as session:
            await session.execute(update(Setting).where(Setting.key == "finance_monthly_report_enabled").values(value="0"))
            await session.commit()
        clear_settings_cache()
        self.assertFalse((await self.run_once()).await_count)

    async def test_concurrent_claims_let_one_run_through(self) -> None:
        async def claim() -> bool:
            async with self.Session() as session:
                return await claim_month(session, None, "2026-11")

        self.assertEqual(sorted(await asyncio.gather(*(claim() for _ in range(4)))), [False, False, False, True])
        async with self.Session() as session:
            self.assertTrue(await claim_month(session, SHOP, "2026-11"), "each desk has its own marker")
            self.assertTrue(await claim_month(session, None, "2026-12"), "a new month is claimed again")
