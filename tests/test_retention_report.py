"""Renewal income and lost customers, from one shop's delivered orders only."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, Plan
from app.services.retention_report import RetentionReport, retention_lines, retention_report
from tests.postgres_support import scoped_async_engine

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
SHOP, OTHER_SHOP = 10, 20
MONTHLY, UNLIMITED, TRIAL = 1, 2, 3


class RetentionReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        engine = scoped_async_engine()
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.session.close)
        self.session.add_all([
            *(BotUser(id=i, telegram_id=i * 100, referral_code=f"u{i}", is_demo=i == 9) for i in (*range(1, 10), SHOP, OTHER_SHOP)),
            Plan(id=MONTHLY, name="ماهانه", price=100, duration_days=30, data_limit_gb=10),
            Plan(id=UNLIMITED, name="نامحدود", price=100, duration_days=0, data_limit_gb=10),
            Plan(id=TRIAL, name="تست", price=0, duration_days=1, data_limit_gb=1, is_trial=True),
        ])
        await self.session.commit()

    async def order(self, user: int, days_ago: int, *, amount: int = 100, note: str | None = None,
                    plan: int = MONTHLY, shop: int | None = SHOP, status: str = "delivered") -> None:
        at = NOW - timedelta(days=days_ago)
        self.session.add(Order(user_id=user, plan_id=plan, amount=amount, note=note, reseller_id=shop, status=status,
                               created_at=at, delivered_at=at if status == "delivered" else None))
        await self.session.commit()

    async def report(self, shop: int | None = SHOP) -> RetentionReport:
        return await retention_report(self.session, shop_id=shop, now=NOW)

    async def test_a_shop_without_sales_has_no_rate(self) -> None:
        report = await self.report()
        self.assertEqual((report["renewal_amount"], report["due_customers"], report["churn_pct"]), (0, 0, None))

    async def test_renewal_income_is_compared_with_the_month_before(self) -> None:
        await self.order(1, 5, amount=300, note="renew:7")
        await self.order(2, 5, amount=100)
        await self.order(1, 40, amount=200, note="renew:7")
        await self.order(3, 5, amount=900, note="renew:8", status="cancelled")
        await self.order(9, 5, amount=900, note="renew:9")
        report = await self.report()
        self.assertEqual((report["renewal_amount"], report["renewal_count"]), (300, 1))
        self.assertEqual((report["renewal_change_pct"], report["renewal_share_pct"]), (50, 75))

    async def test_a_customer_is_lost_only_when_nothing_runs_past_the_window(self) -> None:
        await self.order(1, 50)  # ended 20 days ago, never came back
        await self.order(2, 50)
        await self.order(2, 18, note="renew:2")  # renewed
        await self.order(3, 50)
        await self.order(3, 45, plan=UNLIMITED)  # has a service without an end
        await self.order(4, 34)  # ended 4 days ago: still inside the grace days
        await self.order(5, 50)
        await self.order(5, 10, note="svc_addon:5")  # a pack is not a renewal
        await self.order(6, 20, plan=TRIAL, amount=0)
        report = await self.report()
        self.assertEqual((report["due_customers"], report["lost_customers"], report["churn_pct"]), (4, 2, 50))

    async def test_another_shop_never_shows_up(self) -> None:
        await self.order(1, 50, shop=OTHER_SHOP)
        await self.order(2, 5, shop=OTHER_SHOP, note="renew:1")
        await self.order(3, 5, shop=None, note="renew:1")
        report = await self.report()
        self.assertEqual((report["renewal_amount"], report["due_customers"]), (0, 0))
        self.assertEqual((await self.report(OTHER_SHOP))["lost_customers"], 1)

    async def test_the_bot_shows_a_dash_when_there_is_no_rate(self) -> None:
        self.assertIn("(—)", retention_lines(await self.report(), "تومان")[-1][1])
        self.assertEqual(retention_lines(None, "تومان"), [])


if __name__ == "__main__":
    unittest.main()
