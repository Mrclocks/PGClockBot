"""The plans page warns about plans without a category and says what deleting a category changes."""

from __future__ import annotations

import unittest

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Plan, PlanCategory, UserService
from app.services.plan_category_board import build_plan_board
from app.services.plan_category_impact import category_delete_confirms, uncategorized_plans_notice
from tests.postgres_support import add_rows, add_shop_users, scoped_async_engine

SHOP = 42
OTHER_SHOP = 77


class ImpactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.addAsyncCleanup(self.engine.dispose)
        Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(Session, SHOP, OTHER_SHOP)
        self.session = Session()
        self.addAsyncCleanup(self.session.close)
        await add_rows(self.session, [
            BotUser(id=1, telegram_id=101, referral_code="u1"),
            PlanCategory(id=1, name="حجمی", owner_reseller_id=SHOP, audience="users"),
            PlanCategory(id=2, name="<b>نامحدود</b>", owner_reseller_id=SHOP, audience="users"),
            PlanCategory(id=3, name="نمایندگی", owner_reseller_id=SHOP, audience="resellers"),
            PlanCategory(id=4, name="دیگری", owner_reseller_id=OTHER_SHOP, audience="users"),
        ])
        await self.session.flush()
        await add_rows(self.session, [
            Plan(id=10, name="حجمی ۳۰", price=1, category_id=1, owner_reseller_id=SHOP, is_active=True),
            Plan(id=11, name="حجمی ۵۰", price=1, category_id=1, owner_reseller_id=SHOP, is_active=False),
            Plan(id=12, name="قدیمی", price=1, owner_reseller_id=SHOP, is_active=False),
            Plan(id=13, name="روشن بی‌دسته", price=1, owner_reseller_id=SHOP, is_active=True),
            # Another shop's plan in category 1 by mistake never counts for this shop.
            Plan(id=20, name="فروشگاه دیگر", price=1, category_id=1, owner_reseller_id=OTHER_SHOP, is_active=True),
        ])
        await self.session.flush()
        await add_rows(self.session, [
            UserService(id=100, bot_user_id=1, pg_username="s100", plan_id=10, shop_id=SHOP),
            UserService(id=101, bot_user_id=1, pg_username="s101", plan_id=11, shop_id=SHOP),
            UserService(id=102, bot_user_id=1, pg_username="s102", plan_id=11, shop_id=SHOP, is_cancelled=True),
            UserService(id=103, bot_user_id=1, pg_username="s103", plan_id=12, shop_id=SHOP),
            UserService(id=104, bot_user_id=1, pg_username="s104", plan_id=20, shop_id=OTHER_SHOP),
        ])
        await self.session.commit()

    async def categories(self) -> list[PlanCategory]:
        return [await self.session.get(PlanCategory, cid) for cid in (1, 2, 3, 4)]

    async def board(self):
        plans = [await self.session.get(Plan, pid) for pid in (10, 11, 12, 13)]
        return build_plan_board(plans, (await self.categories())[:3])

    async def test_plans_without_a_category_are_counted_with_their_live_services(self) -> None:
        notice = await uncategorized_plans_notice(self.session, await self.board())
        self.assertEqual((notice.plan_count, notice.service_count), (2, 1))
        self.assertIn("۲ پلن بدون دسته", notice.text)
        self.assertIn("۱ سرویس", notice.text)
        self.assertIn("دسته‌بندی کنید", notice.text)

    async def test_no_warning_without_categories_or_without_uncategorized_plans(self) -> None:
        plans = [await self.session.get(Plan, pid) for pid in (12, 13)]
        self.assertIsNone(await uncategorized_plans_notice(self.session, build_plan_board(plans, [])))
        categorized = [await self.session.get(Plan, pid) for pid in (10, 11)]
        board = build_plan_board(categorized, (await self.categories())[:1])
        self.assertIsNone(await uncategorized_plans_notice(self.session, board))
        self.assertIsNone(await uncategorized_plans_notice(self.session, None))

    async def test_deleting_a_category_says_how_many_plans_and_services_lose_it(self) -> None:
        texts = await category_delete_confirms(self.session, await self.categories(), owner_reseller_id=SHOP)
        self.assertEqual(set(texts), {1, 2}, "reseller categories and another shop's are left out")
        self.assertIn("۲ پلن", texts[1])
        self.assertIn("۲ سرویس", texts[1], "another shop's plan and a cancelled service are not counted")
        self.assertEqual(texts[2], "دستهٔ «<b>نامحدود</b>» حذف شود؟")

    async def test_another_shop_sees_only_its_own_counts(self) -> None:
        texts = await category_delete_confirms(self.session, await self.categories(), owner_reseller_id=OTHER_SHOP)
        self.assertEqual(texts, {4: "دستهٔ «دیگری» حذف شود؟"})

    async def test_the_counts_take_a_fixed_number_of_queries(self) -> None:
        categories = await self.categories()
        statements: list[str] = []
        event.listen(self.engine.sync_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        await category_delete_confirms(self.session, categories, owner_reseller_id=SHOP)
        self.assertEqual(len(statements), 2)


if __name__ == "__main__":
    unittest.main()
