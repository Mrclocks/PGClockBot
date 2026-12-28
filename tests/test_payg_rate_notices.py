"""A representative hears once about a changed price, with the earlier price beside the new one."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from sqlalchemy import select

from app.db import Base
from app.db.models import ChildPricePlan, ResellerPlan, ResellerProfile, Setting, ShopRateNotice
from app.services import payg_rate_notices as notices
from app.services.shop_payg_prices import ShopPrices, set_shop_prices
from tests.postgres_support import scoped_sync_engine
from tests.test_payg_rate_changes import OTHER, ROOT, SHOP, UPFRONT, RateChangeCase

NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)


class NoticeCase(RateChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.send = AsyncMock(return_value=1)
        sending = patch("app.services.billing_alerts._send_card", self.send)
        sending.start()
        self.addCleanup(sending.stop)

    async def run_at(self, minutes: float) -> dict[int, str]:
        """One pass of the job; the text each representative got, by shop."""
        self.send.reset_mock()
        async with self.Session() as session:
            await notices.run_rate_notices(session, at=NOW + timedelta(minutes=minutes), gap=0)
        return {call.args[1]: " ".join(row.value for row in call.args[3].rows) for call in self.send.await_args_list}

    async def own(self, shop: int = SHOP, **prices: int) -> None:
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop))
            await set_shop_prices(session, profile, ShopPrices(**prices), actor="owner")

    async def switch(self, key: str, value: str) -> None:
        async with self.Session() as session:
            row = await session.scalar(select(Setting).where(Setting.key == key))
            if row is None:
                session.add(Setting(key=key, value=value))
            else:
                row.value = value
            await session.commit()


class PackagePriceTests(NoticeCase):
    async def test_the_first_look_tells_nobody_and_a_change_is_told_once(self) -> None:
        self.assertEqual(await self.run_at(0), {})
        await self.rate(3000)
        self.assertEqual(await self.run_at(1), {})
        told = await self.run_at(3)
        self.assertEqual(set(told), {SHOP, OTHER})
        text = told[SHOP].replace("\u200f", "")
        self.assertIn("1٬000 تومان ← 3٬000 تومان", text)
        self.assertEqual(await self.run_at(9), {})

    async def test_a_price_corrected_at_once_is_not_told(self) -> None:
        await self.run_at(0)
        await self.rate(30_000)
        await self.run_at(1)
        await self.rate(3000)
        self.assertEqual(await self.run_at(3), {})
        await self.rate(1000)
        self.assertEqual(await self.run_at(4), {})
        self.assertEqual(await self.run_at(9), {})

    async def test_only_those_whose_own_price_does_not_hide_it_hear_it(self) -> None:
        await self.own(price_per_gb=700)
        await self.run_at(0)
        await self.rate(3000)
        await self.run_at(1)
        self.assertEqual(set(await self.run_at(4)), {OTHER})

    async def test_moving_to_another_package_is_not_a_price_change(self) -> None:
        await self.run_at(0)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        await self.run_at(1)
        self.assertEqual(await self.run_at(4), {})

    async def test_a_sub_representative_hears_about_its_parents_list(self) -> None:
        async with self.Session() as session:
            session.add(ChildPricePlan(id=4, owner_shop_id=OTHER, name="list", price_per_gb=50))
            await session.commit()
        await self.set(ResellerProfile, SHOP, child_plan_id=4)
        await self.run_at(0)
        await self.set(ChildPricePlan, 4, price_per_gb=60)
        await self.run_at(1)
        self.assertEqual(set(await self.run_at(4)), {SHOP})

    async def test_what_changed_while_the_switch_is_off_is_never_told(self) -> None:
        await self.run_at(0)
        for key in ("billing_price_notice", "billing_enabled"):
            with self.subTest(key=key):
                await self.switch(key, "0")
                await self.rate(3000 if key == "billing_enabled" else 2000)
                self.assertEqual(await self.run_at(1), {})
                await self.switch(key, "1")
                await self.run_at(2)
                self.assertEqual(await self.run_at(9), {})

    async def test_one_run_tells_a_limited_number_and_a_failed_send_stops_nobody(self) -> None:
        await self.run_at(0)
        await self.rate(3000)
        await self.run_at(1)
        with patch.object(notices, "NOTICES_PER_RUN", 1):
            first, second = await self.run_at(4), await self.run_at(5)
        self.assertEqual((len(first), set(first) | set(second)), (1, {SHOP, OTHER}))
        await self.rate(4000)
        await self.run_at(6)
        self.send.side_effect = [OSError("down"), 1]
        self.assertEqual(len(await self.run_at(9)), 2)


class OwnPriceTests(NoticeCase):
    async def tell(self) -> str:
        self.send.reset_mock()
        async with self.Session() as session:
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == SHOP))
            await notices.notify_price_change(session, profile)
        return "" if not self.send.await_count else self.send.await_args.args[3].rows[0].value.replace("\u200f", "")

    async def test_the_owner_page_tells_it_at_once_and_the_job_does_not_repeat_it(self) -> None:
        await self.run_at(0)
        await self.own(price_per_gb=700)
        self.assertEqual(await self.tell(), "1٬000 تومان ← 700 تومان")
        self.assertEqual(await self.tell(), "")
        await self.run_at(1)
        self.assertEqual(await self.run_at(4), {})

    async def test_a_representative_made_again_is_not_told_the_old_difference(self) -> None:
        await self.own(price_per_gb=700)
        await self.run_at(0)
        await self.make_again(watermark_gb=0)
        await self.run_at(1)
        self.assertEqual(await self.run_at(4), {})

    def test_a_price_that_was_not_sold_before_reads_as_such(self) -> None:
        plan = ResellerPlan(billing_mode="payg", price_per_gb=5, payg_charge_upfront=True, payg_unlimited_price=9)
        now = notices.ShopRates("package:1", notices.rates_from_plan(plan))
        rows = notices.rate_notice(now, '{"price_per_gb": 5, "unlimited_price": null}').rows
        self.assertEqual([row.value.count("←") for row in rows], [0, 1])
        self.assertIn(notices.FORBIDDEN, rows[1].value)


class MigrationTests(unittest.TestCase):
    def test_the_table_is_made_twice_safely_and_dropped(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = Path(ROOT) / "alembic/versions/0211_shop_rate_notices.py"
        spec = importlib.util.spec_from_file_location("rate_notices_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            conn.execute(sa.text("DROP TABLE shop_rate_notices"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                made = {column["name"] for column in sa.inspect(conn).get_columns("shop_rate_notices")}
                migration.downgrade()
                migration.downgrade()
            self.assertEqual(made, {column.name for column in ShopRateNotice.__table__.columns})
            self.assertNotIn("shop_rate_notices", sa.inspect(conn).get_table_names())


if __name__ == "__main__":
    unittest.main()
