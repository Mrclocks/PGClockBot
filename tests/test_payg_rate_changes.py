"""A changed PAYG rate applies only to traffic used after it, and no change makes unpaid usage disappear."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import Base
from app.db.models import BotUser, ResellerBillingTransaction, ResellerPlan, ResellerProfile, UsageRateMark
from app.services.billing import GB, ensure_billing_enabled, tick_reseller_usage, unbilled_usage_cost
from app.services.billing_mode import BillingModeChangeError, PanelAdminMissing, switch_billing_mode
from app.services.resellers import make_reseller
from app.services.usage_rates import shift_usage_rates
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
SHOP, OTHER = 11, 12
USAGE, UPFRONT = 1, 2


class RateChangeCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)
        async with self.Session() as session:
            for shop in (SHOP, OTHER):
                session.add(BotUser(id=shop, telegram_id=shop, referral_code=str(shop), role="reseller",
                                    wallet_balance=1_000_000))
            session.add_all([
                ResellerPlan(id=USAGE, name="usage", billing_mode="payg", price_per_gb=1000),
                ResellerPlan(id=UPFRONT, name="upfront", billing_mode="payg", price_per_gb=5000,
                             payg_charge_upfront=True),
            ])
            await session.flush()
            for shop in (SHOP, OTHER):
                session.add(ResellerProfile(id=shop, user_id=shop, plan_id=USAGE, billing_mode="payg",
                                            payg_wallet_linked=True, pg_admin_username=f"admin{shop}"))
            await session.commit()
            await ensure_billing_enabled(session)
            await session.commit()

    async def tick(self, used_gb: float, shop: int = SHOP) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, shop)
            await tick_reseller_usage(session, profile, {"lifetime_used_traffic": int(used_gb * GB)})

    async def set(self, model: type, key: int, **values: object) -> None:
        async with self.Session() as session:
            row = await session.get(model, key)
            for name, value in values.items():
                setattr(row, name, value)
            await session.commit()

    async def rate(self, price: int) -> None:
        await self.set(ResellerPlan, USAGE, price_per_gb=price)

    async def wallet(self, shop: int = SHOP) -> int:
        async with self.Session() as session:
            return int((await session.get(BotUser, shop)).wallet_balance)

    async def marks(self, shop: int = SHOP) -> list[tuple[int, int]]:
        async with self.Session() as session:
            rows = await session.scalars(select(UsageRateMark).where(UsageRateMark.reseller_user_id == shop)
                                         .order_by(UsageRateMark.from_bytes))
            return [(row.from_bytes // GB, row.rate_per_gb) for row in rows]


    async def make_again(self, *, watermark_gb: int) -> None:
        """The representative is removed and made again for the same person."""
        async with self.Session() as session:
            await session.delete(await session.get(ResellerProfile, SHOP))
            await session.commit()
            with patch("app.services.billing_mode.finish_mode_change", AsyncMock()):
                await make_reseller(
                    session, await session.get(BotUser, SHOP), pg_admin_username="again", plan_id=USAGE,
                    billing_mode="payg", watermark_bytes=watermark_gb * GB,
                )
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == SHOP))
            profile.payg_wallet_linked = True
            await session.commit()
            self.made_again = int(profile.id)


class RateChangeTests(RateChangeCase):
    async def test_a_representative_made_again_starts_at_the_rate_of_today(self) -> None:
        await self.tick(10)
        await self.make_again(watermark_gb=50)
        await self.rate(3000)
        async with self.Session() as session:
            await tick_reseller_usage(
                session, await session.get(ResellerProfile, self.made_again), {"lifetime_used_traffic": 60 * GB}
            )
        self.assertEqual(await self.wallet(), 1_000_000 - 10_000 - 30_000)

    async def test_usage_before_the_change_keeps_the_old_rate(self) -> None:
        await self.tick(10)
        await self.rate(3000)
        await self.tick(110)
        self.assertEqual(await self.wallet(), 1_000_000 - 110_000)
        await self.tick(120)
        self.assertEqual(await self.wallet(), 1_000_000 - 110_000 - 30_000)

    async def test_unpaid_usage_keeps_the_rate_it_was_used_at_through_several_changes(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.tick(100)
        await self.rate(3000)
        await self.tick(110)
        await self.tick(130)
        await self.rate(500)
        await self.tick(140)
        await self.tick(150)
        async with self.Session() as session:
            owed = await unbilled_usage_cost(session, await session.get(ResellerProfile, SHOP), 150 * GB)
        self.assertEqual(owed, 110_000 + 30 * 3000 + 10 * 500)
        await self.set(BotUser, SHOP, wallet_balance=150_000)
        await self.tick(150)
        self.assertEqual(await self.wallet(), 0)
        await self.set(BotUser, SHOP, wallet_balance=100_000)
        await self.tick(150)
        # A part payment covers whole bytes, so the shop may gain a fraction of a toman.
        self.assertAlmostEqual(await self.wallet(), 250_000 - owed, delta=1)
        self.assertEqual(await self.marks(), [(140, 500)])

    async def test_each_rate_has_its_own_ledger_row(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.tick(10)
        await self.rate(3000)
        await self.tick(20)
        await self.set(BotUser, SHOP, wallet_balance=1_000_000)
        await self.tick(30)
        async with self.Session() as session:
            rows = (await session.execute(
                select(ResellerBillingTransaction.rate_per_gb, ResellerBillingTransaction.amount)
                .order_by(ResellerBillingTransaction.id)
            )).all()
        self.assertEqual([tuple(row) for row in rows], [(1000, -20_000), (3000, -30_000)])

    async def test_one_shops_change_leaves_the_other_alone(self) -> None:
        await self.tick(10)
        await self.tick(10, OTHER)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        await self.tick(20)
        await self.tick(20, OTHER)
        self.assertEqual(await self.marks(OTHER), [(0, 1000)])
        self.assertEqual(await self.wallet(OTHER), 980_000)

    async def test_racing_runs_bill_a_change_once(self) -> None:
        await self.tick(10)
        await self.rate(3000)
        await asyncio.gather(*(self.tick(20) for _ in range(6)))
        self.assertEqual(await self.wallet(), 980_000)
        self.assertEqual(await self.marks(), [(20, 3000)])

    async def test_a_reset_counter_starts_over(self) -> None:
        await self.tick(10)
        await self.rate(3000)
        await self.tick(5)
        self.assertEqual(await self.marks(), [])
        await self.tick(6)
        self.assertEqual(await self.wallet(), 990_000 - 3000)

    async def test_traffic_moved_in_from_a_closed_shop_keeps_the_marks_in_place(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.tick(10)
        await self.rate(3000)
        await self.tick(20)
        async with self.Session() as session:
            await shift_usage_rates(session, SHOP, above=0, by=100 * GB)
            (await session.get(ResellerProfile, SHOP)).billing_watermark_bytes = 100 * GB
            await session.commit()
        await self.set(BotUser, SHOP, wallet_balance=1_000_000)
        await self.tick(130)
        self.assertEqual(await self.wallet(), 1_000_000 - 20_000 - 30_000)


class PackageChangeTests(RateChangeCase):
    async def test_unpaid_usage_survives_a_move_to_pay_at_creation(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.tick(100)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        await self.tick(110)
        await self.tick(500)
        await self.set(BotUser, SHOP, wallet_balance=1_000_000)
        await self.tick(600)
        self.assertEqual(await self.wallet(), 1_000_000 - 110_000)
        await self.tick(900)
        self.assertEqual(await self.wallet(), 1_000_000 - 110_000)

    async def test_traffic_paid_at_creation_is_not_billed_after_a_move_back(self) -> None:
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        await self.tick(50)
        await self.set(ResellerProfile, SHOP, plan_id=USAGE)
        await self.tick(60)
        self.assertEqual(await self.wallet(), 1_000_000)
        await self.tick(61)
        self.assertEqual(await self.wallet(), 999_000)


class LeavingPaygTests(RateChangeCase):
    async def leave(self, used_gb: int = 0, **read: object) -> None:
        answer = read or {"return_value": used_gb * GB}
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, SHOP)
            with patch("app.services.billing_mode.read_admin_traffic_bytes", AsyncMock(**answer)):
                await switch_billing_mode(session, profile, "fixed", confirmed=True)

    async def mode(self) -> str:
        async with self.Session() as session:
            return (await session.get(ResellerProfile, SHOP)).billing_mode

    async def test_the_last_usage_is_billed_first(self) -> None:
        await self.tick(10)
        await self.leave(25)
        self.assertEqual((await self.wallet(), await self.mode()), (975_000, "fixed"))

    async def test_unpaid_usage_refuses_the_change_and_names_the_amount(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=40_000)
        with self.assertRaisesRegex(BillingModeChangeError, "پرداخت‌نشده"):
            await self.leave(100)
        self.assertEqual((await self.wallet(), await self.mode()), (0, "payg"))
        await self.set(BotUser, SHOP, wallet_balance=60_000)
        await self.leave(100)
        self.assertEqual((await self.wallet(), await self.mode()), (0, "fixed"))

    async def test_an_unreadable_counter_refuses_but_a_deleted_admin_does_not(self) -> None:
        with self.assertRaises(BillingModeChangeError):
            await self.leave(side_effect=BillingModeChangeError("x"))
        self.assertEqual(await self.mode(), "payg")
        await self.leave(side_effect=PanelAdminMissing("x"))
        self.assertEqual(await self.mode(), "fixed")

    async def test_coming_back_starts_at_the_present_counter(self) -> None:
        await self.tick(10)
        await self.leave(10)
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, SHOP)
            with patch("app.services.billing_mode.read_admin_traffic_bytes", AsyncMock(return_value=300 * GB)):
                await switch_billing_mode(session, profile, "payg", confirmed=True)
        self.assertEqual(await self.marks(), [])
        await self.tick(301)
        self.assertEqual(await self.wallet(), 989_000)


class MarkMigrationTests(unittest.TestCase):
    def test_a_filled_database_goes_up_twice_and_down(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("marks", ROOT / "alembic/versions/0207_usage_rate_marks.py")
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO bot_users VALUES (1)"))
            migration.upgrade()
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO usage_rate_marks (reseller_user_id, from_bytes, rate_per_gb) VALUES (1, 5, 7)"))
            self.assertEqual(conn.execute(select(func.count()).select_from(UsageRateMark)).scalar(), 1)
            migration.downgrade()
            migration.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("usage_rate_marks"))
            self.assertEqual(conn.execute(sa.text("SELECT id FROM bot_users")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
