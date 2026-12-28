"""A representative's own usage cap stops and brings back only its own shop, and never stands in for an empty wallet."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from fastapi import FastAPI, HTTPException

from app.api.payg_usage_pages import register_payg_usage_pages
from app.bot.handlers import payg_usage_bot as bot
from app.db import Base
from app.db.models import BotUser, ResellerProfile, Role, Setting
from app.services import billing_suspend as suspend
from app.services import payg_usage_cap as caps
from app.services.billing import BillingError, assert_billing_allows_provision
from app.services.billing_mode import apply_mode_fields
from app.services.payg_cap_state import BYTES_PER_GB as GB
from app.services.payg_settings import USAGE_CAP
from tests.postgres_support import scoped_sync_engine
from tests.test_payg_rate_changes import OTHER, ROOT, SHOP, UPFRONT, RateChangeCase


class CapCase(RateChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.cut, self.notice = AsyncMock(), AsyncMock()
        for target, name, value in (
            (suspend, "_cut_suspended", self.cut), (suspend, "send_reseller_notice", self.notice),
            (caps, "send_reseller_notice", self.notice), (suspend, "run_after_commit", lambda *_args: None),
            (suspend, "_notify_suspended", AsyncMock()),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def profile(self, shop: int = SHOP) -> ResellerProfile:
        async with self.Session() as session:
            return await session.get(ResellerProfile, shop)

    async def cap(self, gb: object, shop: int = SHOP) -> None:
        async with self.Session() as session:
            await caps.set_cap(session, await session.get(ResellerProfile, shop), gb)

    async def clear(self, **kwargs: bool) -> bool:
        async with self.Session() as session:
            return await caps.clear_cap(session, await session.get(ResellerProfile, SHOP), **kwargs)

    async def run_at(self, *gigabytes: float) -> ResellerProfile:
        for used in gigabytes:
            async with self.Session() as session:
                await caps.watch_usage_cap(session, await session.get(ResellerProfile, SHOP), int(used * GB))
        return await self.profile()

    async def switch(self, value: str) -> None:
        async with self.Session() as session:
            await session.execute(sa.delete(Setting).where(Setting.key == USAGE_CAP))
            session.add(Setting(key=USAGE_CAP, value=value))
            await session.commit()


class CountTests(CapCase):
    async def test_only_usage_after_the_cap_counts_and_it_warns_once_then_cuts_once(self) -> None:
        await self.cap("۱۰")
        profile = await self.run_at(500, 507.9)
        self.assertEqual((profile.usage_cap_used_bytes, self.notice.await_count), (int(507.9 * GB) - 500 * GB, 0))
        await self.run_at(508, 509)
        self.assertEqual(self.notice.await_count, 1)
        profile = await self.run_at(510, 511)
        self.assertEqual(profile.billing_suspend_reason, "cap")
        self.assertEqual((self.cut.await_count, self.notice.await_count), (1, 2))

    async def test_a_reset_panel_counter_keeps_what_was_counted(self) -> None:
        await self.cap(100)
        self.assertEqual((await self.run_at(50, 60, 2, 5)).usage_cap_used_bytes, 15 * GB)

    async def test_a_cap_set_during_a_run_is_not_filled_by_it(self) -> None:
        await self.cap(10)
        await self.run_at(0)
        async with self.Session() as session:
            stale = await session.get(ResellerProfile, SHOP)
            await self.cap(20)
            self.assertFalse(await caps._count(session, stale, 15 * GB))
        self.assertEqual((await self.profile()).usage_cap_used_bytes, 0)

    async def test_wrong_sizes_and_shops_that_do_not_pay_by_use_are_refused(self) -> None:
        for wrong in (0, -1, "x", "", True, 10**9, "1.5e9"):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                await self.cap(wrong)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        with self.assertRaises(ValueError):
            await self.cap(10)


class ReturnTests(CapCase):
    async def fill(self) -> None:
        await self.cap(10)
        await self.run_at(0, 10)

    async def test_a_new_cap_or_none_brings_the_shop_back(self) -> None:
        for act in (lambda: self.cap(10), self.clear):
            await self.fill()
            self.assertIsNotNone((await self.profile()).billing_suspended_at)
            await act()
            profile = await self.profile()
            self.assertEqual((profile.billing_suspended_at, profile.billing_suspend_reason, profile.billing_access_pending),
                             (None, None, True))

    async def test_a_top_up_does_not_lift_a_cap(self) -> None:
        await self.fill()
        async with self.Session() as session:
            result = await suspend.maybe_restore_after_wallet_credit(session, SHOP, 10_000_000)
        self.assertEqual(result["restored"], 0)
        self.assertEqual((await self.profile()).billing_suspend_reason, "cap")

    async def test_a_new_cap_does_not_lift_an_empty_wallet(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=0)
        async with self.Session() as session:
            await suspend.suspend_payg_reseller(session, await session.get(ResellerProfile, SHOP))
        await self.cap(10)
        await self.clear()
        self.assertIsNotNone((await self.profile()).billing_suspended_at)

    async def test_a_lifted_cap_with_an_empty_wallet_stays_stopped_for_the_wallet(self) -> None:
        await self.fill()
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.clear()
        profile = await self.profile()
        self.assertIsNotNone(profile.billing_suspended_at)
        self.assertIsNone(profile.billing_suspend_reason)

    async def test_a_top_up_of_a_shop_whose_cap_is_also_full_keeps_it_stopped(self) -> None:
        await self.fill()
        await self.set(ResellerProfile, SHOP, billing_suspend_reason=None)
        async with self.Session() as session:
            await suspend.restore_payg_reseller(session, await session.get(ResellerProfile, SHOP))
        profile = await self.profile()
        self.assertEqual((profile.billing_suspended_at is None, profile.billing_suspend_reason), (False, "cap"))

    async def test_the_owners_switch_brings_everyone_back(self) -> None:
        await self.fill()
        await self.switch("0")
        profile = await self.run_at(11)
        self.assertEqual((profile.billing_suspended_at, profile.usage_cap_counter_bytes), (None, None))
        with self.assertRaises(ValueError):
            await self.cap(5)

    async def test_nothing_is_sold_while_the_cap_is_full(self) -> None:
        await self.fill()
        async with self.Session() as session:
            with self.assertRaisesRegex(BillingError, "سقف مصرف"):
                await assert_billing_allows_provision(session, reseller_user_id=SHOP)
            await assert_billing_allows_provision(session, reseller_user_id=OTHER)

    async def test_leaving_usage_billing_forgets_the_cap(self) -> None:
        profile = ResellerProfile(usage_cap_gb=5, usage_cap_used_bytes=9, usage_cap_counter_bytes=3, usage_cap_warned=True)
        apply_mode_fields(profile, "fixed")
        self.assertEqual((profile.usage_cap_gb, profile.usage_cap_used_bytes, profile.usage_cap_counter_bytes), (None, 0, None))


class AccessTests(CapCase):
    async def post(self, path: str, staff: dict, **kwargs: object) -> str:
        app = FastAPI()
        register_payg_usage_pages(app, render=None, require_admin=lambda: None, require_staff=lambda: None, get_db=lambda: None)
        route = next(one for one in app.routes if one.path == path and "POST" in one.methods)
        async with self.Session() as session:
            return (await route.endpoint(staff=staff, session=session, **kwargs)).headers["location"]

    async def test_a_representative_changes_only_its_own(self) -> None:
        mine = {"role": "reseller", "bot_user_id": SHOP}
        self.assertIn("ok=", await self.post("/my-subscription/usage/cap", mine, gb="50"))
        self.assertIn("err=", await self.post("/my-subscription/usage/cap", mine, gb="x"))
        self.assertEqual(((await self.profile()).usage_cap_gb, (await self.profile(OTHER)).usage_cap_gb), (50, None))
        with self.assertRaises(HTTPException):
            await self.post("/my-subscription/usage/cap", {"role": "reseller", "reseller_id": SHOP}, gb="1")

    async def test_the_owner_can_remove_it_and_the_representative_is_told(self) -> None:
        await self.cap(50)
        await self.post("/finance/payg/{shop_id}/cap/off", {"role": "admin"}, shop_id=SHOP)
        self.assertIsNone((await self.profile()).usage_cap_gb)
        self.assertEqual(self.notice.await_count, 1)

    async def test_the_shops_other_bot_admins_cannot_change_it(self) -> None:
        for user_id, expected in ((OTHER + 50, None), (SHOP, 100)):
            callback = SimpleNamespace(data="res:cap:100", answer=AsyncMock(), message=None)
            async with self.Session() as session:
                await bot.choose_cap(callback, session=session, db_user=BotUser(id=user_id, role=Role.RESELLER.value))
            self.assertEqual((await self.profile()).usage_cap_gb, expected)


class MigrationTests(unittest.TestCase):
    def test_it_runs_twice_and_goes_back_with_the_rows_kept(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("cap_migration", Path(ROOT) / "alembic/versions/0213_usage_cap.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            conn.execute(sa.text("INSERT INTO settings (key, value) VALUES ('kept', '1')"))
            with Operations.context(MigrationContext.configure(conn)):
                for step in (migration.downgrade, migration.downgrade, migration.upgrade, migration.upgrade):
                    step()
            present = {one["name"] for one in sa.inspect(conn).get_columns("reseller_profiles")}
            self.assertLessEqual({column.name for column in migration._columns()}, present)
            self.assertEqual(conn.scalar(sa.text("SELECT value FROM settings WHERE key = 'kept'")), "1")


if __name__ == "__main__":
    unittest.main()
