"""«انتقال حجم مانده»: the volume a representative did not use goes to its next period, once and unpriced."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.hand_added import PgCapacityUnreadable
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import compute_renew_invoice, get_subscription, start_or_refresh_subscription
from app.services.representative_shares import Share
from app.services.reseller_package import package_overview, renew_confirm_warnings_from_invoice, renew_package
from app.services.volume_allocation import build_allocation_snapshot
from app.services.volume_count import recount_now
from tests.postgres_support import scoped_sync_engine
from tests.test_hand_added_limits import REFUSED, HandAddedCase

ROOT = Path(__file__).resolve().parents[1]


class CarryCase(HandAddedCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.switch(True)

    async def switch(self, on: bool, **changes: object) -> None:
        async with self.Session() as session:
            plan = await session.get(ResellerPlan, self.plan_id)
            for name, value in {"carry_unused_volume": on, **changes}.items():
                setattr(plan, name, value)
            await session.commit()

    def used(self, gb: float, name: str = "rep") -> None:
        self.panel.admins[name]["used_traffic"] = int(gb * GB)

    async def carried(self, name: str = "rep") -> int:
        async with self.Session() as session:
            return int((await get_subscription(session, name)).carried_gb)

    async def note(self) -> str:
        async with self.Session() as session:
            choice = (await package_overview(session, await self._profile(session))).choices[0]
            self.assertIsNone(choice.blocked)
            return " ".join(renew_confirm_warnings_from_invoice(choice.plan, choice.invoice))

    async def _profile(self, session: AsyncSession) -> ResellerProfile:
        return await session.get(ResellerProfile, self.parent.profile_id)


class RenewalTests(CarryCase):
    async def test_the_unused_volume_is_added_once_and_costs_nothing(self) -> None:
        self.used(40)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (160, 60))
        self.used(100)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (160, 60))
        self.used(160)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (100, 0))
        self.assertEqual(await self.wallet(), 100_000 - 3 * 1000)

    async def test_off_by_default_and_then_nothing_is_carried(self) -> None:
        self.assertFalse(ResellerPlan(name="x").carry_unused_volume)
        self.used(40)
        await self.renew()
        await self.switch(False)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (100, 0))

    async def test_a_gift_stays_a_gift_beside_the_carried_volume(self) -> None:
        self.by_hand("rep", gb=150)
        self.used(130)
        for _period in range(2):
            await self.renew()
            self.assertEqual((self.panel.gb("rep"), await self.carried()), (170, 20))
            self.used(150)

    async def test_more_used_than_the_limit_is_no_debt(self) -> None:
        self.used(130)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (100, 0))

    async def test_carried_volume_is_not_in_the_price(self) -> None:
        self.used(0)
        await self.renew()
        async with self.Session() as session:
            sub, plan = await get_subscription(session, "rep"), await session.get(ResellerPlan, self.plan_id)
            self.assertEqual(compute_renew_invoice(plan, sub)["total"], 1000)
        self.assertEqual(await self.total("rep"), Share(200, 10))

    async def test_a_renewal_after_heavy_use_of_carried_volume_is_not_blocked(self) -> None:
        self.used(40)
        await self.renew()
        self.used(155)
        await self.switch(False)
        async with self.Session() as session:
            sub = await get_subscription(session, "rep")
            await renew_package(
                session, owner=await session.get(BotUser, self.parent.shop_id), profile=await self._profile(session),
                plan_id=self.plan_id, generation=int(sub.renew_generation),
            )
        self.assertEqual(self.panel.gb("rep"), 100)

    async def test_an_unlimited_package_has_nothing_to_carry(self) -> None:
        await self.switch(True, included_gb=0)
        async with self.Session() as session:
            (await get_subscription(session, "rep")).base_gb = 0
            await session.commit()
        self.panel.admins["rep"]["data_limit"] = 0
        self.used(40)
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (0, 0))

    async def test_moving_to_a_package_without_time_does_not_count_the_rest_twice(self) -> None:
        async with self.Session() as session:
            untimed = ResellerPlan(
                name="u", price=1, duration_days=0, included_gb=300, included_users=10, carry_unused_volume=True,
                plan_kind="subscription", billing_mode="fixed",
            )
            session.add(untimed)
            await session.commit()
            plan_id = int(untimed.id)
        self.used(40)
        await self.renew(plan_id, moving=True)
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (300, 0))
        self.assertEqual(self.panel.admins["rep"]["used_traffic"], 40 * GB)


class FailureTests(CarryCase):
    async def test_a_silent_panel_stops_the_renewal_before_the_charge(self) -> None:
        self.used(40)
        self.panel.unreadable.add("rep")
        with self.assertRaises(PgCapacityUnreadable):
            await self.renew()
        self.assertEqual((await self.wallet(), await self.carried()), (100_000, 0))

    async def test_a_panel_that_does_not_say_the_use_stops_it_too(self) -> None:
        del self.panel.admins["rep"]["used_traffic"]
        with self.assertRaises(PgCapacityUnreadable):
            await self.renew()
        self.assertEqual(await self.wallet(), 100_000)

    async def test_a_refused_renewal_puts_the_carried_volume_back(self) -> None:
        self.used(40)
        await self.renew()
        self.used(100)

        async def refuse(_name: str) -> dict:
            raise REFUSED

        self.panel.reset_admin_usage = refuse
        with self.assertRaises(ValueError):
            await self.renew()
        self.assertEqual((self.panel.gb("rep"), await self.carried(), await self.wallet()), (160, 60, 99_000))

    async def test_a_lost_answer_keeps_the_target_for_the_retry(self) -> None:
        self.used(40)

        async def silent(_name: str, _payload: dict) -> dict:
            raise PasarGuardError("timeout")

        self.panel.modify_admin = silent
        self.assertTrue((await self.renew())["warnings"])
        self.assertEqual(await self.carried(), 60)


class SalesTests(CarryCase):
    async def test_what_is_free_to_sell_is_the_old_rest_plus_the_new_package(self) -> None:
        self.panel.add_customer("rep", 1, gb=50, used_gb=20)
        self.used(20)

        async def free() -> float:
            async with self.Session() as session:
                await recount_now(session, self.parent.shop_id)
                snap = await build_allocation_snapshot(session, self.parent.shop_id)
                return (snap.ceiling_bytes - snap.allocated_bytes) / GB

        before = await free()
        await self.renew()
        self.assertEqual((before, await free()), (50, 150))

    async def test_a_reduction_by_the_owner_takes_carried_volume_before_what_was_sold(self) -> None:
        self.used(40)
        await self.renew()
        await self.adjust(-70)
        self.assertEqual((self.panel.gb("rep"), await self.carried(), await self.total("rep")), (90, 0, Share(90, 10)))

    async def test_giving_a_package_sets_exactly_that_package(self) -> None:
        self.used(40)
        await self.renew()
        async with self.Session() as session:
            await start_or_refresh_subscription(
                session, pg_username="rep", plan=await session.get(ResellerPlan, self.plan_id),
                reset_extras=True,
            )
            await session.commit()
        self.assertEqual((self.panel.gb("rep"), await self.carried()), (100, 0))

    async def test_a_sub_representative_keeps_its_share_and_the_parent_carries_its_own_rest(self) -> None:
        await self.set_share(30, 3)
        self.used(20)
        self.used(5, "sub")
        await self.renew()
        self.assertEqual((self.panel.gb("rep"), self.panel.gb("sub"), await self.carried()), (120, 30, 50))
        self.assertEqual((await self.carried("sub"), self.panel.admins["sub"]["used_traffic"]), (0, 0))


class WarningTests(CarryCase):
    async def test_the_buyer_reads_what_happens_to_the_rest(self) -> None:
        self.used(40)
        self.assertIn("۶۰ گیگ حجم مصرف‌نشدهٔ این دوره به دورهٔ بعد منتقل می‌شود", await self.note())
        await self.switch(False)
        self.assertIn("۶۰ گیگ حجم مصرف‌نشدهٔ این دوره منتقل نمی‌شود و با تمدید از بین می‌رود", await self.note())
        self.used(100)
        self.assertNotIn("مصرف‌نشده", await self.note())

    async def test_a_silent_panel_still_warns(self) -> None:
        await self.switch(False)
        self.panel.unreadable.add("rep")
        self.assertIn("به دورهٔ بعد منتقل نمی‌شود", await self.note())


class MigrationTests(unittest.TestCase):
    def test_upgrade_keeps_rows_off_runs_twice_and_downgrades(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("carry", ROOT / "alembic/versions/0203_carry_unused_volume.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE reseller_plans (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE pg_admin_subscriptions (id INTEGER PRIMARY KEY, base_gb INTEGER)"))
            conn.execute(text("INSERT INTO reseller_plans VALUES (1)"))
            conn.execute(text("INSERT INTO pg_admin_subscriptions VALUES (1, 100)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertIs(conn.scalar(text("SELECT carry_unused_volume FROM reseller_plans")), False)
                self.assertEqual(conn.execute(text("SELECT base_gb, carried_gb FROM pg_admin_subscriptions")).one(), (100, 0))
                migration.downgrade()
                self.assertNotIn("carried_gb", {c["name"] for c in sa.inspect(conn).get_columns("pg_admin_subscriptions")})
                self.assertEqual(conn.scalar(text("SELECT base_gb FROM pg_admin_subscriptions")), 100)
        engine.dispose()
