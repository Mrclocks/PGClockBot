"""The plan suggested at renewal: from the usage of the period, same length and category, and off by default."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, Plan, UserService
from app.services import renewal_suggestion as module
from app.services.renewal_suggestion import GIB, renewal_suggestion, suggest_plan, used_days
from app.services.renewal_suggestion_settings import SUGGESTION_KEY
from app.services.service_renewals import renewal_choices
from tests.postgres_support import scoped_async_engine

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
ON = {SUGGESTION_KEY: "1"}


def plan(plan_id: int, gb: float | None, price: int, *, days: int = 30, category: int | None = 1) -> SimpleNamespace:
    return SimpleNamespace(id=plan_id, name=f"p{plan_id}", data_limit_gb=gb, price=price, duration_days=days, category_id=category)


SMALL, CURRENT, BIG, UNLIMITED = plan(1, 20, 80), plan(2, 50, 100), plan(3, 100, 180), plan(4, None, 300)
CATALOG = [SMALL, CURRENT, BIG, UNLIMITED, plan(5, 500, 10, days=90), plan(6, 500, 10, category=2)]


def suggested(used_gb: float, *, days: int = 30, plans: list | None = None, current: int = 2) -> int | None:
    choices = renewal_choices(plans or CATALOG, [], current_plan_id=current)
    found = suggest_plan(choices, used_gb=used_gb, days=days)
    return found.plan.id if found else None


class SuggestPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        price = patch.object(module, "sale_price", side_effect=lambda item: item.price)
        price.start()
        self.addCleanup(price.stop)

    def test_the_cheapest_plan_that_covers_the_usage_is_chosen(self) -> None:
        for used, days, expected in (
            (10, 30, 1),  # a smaller plan is enough
            (40, 30, None),  # the current plan fits
            (50, 30, 3),  # all of it was used, so the margin asks for more
            (50, 10, 4),  # used up in ten days: only the unlimited plan covers a month
        ):
            with self.subTest(used=used, days=days):
                self.assertEqual(suggested(used, days=days), expected)

    def test_another_length_or_category_is_never_suggested(self) -> None:
        self.assertIsNone(suggested(50, plans=[CURRENT, *CATALOG[4:]]))

    def test_no_suggestion_without_usage_or_without_a_comparable_plan(self) -> None:
        self.assertIsNone(suggested(0))
        self.assertIsNone(suggested(10, current=99))
        self.assertIsNone(suggested(10, plans=[plan(2, 50, 100, days=0), SMALL]))

    def test_the_period_ends_when_the_volume_ran_out(self) -> None:
        start = NOW - timedelta(days=30)
        self.assertEqual(used_days(start, now=NOW, ends=(None, start + timedelta(days=10))), 10)
        self.assertEqual(used_days(start, now=NOW, ends=(start + timedelta(days=20), None)), 20)
        self.assertEqual(used_days(start, now=NOW, ends=(None, start - timedelta(days=1))), 30)
        self.assertIsNone(used_days(NOW - timedelta(days=3), now=NOW, ends=(None, None)))


class SuggestionForServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        engine = scoped_async_engine()
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.session.close)
        plans = [Plan(id=1, name="کم", price=80, data_limit_gb=20, duration_days=30),
                 Plan(id=2, name="ماهانه", price=100, data_limit_gb=50, duration_days=30)]
        self.service = UserService(id=7, bot_user_id=1, plan_id=2, pg_username="u7", created_at=NOW - timedelta(days=300))
        self.session.add_all([BotUser(id=1, telegram_id=100, referral_code="u1"), *plans])
        await self.session.flush()
        self.session.add(self.service)
        await self.session.flush()
        self.session.add(Order(user_id=1, plan_id=2, amount=100, status="delivered", service_id=7, note="renew:7",
                               created_at=NOW - timedelta(days=20), delivered_at=NOW - timedelta(days=20)))
        await self.session.commit()
        self.choices = renewal_choices(plans, [], current_plan_id=2)

    async def suggest(self, info: object, ui: dict | None = None) -> int | None:
        read = info if callable(info) else AsyncMock(return_value=info)
        found = await renewal_suggestion(self.session, self.service, self.choices, ON if ui is None else ui, read_info=read, now=NOW)
        return found.plan.id if found else None

    async def test_only_the_usage_since_the_last_renewal_counts(self) -> None:
        self.service.period_used_baseline_bytes = 500 * GIB
        info = {"used_traffic": 505 * GIB, "data_limit": 550 * GIB}
        self.assertEqual(await self.suggest(info), 1)

    async def test_the_panel_is_not_asked_while_the_switch_is_off(self) -> None:
        read = AsyncMock(return_value={"used_traffic": GIB, "data_limit": 50 * GIB})
        self.assertIsNone(await self.suggest(read, ui={}))
        read.assert_not_awaited()

    async def test_an_unreadable_or_slow_panel_only_means_no_suggestion(self) -> None:
        async def slow(_service: object) -> dict:
            await asyncio.sleep(5)
            return {}

        self.assertIsNone(await self.suggest({"error": "upstream_unavailable"}))
        self.assertIsNone(await self.suggest({"used_traffic": GIB, "data_limit_reset_strategy": "month"}))
        with patch.object(module, "READ_TIMEOUT_SECONDS", 0.01):
            self.assertIsNone(await self.suggest(slow))


if __name__ == "__main__":
    unittest.main()
