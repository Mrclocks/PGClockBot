"""A usage representative is warned by the time its balance lasts, once per level, in one message with the amount."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from sqlalchemy import delete

from app.db import Base
from app.db.models import ResellerBillingTransaction, ResellerProfile, Setting
from app.services import billing
from app.services.billing import maybe_warn_low_balance
from app.services.billing_alerts import LowBalance, notify_low_balance
from app.services.payg_runway import Runway, claim_runway_warning, runway_of, time_left_text, usage_per_hour, warn_levels
from tests.postgres_support import scoped_sync_engine
from tests.test_payg_rate_changes import OTHER, ROOT, SHOP, UPFRONT, RateChangeCase


class RunwayCase(RateChangeCase):
    async def used(self, *spent: tuple[float, int], shop: int = SHOP, kind: str = "usage") -> None:
        """Ledger rows as ``(hours ago, toman)``."""
        async with self.Session() as session:
            for hours, amount in spent:
                self.rows = getattr(self, "rows", 0) + 1
                session.add(ResellerBillingTransaction(
                    reseller_user_id=shop, kind=kind, amount=-amount, balance_after=0, idempotency_key=f"t{self.rows}",
                    created_at=datetime.now(timezone.utc) - timedelta(hours=hours),
                ))
            await session.commit()

    async def warn(self, balance: int, shop: int = SHOP) -> LowBalance | None:
        async with self.Session() as session:
            with patch.object(billing, "payg_available_balance", AsyncMock(return_value=balance)):
                return await maybe_warn_low_balance(session, await session.get(ResellerProfile, shop))


class SpendingTests(RunwayCase):
    async def per_hour(self) -> float | None:
        async with self.Session() as session:
            return await usage_per_hour(session, SHOP)

    async def test_it_is_the_average_of_the_last_day_for_this_shop_only(self) -> None:
        self.assertIsNone(await self.per_hour())
        await self.used((30, 1_000_000), (20, 12_000), (2, 12_000))
        await self.used((1, 9_000_000), shop=OTHER)
        await self.used((1, 9_000_000), kind="charge")
        self.assertAlmostEqual(await self.per_hour(), 1000)

    async def test_a_representative_that_just_began_is_averaged_over_its_own_hours(self) -> None:
        await self.used((2, 10_000))
        self.assertIsNone(await self.per_hour())
        await self.used((5, 10_000))
        self.assertAlmostEqual(await self.per_hour(), 4000, delta=5)

    async def test_an_empty_balance_has_no_time_left(self) -> None:
        await self.used((30, 1), (1, 24_000))
        async with self.Session() as session:
            self.assertIsNone(await runway_of(session, SHOP, 0))
            self.assertEqual((await runway_of(session, SHOP, 10_500)).text, "حدود ۱۰ ساعت")

    def test_long_times_read_in_days(self) -> None:
        self.assertEqual([time_left_text(h) for h in (0.5, 72, 100)], ["کمتر از یک ساعت", "حدود ۷۲ ساعت", "حدود ۴ روز"])


class WarningTests(RunwayCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        # 100,000 toman an hour, so the amounts below stay above every amount level.
        await self.used((30, 1), (1, 2_400_000))
        async with self.Session() as session:
            session.add(Setting(key="billing_warn_hours", value="24"))
            await session.commit()

    async def test_each_level_warns_once_and_the_last_hours_warn_again(self) -> None:
        self.assertIsNone(await self.warn(3_000_000))
        low = await self.warn(2_000_000)
        self.assertEqual(low, LowBalance(2_000_000, None, "حدود ۲۰ ساعت"))
        self.assertIsNone(await self.warn(1_000_000))
        self.assertEqual((await self.warn(250_000)).time_left, "حدود ۲ ساعت")
        self.assertIsNone(await self.warn(200_000))

    async def test_a_top_up_arms_it_again_and_a_small_swing_does_not(self) -> None:
        await self.warn(2_300_000)
        self.assertIsNone(await self.warn(2_600_000))
        self.assertIsNone(await self.warn(2_300_000))
        self.assertIsNone(await self.warn(9_000_000))
        self.assertIsNotNone(await self.warn(2_300_000))

    async def test_an_amount_and_a_time_reached_together_are_one_warning(self) -> None:
        self.assertEqual(await self.warn(90_000), LowBalance(90_000, 100_000, "کمتر از یک ساعت"))
        self.assertIsNone(await self.warn(90_000))

    async def test_it_is_off_until_the_owner_turns_it_on_and_the_amounts_still_warn(self) -> None:
        async with self.Session() as session:
            await session.execute(delete(Setting).where(Setting.key == "billing_warn_hours"))
            await session.commit()
            self.assertEqual(await warn_levels(session), ())
        self.assertIsNone(await self.warn(200_000))
        self.assertEqual((await self.warn(90_000)).level, 100_000)

    async def test_a_shop_charged_at_creation_is_not_warned_by_hours(self) -> None:
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        self.assertIsNone(await self.warn(200_000))

    async def test_two_ticks_at_once_warn_once(self) -> None:
        runway = Runway(1000, 10)
        async with self.Session() as first, self.Session() as second:
            one, two = await first.get(ResellerProfile, SHOP), await second.get(ResellerProfile, SHOP)
            won = [await claim_runway_warning(first, one, runway, (24, 3)), await claim_runway_warning(second, two, runway, (24, 3))]
        self.assertEqual(won, [True, False])

    async def test_the_message_names_only_what_is_known(self) -> None:
        send = AsyncMock()
        async with self.Session() as session:
            with patch("app.services.billing_alerts._send_card", send), \
                    patch("app.services.billing_alerts.get_settings", return_value=SimpleNamespace(admin_ids=[1])):
                await notify_low_balance(session, await session.get(ResellerProfile, SHOP), LowBalance(5, None, "حدود ۲ ساعت"))
        for call in send.await_args_list:
            labels = [row.label for row in call.args[3].rows]
            self.assertIn("با مصرف فعلی می‌ماند", labels)
            self.assertNotIn("حد هشدار", labels)


class MigrationTests(unittest.TestCase):
    def test_it_runs_twice_and_goes_back_with_the_rows_kept(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = Path(ROOT) / "alembic/versions/0212_balance_runway.py"
        spec = importlib.util.spec_from_file_location("runway_migration", path)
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
            self.assertIn("billing_warned_hours", {c["name"] for c in sa.inspect(conn).get_columns("reseller_profiles")})
            self.assertIn(migration.INDEX, {i["name"] for i in sa.inspect(conn).get_indexes(migration.LEDGER)})
            self.assertEqual(conn.scalar(sa.text("SELECT value FROM settings WHERE key = 'kept'")), "1")


if __name__ == "__main__":
    unittest.main()
