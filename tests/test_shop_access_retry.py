"""A panel that is down when a shop ends or comes back only delays the cut or the return."""

from __future__ import annotations

import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, PgAdminSubscription, ResellerPlan, ResellerProfile, UserService
from app.services.billing_suspend import finish_pending_suspensions, restore_payg_reseller, suspend_payg_reseller
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import renew_subscription, run_subscription_expiry_tick
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

GB = 1024**3


class FakePanel:
    """Admins and users with a switch; ``down`` and ``refuse`` make calls fail."""

    def __init__(self) -> None:
        self.admin = "active"
        self.users = {9: "active", 10: "active", 11: "disabled"}
        self.down = False
        self.refuse: set[int] = set()

    def _check(self) -> None:
        if self.down:
            raise PasarGuardError("panel down")

    async def get_admin(self, _name: str) -> dict:
        self._check()
        return {"data_limit": 100 * GB, "max_users": 10, "status": self.admin}

    async def modify_admin(self, _name: str, body: dict) -> dict:
        self._check()
        self.admin = body.get("status", self.admin)
        return {}

    async def get_users(self, *, admin: str, limit: int, offset: int) -> dict:
        self._check()
        rows = [{"id": uid, "status": status} for uid, status in sorted(self.users.items())]
        return {"users": rows[offset:offset + limit]}

    async def set_disabled_by_id(self, uid: int, disabled: bool) -> dict:
        self._check()
        if uid in self.refuse:
            raise PasarGuardError("busy")
        self.users[uid] = "disabled" if disabled else "active"
        return {}

    async def reset_admin_usage(self, _name: str) -> dict:
        self._check()
        return {}


class ShopAccessRetryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        past = datetime.now(timezone.utc) - timedelta(days=1)
        async with self.Session() as session:
            session.add(BotUser(id=3, telegram_id=33, referral_code="s3", role="reseller", wallet_balance=1_000_000))
            session.add(ResellerPlan(
                id=1, name="fixed", plan_kind="subscription", billing_mode="fixed", duration_days=30,
                included_users=10, included_gb=100, price=100_000, is_active=True, create_pg_admin=True, pg_role_id=2,
            ))
            await session.flush()
            session.add(ResellerProfile(id=1, user_id=3, pg_admin_username="shop3", plan_id=1, is_active=True))
            session.add(PgAdminSubscription(
                id=1, pg_username="shop3", plan_id=1, access_status="active", base_users=10, base_gb=100,
                expires_at=past,
            ))
            await session.commit()
        self.pg = FakePanel()
        for target in (
            patch("app.services.pasarguard.get_pg", return_value=self.pg),
            patch("app.services.pg_admin_subscription.assert_child_growth_fits", AsyncMock()),
            patch("app.services.billing_suspend._send_reseller_dm", AsyncMock()),
        ):
            target.start()
            self.addCleanup(target.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def tick(self) -> None:
        async with self.Session() as session:
            await run_subscription_expiry_tick(session)

    async def sub(self) -> PgAdminSubscription:
        async with self.Session() as session:
            return await session.get(PgAdminSubscription, 1)

    async def renew(self) -> None:
        async with self.Session() as session:
            await renew_subscription(
                session, sub=await session.get(PgAdminSubscription, 1), plan=await session.get(ResellerPlan, 1),
                payer=await session.get(BotUser, 3), charge_wallet=True, moving=False,
            )

    async def test_expiry_while_the_panel_is_down_is_finished_later(self) -> None:
        self.pg.down = True
        await self.tick()
        row = await self.sub()
        self.assertEqual((row.access_status, row.access_pending), ("expired", True))
        self.pg.down = False
        await self.tick()
        self.assertEqual((self.pg.admin, set(self.pg.users.values())), ("disabled", {"disabled"}))
        row = await self.sub()
        self.assertFalse(row.access_pending)
        self.assertEqual(json.loads(row.expiry_disabled_user_ids), [9, 10])

    async def test_a_user_the_panel_refused_is_cut_on_the_next_pass(self) -> None:
        self.pg.refuse = {10}
        await self.tick()
        self.assertEqual(self.pg.users[10], "active")
        self.pg.refuse = set()
        await self.tick()
        self.assertEqual(self.pg.users[10], "disabled")

    async def test_renewal_brings_back_everyone_even_after_a_failure(self) -> None:
        await self.tick()
        self.pg.refuse = {10}
        await self.renew()
        row = await self.sub()
        self.assertEqual((row.access_status, row.access_pending), ("active", True))
        self.assertEqual(json.loads(row.expiry_disabled_user_ids), [10])
        self.pg.refuse = set()
        await self.tick()
        self.assertEqual(self.pg.users, {9: "active", 10: "active", 11: "disabled"})
        self.assertFalse((await self.sub()).access_pending)

    async def test_a_cancelled_service_does_not_come_back_with_the_shop(self) -> None:
        await self.tick()
        async with self.Session() as session:
            session.add(UserService(bot_user_id=3, shop_id=3, pg_username="c9", pg_user_id=9, is_cancelled=True))
            await session.commit()
        await self.renew()
        self.assertEqual((self.pg.users[9], self.pg.users[10]), ("disabled", "active"))

    async def test_a_subscription_that_ended_before_this_release_is_left_alone(self) -> None:
        async with self.Session() as session:
            row = await session.get(PgAdminSubscription, 1)
            row.access_status, row.expired_at = "expired", datetime.now(timezone.utc)
            await session.commit()
        await self.tick()
        self.assertEqual((self.pg.admin, self.pg.users[9]), ("active", "active"))

    async def test_payg_suspension_and_its_end_survive_a_panel_outage(self) -> None:
        self.pg.down = True
        with patch("app.services.billing.payg_available_balance", AsyncMock(return_value=0)), \
                patch("app.services.billing_suspend.is_payg", return_value=True):
            async with self.Session() as session:
                await suspend_payg_reseller(session, await session.get(ResellerProfile, 1))
        self.pg.down = False
        async with self.Session() as session:
            await finish_pending_suspensions(session)
        self.assertEqual((self.pg.admin, set(self.pg.users.values())), ("disabled", {"disabled"}))
        self.pg.down = True
        async with self.Session() as session:
            await restore_payg_reseller(session, await session.get(ResellerProfile, 1), force=True)
        self.pg.down = False
        async with self.Session() as session:
            await finish_pending_suspensions(session)
            self.assertEqual(await finish_pending_suspensions(session), 0)
        self.assertEqual((self.pg.admin, self.pg.users), ("active", {9: "active", 10: "active", 11: "disabled"}))


class AccessPendingMigrationTests(unittest.TestCase):
    def test_upgrade_runs_twice_and_downgrade_keeps_rows(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0192_shop_access_pending.py"
        spec = importlib.util.spec_from_file_location("shop_access_pending_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                for table in ("reseller_profiles", "pg_admin_subscriptions"):
                    conn.execute(text(f"CREATE TABLE {table} (id integer primary key)"))
                    conn.execute(text(f"INSERT INTO {table} VALUES (1)"))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
                    migration.upgrade()
                    pending = "SELECT access_pending FROM pg_admin_subscriptions"
                    self.assertIs(conn.execute(text(pending)).scalar_one(), False)
                    migration.downgrade()
                    migration.downgrade()
                for table in ("reseller_profiles", "pg_admin_subscriptions"):
                    self.assertEqual([c["name"] for c in inspect(conn).get_columns(table)], ["id"])
                    self.assertEqual(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one(), 1)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
