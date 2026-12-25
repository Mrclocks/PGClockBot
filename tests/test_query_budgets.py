"""Pages and lists that grew one query per row or per setting stay within a fixed number of them."""

from __future__ import annotations

import importlib.util
import unittest
from collections.abc import Awaitable
from pathlib import Path
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Base, BotUser, ResellerSetting, Ticket
from app.services import cashback_rules, referral_gift_settings
from app.services.lucky_wheel import get_wheel_settings
from app.services.tickets import CUSTOMER_TICKETS, list_user_tickets
from app.services.users import get_setting, get_setting_values, set_setting
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SHOP = 41


class ClubPageTests(RoutesHarness):
    async def test_the_club_page_reads_its_settings_together(self) -> None:
        await self.call(OWNER_SESSION, "GET", "/loyalty")
        seen: list[str] = []
        event.listen(
            self.engine.sync_engine, "before_cursor_execute", lambda _c, _cu, sql, *_rest: seen.append(sql)
        )
        counts = []
        # A cache may run out during one load and add its own query; the budget is that of a load with warm caches.
        for _load in range(2):
            seen.clear()
            page = await self.call(OWNER_SESSION, "GET", "/loyalty")
            self.assertEqual(page.status_code, 200)
            counts.append(len([sql for sql in seen if "FROM settings" in sql]))
        self.assertLessEqual(min(counts), 5)


class SettingValueTests(PostgresTestCase):
    async def test_several_settings_read_like_single_ones(self) -> None:
        await add_shop_users(self.Session, SHOP)
        keys = {"loyalty_enabled": "1", "points_to_wallet_rate": "", "no_such_setting": "fallback"}
        async with self.Session() as session:
            await set_setting(session, "points_to_wallet_rate", "250")
            session.add(ResellerSetting(reseller_user_id=SHOP, key="loyalty_enabled", value="0"))
            await session.commit()
            for shop in (None, SHOP):
                together = await get_setting_values(session, keys, reseller_id=shop)
                single = {key: await get_setting(session, key, default, reseller_id=shop) for key, default in keys.items()}
                self.assertEqual(together, single)

    async def test_a_shop_never_reads_the_wheel_settings_of_the_main_shop(self) -> None:
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            await set_setting(session, "lucky_wheel_spin_cost_points", "77")
            await session.commit()
            self.assertEqual((await get_wheel_settings(session, reseller_id=None))["spin_cost"], 77)
            self.assertNotEqual((await get_wheel_settings(session, reseller_id=SHOP))["spin_cost"], 77)


class ShopSettingsLoadTests(PostgresTestCase):
    """The settings of a whole feature come with one query, in the shop they belong to."""

    async def _queries_of(self, load: Awaitable[object]) -> tuple[object, int]:
        seen: list[str] = []

        def note(_connection: object, _cursor: object, sql: str, *_rest: object) -> None:
            seen.append(sql)

        event.listen(self.engine.sync_engine, "before_cursor_execute", note)
        try:
            return await load, len([sql for sql in seen if "settings" in sql])
        finally:
            event.remove(self.engine.sync_engine, "before_cursor_execute", note)

    async def test_the_invite_gift_settings_are_read_together_and_per_shop(self) -> None:
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            await set_setting(session, "referral_gift_enabled", "1", reseller_id=0)
            await set_setting(session, "referral_gift_inviter_amount", "7", reseller_id=0)
            await set_setting(session, "referral_gift_hold_hours", "", reseller_id=0)
            await set_setting(session, "referral_gift_monthly_cap", "junk", reseller_id=0)
            await set_setting(session, "referral_gift_inviter_amount", "3", reseller_id=SHOP)
            main, queries = await self._queries_of(referral_gift_settings.load_settings(session, None))
            shop, _ = await self._queries_of(referral_gift_settings.load_settings(session, SHOP))
        self.assertEqual(queries, 1)
        self.assertEqual((main.enabled, main.inviter.amount), (True, 7))
        self.assertEqual(main.hold_hours, referral_gift_settings.DEFAULT_HOLD_HOURS)
        self.assertEqual(main.monthly_cap, referral_gift_settings.DEFAULT_MONTHLY_CAP)
        self.assertEqual((shop.enabled, shop.inviter.amount), (False, 3))

    async def test_the_cashback_settings_are_read_together_and_per_shop(self) -> None:
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            await set_setting(session, "cashback_enabled", "1", reseller_id=0)
            await set_setting(session, "cashback_combine", "sum", reseller_id=0)
            await set_setting(session, "cashback_hold_hours", "junk", reseller_id=0)
            await set_setting(session, "cashback_monthly_budget", "500", reseller_id=SHOP)
            main, queries = await self._queries_of(cashback_rules.load_settings(session, None))
            shop, _ = await self._queries_of(cashback_rules.load_settings(session, SHOP))
        self.assertEqual(queries, 1)
        self.assertEqual((main.enabled, main.combine, main.hold_hours, main.monthly_budget), (True, "sum", 24, 0))
        self.assertEqual((shop.enabled, shop.combine, shop.monthly_budget), (False, "best", 500))


class RepresentativesPageTests(RoutesHarness):
    async def test_the_list_reads_its_settings_together(self) -> None:
        async with AsyncSession(self.engine) as session:
            await set_setting(session, "reseller_panel_base_url", "https://shops.example.com/")
            await set_setting(session, "reseller_pg_panel_base_url", "https://panel.example.com/")
        seen: list[str] = []
        with patch("app.services.representative_unification.assert_live_parent_for_child", AsyncMock()):
            await self.call(OWNER_SESSION, "GET", "/resellers")
            event.listen(
                self.engine.sync_engine, "before_cursor_execute", lambda _c, _cu, sql, *_rest: seen.append(sql)
            )
            page = await self.call(OWNER_SESSION, "GET", "/resellers")
        self.assertEqual(page.status_code, 200)
        self.assertIn("https://shops.example.com", page.text)
        self.assertIn("https://panel.example.com", page.text)
        self.assertLessEqual(len([sql for sql in seen if "FROM settings" in sql]), 1)


class TicketListTests(PostgresTestCase):
    async def test_a_customer_with_many_tickets_gets_the_newest(self) -> None:
        async with self.Session() as session:
            await add_rows(session, [BotUser(id=5, telegram_id=905, referral_code="c5")])
            await add_rows(session, [Ticket(id=n, user_id=5, subject=f"t{n}") for n in range(1, CUSTOMER_TICKETS + 6)])
            await session.commit()
            shown = await list_user_tickets(session, 5)
        self.assertEqual(len(shown), CUSTOMER_TICKETS)
        self.assertEqual(shown[0].id, CUSTOMER_TICKETS + 5)


class IndexMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0189_referrer_plan_indexes.py"
        spec = importlib.util.spec_from_file_location("referrer_plan_indexes", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):

            def present() -> list[bool]:
                return [
                    name in {index["name"] for index in inspect(conn).get_indexes(table)}
                    for name, table, _column in migration.INDEXES
                ]

            migration.upgrade()
            migration.upgrade()
            self.assertEqual(present(), [True, True])
            migration.downgrade()
            self.assertEqual(present(), [False, False])
            migration.upgrade()
            self.assertEqual(present(), [True, True])
