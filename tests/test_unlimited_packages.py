"""0 in a package means "unlimited": nothing may be sold on top of it, and moving to it lifts the old limit."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, PgAdminSubscription, ResellerPlan, ResellerPlanExtraPack, ResellerProfile
from app.services.billing import GB
from app.services.pg_admin_subscription import (
    VOLUME_IS_UNLIMITED,
    VOLUME_WOULD_BE_ZERO,
    admin_adjust_reseller_subscription,
    compute_renew_invoice,
    start_or_refresh_subscription,
)
from app.services.reseller_capacity import UNLIMITED_ALREADY, buy_extra_gb, buy_extra_users
from app.services.reseller_capacity_orders import create_capacity_order
from app.services.reseller_package import renew_package
from tests.postgres_support import scoped_async_engine

LIMITED, UNLIMITED, FREE = 1, 2, 3


def plan(plan_id: int, *, gb: int, users: int, price: int) -> ResellerPlan:
    return ResellerPlan(
        id=plan_id, name=f"p{plan_id}", plan_kind="subscription", billing_mode="fixed", duration_days=30,
        included_gb=gb, included_users=users, price=price, is_active=True, allow_buy_extra=True,
        extra_gb_price=1_000, extra_user_price=2_000,
    )


class FakePanel:
    """One admin whose limits follow PasarGuard's rules: 0 clears the volume, overrides are replaced whole."""

    def __init__(self) -> None:
        self.writes: list[dict] = []
        self.data_limit = 100 * GB
        self.overrides: dict = {"max_users": 10, "max_hwid_per_user": 3}

    async def get_admin(self, _name: str) -> dict:
        return {"data_limit": self.data_limit, "permission_overrides": dict(self.overrides), "total_users": 1}

    async def modify_admin(self, _name: str, body: dict) -> dict:
        self.writes.append(body)
        if "data_limit" in body:
            self.data_limit = body["data_limit"] or None
        if "permission_overrides" in body:
            self.overrides = dict(body["permission_overrides"])
        return {}

    async def reset_admin_usage(self, _name: str) -> dict:
        return {}

    async def get_users(self, **_query: object) -> dict:
        return {"users": []}

    @property
    def limits(self) -> tuple[int, int]:
        return (self.data_limit or 0) // GB, int(self.overrides.get("max_users") or 0)


class UnlimitedPackageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(BotUser(id=3, telegram_id=33, referral_code="s3", role="reseller", wallet_balance=1_000_000))
        self.session.add_all([
            plan(LIMITED, gb=100, users=10, price=100_000), plan(UNLIMITED, gb=0, users=0, price=300_000),
            plan(FREE, gb=100, users=10, price=0),
        ])
        await self.session.flush()
        for plan_id in (LIMITED, UNLIMITED):
            for kind in ("gb", "users"):
                self.session.add(ResellerPlanExtraPack(plan_id=plan_id, kind=kind, amount=10, is_active=True))
        self.session.add(ResellerProfile(id=1, user_id=3, pg_admin_username="shop3", plan_id=LIMITED, is_active=True))
        self.session.add(PgAdminSubscription(
            id=1, pg_username="shop3", plan_id=LIMITED, access_status="active", base_gb=100, base_users=10,
        ))
        await self.session.commit()
        self.pg = FakePanel()
        for target in (
            patch("app.services.pasarguard.get_pg", return_value=self.pg),
            patch("app.services.pg_admin_subscription._assert_owner_capacity_budget", AsyncMock()),
            patch("app.services.reseller_purchase_notify.notify_capacity_wallet_purchase", AsyncMock()),
            patch("app.services.reseller_purchase_notify.notify_package_wallet_renew", AsyncMock()),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def rows(self) -> SimpleNamespace:
        self.session.expire_all()
        return SimpleNamespace(
            user=await self.session.get(BotUser, 3), profile=await self.session.get(ResellerProfile, 1),
            sub=await self.session.get(PgAdminSubscription, 1),
        )

    async def change(self, plan_id: int, **subscription: int) -> None:
        """Put the shop on ``plan_id`` directly, as if it had been there all along."""
        now = await self.rows()
        now.profile.plan_id = now.sub.plan_id = plan_id
        for name, value in subscription.items():
            setattr(now.sub, name, value)
        await self.session.commit()

    async def buy(self, purchase, **amount: int) -> dict:
        now = await self.rows()
        return await purchase(
            self.session, user=now.user, profile=now.profile, generation=int(now.sub.renew_generation),
            plan=await self.session.get(ResellerPlan, int(now.profile.plan_id)), **amount,
        )

    async def renew(self, plan_id: int) -> dict:
        now = await self.rows()
        return await renew_package(
            self.session, owner=now.user, profile=now.profile, plan_id=plan_id,
            generation=int(now.sub.renew_generation),
        )

    async def test_nothing_is_sold_on_top_of_unlimited(self) -> None:
        await self.change(UNLIMITED, base_gb=0, base_users=0)
        self.pg.data_limit, self.pg.overrides = None, {}
        for purchase, amount, kind in ((buy_extra_gb, {"gb": 10}, "gb"), (buy_extra_users, {"count": 10}, "users")):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, UNLIMITED_ALREADY[kind]):
                await self.buy(purchase, **amount)
        now = await self.rows()
        with self.assertRaisesRegex(ValueError, UNLIMITED_ALREADY["gb"]):
            await create_capacity_order(
                self.session, user=now.user, profile=now.profile, plan=await self.session.get(ResellerPlan, UNLIMITED),
                kind="gb", ref=10,
            )
        self.assertEqual(self.pg.limits, (0, 0))
        self.assertEqual((await self.rows()).user.wallet_balance, 1_000_000)
        self.assertIsNone(await self.session.get(Order, 1))

    async def test_extra_is_added_to_the_recorded_limit_when_the_panel_lost_it(self) -> None:
        self.pg.data_limit = None
        await self.buy(buy_extra_gb, gb=10)
        self.assertEqual(self.pg.limits[0], 110)

    async def test_an_old_row_without_a_user_cap_keeps_the_live_one(self) -> None:
        await self.change(LIMITED, base_users=0)
        await self.buy(buy_extra_users, count=10)
        now = await self.rows()
        self.assertEqual((now.sub.base_users, now.sub.extra_users_purchased, self.pg.limits[1]), (10, 10, 20))

    async def test_moving_to_an_unlimited_package_lifts_the_old_limits(self) -> None:
        await self.buy(buy_extra_gb, gb=10)
        before = (await self.rows()).user.wallet_balance
        result = await self.renew(UNLIMITED)
        self.assertEqual(result["amount"], 300_000, "the old extra is not billed on top of unlimited")
        now = await self.rows()
        self.assertEqual(now.user.wallet_balance, before - 300_000)
        self.assertEqual((now.sub.base_gb, now.sub.extra_gb_purchased, now.profile.plan_id), (0, 0, UNLIMITED))
        self.assertEqual(self.pg.limits, (0, 0))
        self.assertEqual(self.pg.overrides, {"max_hwid_per_user": 3}, "other overrides stay")

    async def test_renewing_the_same_unlimited_package_never_lowers_an_existing_limit(self) -> None:
        await self.change(UNLIMITED, base_gb=100, extra_gb_purchased=10, base_users=0)
        self.pg.data_limit = 110 * GB
        await self.renew(UNLIMITED)
        self.assertEqual(self.pg.limits, (110, 10))

    async def test_renewing_the_same_limited_package_is_unchanged(self) -> None:
        await self.buy(buy_extra_gb, gb=10)
        now = await self.rows()
        invoice = compute_renew_invoice(await self.session.get(ResellerPlan, LIMITED), now.sub)
        result = await self.renew(LIMITED)
        self.assertEqual((result["amount"], invoice["total"]), (110_000, 110_000))
        self.assertEqual(self.pg.limits, (110, 10))

    async def test_a_free_package_renews(self) -> None:
        await self.change(FREE)
        result = await self.renew(FREE)
        self.assertEqual(result["amount"], 0)
        self.assertEqual((await self.rows()).sub.renew_generation, 1)

    async def test_the_owner_moving_a_shop_to_unlimited_lifts_the_limit(self) -> None:
        await start_or_refresh_subscription(
            self.session, pg_username="shop3", plan=await self.session.get(ResellerPlan, UNLIMITED),
        )
        self.assertEqual(self.pg.limits, (0, 0))

    async def test_a_limit_set_by_hand_survives_saving_the_same_package(self) -> None:
        await self.change(UNLIMITED, base_gb=0, base_users=0)
        await start_or_refresh_subscription(
            self.session, pg_username="shop3", plan=await self.session.get(ResellerPlan, UNLIMITED),
        )
        self.assertEqual(self.pg.limits, (100, 10))

    async def adjust(self, **change: int) -> dict:
        return await admin_adjust_reseller_subscription(self.session, (await self.rows()).profile, **change)

    async def set_on_panel(self) -> None:
        """The owner raises the volume and user cap in PasarGuard itself; the record stays at 100 and 10."""
        self.pg.data_limit, self.pg.overrides["max_users"] = 250 * GB, 40
        now = await self.rows()
        now.sub.expires_at = datetime.now(timezone.utc) + timedelta(days=10)
        now.sub.base_gb, now.sub.extra_gb_purchased = 100, 0
        await self.session.commit()

    async def test_changing_only_the_days_leaves_the_limits_on_the_panel(self) -> None:
        await self.set_on_panel()
        before = (await self.rows()).sub.expires_at
        for days in (30, -5):
            await self.adjust(extra_days=days)
            self.assertEqual(self.pg.limits, (250, 40), days)
        self.assertEqual(self.pg.writes, [])
        self.assertEqual((await self.rows()).sub.expires_at - before, timedelta(days=25))

    async def test_volume_is_changed_from_what_the_panel_has(self) -> None:
        for change, expected in (({"extra_gb": 10}, 260), ({"extra_gb": -20, "extra_days": 3}, 230)):
            with self.subTest(change=change):
                await self.set_on_panel()
                self.assertEqual((await self.adjust(**change))["total_gb"], expected)
                self.assertEqual(self.pg.limits, (expected, 40), "the user cap was not asked to change")

    async def test_an_unreadable_panel_changes_nothing_when_volume_is_asked(self) -> None:
        await self.set_on_panel()
        before = (await self.rows()).sub.expires_at
        with patch.object(self.pg, "get_admin", AsyncMock(side_effect=TimeoutError)), self.assertRaises(ValueError):
            await self.adjust(extra_gb=10, extra_days=5)
        await self.session.rollback()
        now = await self.rows()
        self.assertEqual((now.sub.base_gb, now.sub.extra_gb_purchased, now.sub.expires_at), (100, 0, before))
        self.assertEqual(self.pg.writes, [])

    async def test_days_that_reach_the_future_reopen_an_ended_shop(self) -> None:
        now = await self.rows()
        ended = datetime.now(timezone.utc) - timedelta(days=4)
        now.sub.access_status, now.sub.expires_at, now.sub.expired_at = "expired", ended, ended
        now.profile.is_active = False
        await self.session.commit()
        with patch("app.services.pg_admin_subscription._sync_shop_bot", AsyncMock()) as bot:
            await self.adjust(extra_days=2)
            now = await self.rows()
            self.assertEqual((now.sub.access_status, now.profile.is_active), ("expired", False), "still in the past")
            bot.assert_not_awaited()
            await self.adjust(extra_days=10)
            bot.assert_awaited_once()
        now = await self.rows()
        self.assertEqual((now.sub.access_status, now.profile.is_active, now.sub.access_pending), ("active", True, False))
        self.assertEqual(self.pg.limits, (100, 10))

    async def test_free_adjustment_never_crosses_unlimited(self) -> None:
        with self.assertRaisesRegex(ValueError, VOLUME_WOULD_BE_ZERO):
            await admin_adjust_reseller_subscription(self.session, (await self.rows()).profile, extra_gb=-100)
        await self.session.rollback()
        await self.change(UNLIMITED, base_gb=0, base_users=0)
        self.pg.data_limit = None
        with self.assertRaisesRegex(ValueError, VOLUME_IS_UNLIMITED):
            await admin_adjust_reseller_subscription(self.session, (await self.rows()).profile, extra_gb=5)
        self.assertEqual(self.pg.limits[0], 0)


if __name__ == "__main__":
    unittest.main()
