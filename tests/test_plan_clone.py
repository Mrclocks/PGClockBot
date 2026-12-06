"""Copying a plan keeps the product: its category, presentation and extra-purchase prices."""

from __future__ import annotations

import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Plan, PlanCategory
from app.services import bot_feedback_texts as feedback
from app.services.plan_clone import clone_plan
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 20
OTHER_SHOP = 21


class PlanCloneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.addAsyncCleanup(self.engine.dispose)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.session.close)
        await add_rows(self.session, [
            BotUser(id=SHOP, telegram_id=2020, referral_code="shop20", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=2021, referral_code="shop21", role="reseller"),
            PlanCategory(id=5, name="حجمی", owner_reseller_id=SHOP, audience="users"),
        ])
        await self.session.flush()
        await add_rows(self.session, [
            Plan(id=1, name="حجمی ۵۰", description="توضیح", description_rich="rich", price=500, duration_days=30,
                 data_limit_gb=50, button_style="success", category_id=5, owner_reseller_id=SHOP, is_active=True,
                 allow_buy_extra=True, extra_gb_price=7, extra_month_price=90),
        ])
        await self.session.commit()

    async def test_the_copy_stays_in_the_source_category(self) -> None:
        copy = await clone_plan(self.session, 1, owner_reseller_id=SHOP)
        self.assertEqual(copy.category_id, 5)
        self.assertFalse(copy.is_active)

    async def test_the_copy_keeps_presentation_and_extra_prices(self) -> None:
        copy = await clone_plan(self.session, 1, owner_reseller_id=SHOP)
        self.assertEqual(
            (copy.description_rich, copy.button_style, copy.allow_buy_extra, copy.extra_gb_price, copy.extra_month_price),
            ("rich", "success", True, 7, 90),
        )

    async def test_another_shop_cannot_copy_the_plan(self) -> None:
        for owner in (OTHER_SHOP, None):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, feedback.NO_ACCESS):
                await clone_plan(self.session, 1, owner_reseller_id=owner)


if __name__ == "__main__":
    unittest.main()
