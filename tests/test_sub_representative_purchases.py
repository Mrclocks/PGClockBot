"""A sub-representative cannot buy volume, users or time from the platform behind its parent's back."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from sqlalchemy import func, select

from app.db.models import BotUser, Order, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.reseller_capacity import buy_extra_gb, buy_extra_users
from app.services.reseller_capacity_orders import KIND_GB, create_capacity_order
from app.services.reseller_package import package_overview, renew_package
from app.services.reseller_package_orders import create_package_order
from app.services.reseller_shop_gates import FROM_PARENT, assert_shop_allows_capacity
from tests.postgres_support import PostgresTestCase
from tests.representative_family import add_member

WALLET = 1_000_000


class PurchaseTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            plan = ResellerPlan(
                name="p", billing_mode="fixed", included_gb=500, included_users=50, duration_days=30, price=10,
                is_active=True, plan_kind="subscription",
            )
            session.add(plan)
            await session.flush()
            self.plan_id = int(plan.id)
            self.parent = await add_member(session, "rep", gb=200)
            self.child = await add_member(session, "sub", parent_id=self.parent.principal_id, gb=50, users=5)
            (await session.get(BotUser, self.child.shop_id)).wallet_balance = WALLET
            (await session.get(ResellerProfile, self.child.profile_id)).plan_id = self.plan_id
            await session.commit()

    async def test_every_way_to_buy_is_refused_and_costs_nothing(self) -> None:
        Way = Callable[..., Awaitable[object]]
        ways: dict[str, Way] = {
            "gb": lambda s, u, p, plan: buy_extra_gb(s, user=u, profile=p, plan=plan, gb=10, generation=0),
            "users": lambda s, u, p, plan: buy_extra_users(s, user=u, profile=p, plan=plan, count=10, generation=0),
            "order": lambda s, u, p, plan: create_capacity_order(s, user=u, profile=p, plan=plan, kind=KIND_GB, ref=10),
            "renew": lambda s, u, p, plan: renew_package(s, owner=u, profile=p, plan_id=self.plan_id, generation=0),
            "overview": lambda s, u, p, plan: package_overview(s, p),
            "package order": lambda s, u, p, plan: create_package_order(
                s, owner=u, profile=p, plan_id=self.plan_id, generation=0
            ),
        }
        for name, way in ways.items():
            with self.subTest(way=name):
                async with self.Session() as session:
                    user = await session.get(BotUser, self.child.shop_id)
                    profile = await session.get(ResellerProfile, self.child.profile_id)
                    plan = await session.get(ResellerPlan, self.plan_id)
                    with self.assertRaisesRegex(ValueError, FROM_PARENT):
                        await way(session, user, profile, plan)
        async with self.Session() as session:
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "sub"))
            self.assertEqual((sub.base_gb, sub.extra_gb_purchased or 0, sub.base_users), (50, 0, 5))
            self.assertEqual((await session.get(BotUser, self.child.shop_id)).wallet_balance, WALLET)
            self.assertEqual(await session.scalar(select(func.count()).select_from(Order)), 0)

    async def test_a_level_one_representative_still_may(self) -> None:
        async with self.Session() as session:
            await assert_shop_allows_capacity(session, await session.get(ResellerProfile, self.parent.profile_id))
