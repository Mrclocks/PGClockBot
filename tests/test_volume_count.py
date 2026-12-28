"""The count of a shop's committed volume: paging, what counts, failures, overlaps and scheduling order."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch


from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, PgAdminSubscription, ResellerProfile, Role, UserService, VolumeHold
from app.services.billing import GB
from app.services.pasarguard import PasarGuardError
from app.services.volume_allocation import (
    NOT_COUNTED_MSG,
    VolumeAllocationError,
    committed_bytes,
    grant_volume_hold,
    hold_volume,
)
from app.services.volume_count import (
    IN_CHUNK,
    PAGE_SIZE,
    PanelListingIncomplete,
    PanelUserLimit,
    _recount_lock,
    count_is_stale,
    count_shop,
    customers_left_bytes,
    due_shop_ids,
    list_panel_users_for_admin,
    run_volume_count,
)
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]


class CountHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _shop(self, shop_id: int = 10, *, ceiling_gb: int = 10) -> ResellerProfile:
        async with self.Session() as session:
            session.add(
                BotUser(
                    id=shop_id,
                    telegram_id=1000 + shop_id,
                    role=Role.RESELLER.value,
                    referral_code=f"s{shop_id}",
                )
            )
            profile = ResellerProfile(
                user_id=shop_id,
                pg_admin_username=f"admin{shop_id}",
                billing_mode="fixed",
                allow_volume_oversell=False,
                is_active=True,
            )
            session.add(profile)
            session.add(
                PgAdminSubscription(
                    pg_username=f"admin{shop_id}",
                    base_gb=ceiling_gb,
                    extra_gb_purchased=0,
                )
            )
            await session.commit()
            await session.refresh(profile)
            return profile


def _paged(users: list[dict], *, total: int | None = None):
    async def get_users(*, admin, limit, offset):
        body = {"users": users[offset : offset + limit]}
        if total is not None:
            body["total"] = total
        return body

    return get_users


def _users(n: int, gb: int = 1, start: int = 1) -> list[dict]:
    return [{"id": i, "username": f"p{i}", "data_limit": gb * GB} for i in range(start, start + n)]


def _limits(rows: list[dict]) -> list[PanelUserLimit]:
    return [user for user in map(PanelUserLimit.from_row, rows) if user is not None]


class PaginationAndMatchTests(CountHarness):
    async def test_only_id_name_and_limit_are_kept_from_each_panel_row(self) -> None:
        rows = [
            {"id": 7, "username": " Mixed ", "data_limit": 3 * GB, "links": ["x" * 4096], "proxies": {"vless": {}}},
            {"id": True, "username": "bool-id", "data_limit": GB},
            {"id": "8", "username": "text-id", "data_limit": GB},
            {"id": 9, "username": "negative", "data_limit": -5},
        ]
        pg = AsyncMock(get_users=_paged(rows))
        self.assertEqual(
            await list_panel_users_for_admin(pg, "admin10"),
            [PanelUserLimit(7, "mixed", 3 * GB), PanelUserLimit(9, "negative", 0)],
        )

    async def test_every_page_is_collected(self) -> None:
        pg = AsyncMock(get_users=_paged(_users(PAGE_SIZE + 3), total=PAGE_SIZE + 3))
        self.assertEqual(len(await list_panel_users_for_admin(pg, "admin10")), PAGE_SIZE + 3)

    async def test_list_that_changes_while_paging_is_refused(self) -> None:
        pg = AsyncMock(get_users=_paged(_users(PAGE_SIZE + 3), total=PAGE_SIZE + 9))
        with self.assertRaises(PanelListingIncomplete):
            await list_panel_users_for_admin(pg, "admin10")

    async def test_a_cancelled_service_that_is_off_frees_what_was_left_of_it(self) -> None:
        await self._shop()
        async with self.Session() as session:
            session.add(BotUser(id=20, telegram_id=1020, role=Role.RESELLER.value, referral_code="s20"))
            session.add(BotUser(id=1, telegram_id=1, role=Role.USER.value, referral_code="u1"))
            await session.flush()
            session.add_all([
                UserService(bot_user_id=1, pg_user_id=1, pg_username="gone", shop_id=10, is_cancelled=True),
                UserService(bot_user_id=1, pg_user_id=2, pg_username="back", shop_id=10, is_cancelled=True),
                # Another shop's cancelled service with the same id frees nothing here.
                UserService(bot_user_id=1, pg_user_id=3, pg_username="other", shop_id=20, is_cancelled=True),
            ])
            await session.commit()
            rows = [
                {"id": 1, "username": "gone", "data_limit": 10 * GB, "used_traffic": 4 * GB, "status": "disabled"},
                {"id": 2, "username": "back", "data_limit": 10 * GB, "used_traffic": 4 * GB, "status": "active"},
                {"id": 3, "username": "other", "data_limit": 5 * GB, "used_traffic": 0, "status": "disabled"},
                {"id": 4, "username": "over", "data_limit": GB, "used_traffic": 2 * GB, "status": "limited"},
                {"id": 5, "username": "expired", "data_limit": 3 * GB, "used_traffic": GB, "status": "expired"},
                {"id": 6, "username": "unlimited", "data_limit": 0, "used_traffic": 9 * GB, "status": "active"},
            ]
            self.assertEqual(await customers_left_bytes(session, 10, _limits(rows)), (6 + 5 + 2) * GB)

    async def test_large_lists_are_matched_in_chunks(self) -> None:
        await self._shop()
        async with self.Session() as session:
            rows = [{**row, "status": "disabled"} for row in _users(IN_CHUNK * 2 + 5)]
            self.assertEqual(await customers_left_bytes(session, 10, _limits(rows)), (IN_CHUNK * 2 + 5) * GB)


class CountTests(CountHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        self.enterContext(patch("app.services.pasarguard.get_pg", return_value=self.panel))

    async def _shop(self, shop_id: int = 10, *, ceiling_gb: int = 10) -> ResellerProfile:
        self.panel.add(f"admin{shop_id}", gb=ceiling_gb)
        return await super()._shop(shop_id, ceiling_gb=ceiling_gb)

    async def _committed(self, shop_id: int = 10) -> int | None:
        async with self.Session() as session:
            return await committed_bytes(session, shop_id)

    async def _counted_at(self, shop_id: int, when: datetime | None, gb: int = 0) -> None:
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.user_id == shop_id)
                .values(committed_counted_at=when, committed_volume_bytes=gb * GB)
            )
            await session.commit()

    async def _sell(self, gb: int, *, key: str = "sale", shop_id: int = 10) -> None:
        async with self.Session() as session:
            hold = await hold_volume(session, shop_id=shop_id, delta_bytes=gb * GB, key=key)
            await grant_volume_hold(session, hold)
            await session.commit()

    async def test_using_volume_does_not_move_the_count(self) -> None:
        await self._shop()
        self.panel.add_customer("admin10", 1, gb=6)
        for _ in range(3):
            await count_shop(self.Session, 10)
            self.assertEqual(await self._committed(), 6 * GB)
            self.panel.use(1, 2)

    async def test_a_deleted_customer_frees_only_what_it_had_left(self) -> None:
        await self._shop()
        self.panel.add_customer("admin10", 1, gb=6)
        self.panel.use(1, 4)
        self.panel.customers.clear()
        await count_shop(self.Session, 10)
        self.assertEqual(await self._committed(), 4 * GB)

    async def test_customers_made_on_the_panel_block_the_sale_too(self) -> None:
        await self._shop(ceiling_gb=5)
        self.panel.add_customer("admin10", 50, gb=5)
        with self.assertRaises(VolumeAllocationError):
            await self._sell(1)

    async def test_a_refused_sale_counts_again_first(self) -> None:
        await self._shop(ceiling_gb=5)
        self.panel.add_customer("admin10", 50, gb=5)
        with self.assertRaises(VolumeAllocationError):
            await self._sell(1)
        self.panel.customers.clear()
        with patch("app.services.volume_count.RECOUNT_GAP", timedelta(0)):
            await self._sell(5)

    async def test_an_outage_keeps_the_last_count_and_it_decides(self) -> None:
        await self._shop(ceiling_gb=5)
        await self._counted_at(10, datetime.now(timezone.utc) - timedelta(hours=2), gb=3)
        self.panel.unreadable.add("admin10")
        self.assertIsNotNone((await run_volume_count(self.Session))[0].error)
        self.assertEqual(await self._committed(), 3 * GB)
        await self._sell(2)
        with self.assertRaises(VolumeAllocationError):
            await self._sell(1, key="too-much")

    async def test_a_shop_never_counted_sells_nothing_while_the_panel_is_silent(self) -> None:
        await self._shop(ceiling_gb=5)
        self.panel.unreadable.add("admin10")
        with self.assertRaises(VolumeAllocationError) as refused:
            await self._sell(1)
        self.assertEqual(refused.exception.message, NOT_COUNTED_MSG)

    async def test_a_sale_during_a_count_is_not_lost(self) -> None:
        await self._shop(ceiling_gb=5)
        await count_shop(self.Session, 10)
        listed = self.panel.get_users

        async def list_then_sell(**params: object) -> dict:
            rows = await listed(**params)
            await self._sell(4)
            self.panel.add_customer("admin10", 1, gb=4)
            return rows

        with patch.object(self.panel, "get_users", list_then_sell):
            await count_shop(self.Session, 10)
        self.assertEqual(await self._committed(), 4 * GB)
        with self.assertRaises(VolumeAllocationError):
            await self._sell(2, key="second")
        await count_shop(self.Session, 10)
        self.assertEqual(await self._committed(), 4 * GB)

    async def test_the_count_that_began_later_wins(self) -> None:
        await self._shop()
        await self._counted_at(10, datetime.now(timezone.utc) + timedelta(minutes=1), gb=7)
        self.panel.add_customer("admin10", 1, gb=2)
        await count_shop(self.Session, 10)
        self.assertEqual(await self._committed(), 7 * GB)

    async def test_sales_while_oversell_was_on_are_counted_when_it_is_turned_off(self) -> None:
        await self._shop(ceiling_gb=5)
        await count_shop(self.Session, 10)
        await self._allow_oversell(True)
        await self._sell(4)
        self.panel.add_customer("admin10", 1, gb=4)
        await self._allow_oversell(False)
        with self.assertRaises(VolumeAllocationError):
            await self._sell(2, key="after")

    async def _allow_oversell(self, allow: bool) -> None:
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).values(allow_volume_oversell=allow))
            await session.commit()

    async def test_the_previous_version_ignores_a_granted_hold(self) -> None:
        await self._shop()
        await self._sell(3)
        async with self.Session() as session:
            still_counted = await session.scalar(
                select(func.count()).select_from(VolumeHold).where(VolumeHold.expires_at > func.clock_timestamp())
            )
        self.assertEqual(still_counted, 0)

    async def test_one_bad_shop_does_not_stop_others(self) -> None:
        await self._shop(shop_id=10)
        await self._shop(shop_id=20)
        self.panel.unreadable.add("admin10")
        self.panel.add_customer("admin20", 7, gb=2)
        by_shop = {result.shop_id: result for result in await run_volume_count(self.Session)}
        self.assertIsNotNone(by_shop[10].error)
        self.assertEqual(by_shop[20].committed_bytes, 2 * GB)
        self.assertIsNone(await self._committed(10))
        self.assertEqual(await self._committed(20), 2 * GB)

    async def test_recently_counted_shops_wait_and_oldest_go_first(self) -> None:
        now = datetime.now(timezone.utc)
        for shop_id, synced in ((10, now), (20, now - timedelta(hours=3)), (30, None), (40, now - timedelta(hours=1))):
            await self._shop(shop_id=shop_id)
            async with self.Session() as session:
                row = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop_id))
                row.committed_counted_at = synced
                await session.commit()
        async with self.Session() as session:
            self.assertEqual(await due_shop_ids(session, period_minutes=15), [30, 20, 40])
            self.assertEqual(await due_shop_ids(session, period_minutes=15, limit=1), [30])

    async def _failed(self, shop_id: int) -> tuple[int, datetime | None]:
        async with self.Session() as session:
            row = await session.execute(
                select(ResellerProfile.volume_count_failures, ResellerProfile.volume_count_failed_at)
                .where(ResellerProfile.user_id == shop_id)
            )
            return tuple(row.one())

    async def _due(self, **limits: int) -> list[int]:
        async with self.Session() as session:
            return await due_shop_ids(session, period_minutes=15, **limits)

    async def _tried(self, shop_id: int, *, failures: int, minutes_ago: float) -> None:
        when = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        async with self.Session() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.user_id == shop_id)
                .values(volume_count_failures=failures, volume_count_failed_at=when)
            )
            await session.commit()

    async def test_a_shop_that_cannot_be_counted_does_not_take_the_place_of_the_others(self) -> None:
        for shop_id in (10, 20):
            await self._shop(shop_id=shop_id)
        self.panel.unreadable.add("admin10")
        with patch("app.services.volume_count.DUE_BATCH", 1):
            self.assertEqual(await self._due(limit=1), [10])
            await run_volume_count(self.Session)
        await self._counted_at(20, None)
        self.assertEqual(await self._due(), [20])

    async def test_each_failure_doubles_the_wait_up_to_the_cap(self) -> None:
        await self._shop()
        for failures, waits in ((1, 2), (3, 8), (5, 30), (40, 30)):
            with self.subTest(failures=failures):
                await self._tried(10, failures=failures, minutes_ago=waits - 0.5)
                self.assertEqual(await self._due(), [])
                await self._tried(10, failures=failures, minutes_ago=waits + 0.5)
                self.assertEqual(await self._due(), [10])

    async def test_a_waiting_shop_comes_back_among_the_others_and_not_after_all_of_them(self) -> None:
        now = datetime.now(timezone.utc)
        for shop_id, minutes in ((10, 300), (20, 60), (30, 20)):
            await self._shop(shop_id=shop_id)
            await self._counted_at(shop_id, now - timedelta(minutes=minutes))
        await self._tried(10, failures=5, minutes_ago=40)
        self.assertEqual(await self._due(), [20, 10, 30])

    async def test_a_count_that_works_forgets_the_failures(self) -> None:
        await self._shop()
        self.panel.unreadable.add("admin10")
        await run_volume_count(self.Session)
        failures, failed_at = await self._failed(10)
        self.assertEqual(failures, 1)
        self.assertIsNotNone(failed_at)
        self.panel.unreadable.clear()
        await self._tried(10, failures=1, minutes_ago=3)
        await run_volume_count(self.Session)
        self.assertEqual(tuple(await self._failed(10)), (0, None))

    async def test_many_shops_share_one_read_of_the_admins(self) -> None:
        for shop_id in (10, 20, 30):
            await self._shop(shop_id=shop_id)
            self.panel.add_customer(f"admin{shop_id}", shop_id, gb=2)
        with (
            patch.object(self.panel, "get_admin", AsyncMock(side_effect=AssertionError("asked alone"))),
            patch.object(self.panel, "get_admins", AsyncMock(side_effect=self.panel.get_admins)) as listed,
        ):
            results = await run_volume_count(self.Session)
        self.assertEqual([one.committed_bytes for one in results], [2 * GB] * 3)
        self.assertEqual(listed.await_count, 1)

    async def test_the_admins_use_is_read_after_every_customer_list(self) -> None:
        for shop_id in (10, 20):
            await self._shop(shop_id=shop_id)
            self.panel.add_customer(f"admin{shop_id}", shop_id, gb=5)
        listed = self.panel.get_users

        async def list_then_use(**params: Any) -> dict:
            rows = await listed(**params)
            self.panel.use(10 if params["admin"] == "admin10" else 20, 3)
            return rows

        with patch.object(self.panel, "get_users", list_then_use):
            await run_volume_count(self.Session)
        # Traffic in between is counted twice, never missed.
        self.assertEqual([await self._committed(10), await self._committed(20)], [8 * GB, 8 * GB])

    async def test_a_refused_admin_list_falls_back_to_one_read_each(self) -> None:
        for shop_id in (10, 20):
            await self._shop(shop_id=shop_id)
            self.panel.add_customer(f"admin{shop_id}", shop_id, gb=2)
        with patch.object(self.panel, "get_admins", AsyncMock(side_effect=PasarGuardError("no", status_code=403))):
            results = await run_volume_count(self.Session)
        self.assertEqual([one.committed_bytes for one in results], [2 * GB] * 2)

    async def test_an_admin_missing_on_the_panel_keeps_its_count_and_the_others_go_on(self) -> None:
        for shop_id in (10, 20):
            await self._shop(shop_id=shop_id)
        await self._counted_at(10, datetime.now(timezone.utc) - timedelta(hours=1), gb=4)
        del self.panel.admins["admin10"]
        by_shop = {result.shop_id: result for result in await run_volume_count(self.Session)}
        self.assertIsNotNone(by_shop[10].error)
        self.assertEqual(await self._committed(10), 4 * GB)
        self.assertIsNone(by_shop[20].error)

    async def test_a_silent_panel_ends_the_run_and_the_next_one_starts_with_the_rest(self) -> None:
        for shop_id in (10, 20, 30):
            await self._shop(shop_id=shop_id)
        self.panel.unreadable.update({"admin10", "admin20", "admin30"})
        with patch("app.services.volume_count.ADMIN_READ_CHUNK", 2):
            self.assertEqual(sorted(one.shop_id for one in await run_volume_count(self.Session)), [10, 20])
        self.assertEqual(await self._due(), [30])

    def test_stale_after_two_periods(self) -> None:
        now = datetime.now(timezone.utc)
        self.assertTrue(count_is_stale(now - timedelta(minutes=31), period_minutes=15, now=now))
        self.assertFalse(count_is_stale(now - timedelta(minutes=20), period_minutes=15, now=now))
        self.assertTrue(count_is_stale(None, period_minutes=15, now=now))


class RecountLockTests(unittest.TestCase):
    def test_sales_that_wait_together_work_again_in_a_new_event_loop(self) -> None:
        async def wait_together() -> int:
            done = []

            async def one() -> None:
                async with _recount_lock(10):
                    await asyncio.sleep(0)
                    done.append(1)

            await asyncio.gather(one(), one(), one())
            return len(done)

        self.assertEqual([asyncio.run(wait_together()) for _loop in range(2)], [3, 3])


class MigrationTests(unittest.TestCase):
    def test_migration_upgrade_twice_and_downgrade(self) -> None:
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(
            "ext_mig", ROOT / "alembic/versions/0066_external_volume_allocation.py"
        )
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE reseller_profiles ("
                    "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
                    "allow_volume_oversell BOOLEAN NOT NULL DEFAULT true)"
                )
            )
            conn.execute(text("INSERT INTO reseller_profiles VALUES (1, 10, true)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                row = conn.execute(
                    text(
                        "SELECT external_allocated_bytes, external_alloc_synced_at "
                        "FROM reseller_profiles"
                    )
                ).one()
                self.assertEqual(int(row[0]), 0)
                self.assertIsNone(row[1])
                migration.downgrade()
                cols = {c["name"] for c in sa.inspect(conn).get_columns("reseller_profiles")}
                self.assertNotIn("external_allocated_bytes", cols)
                migration.upgrade()
                cols = {c["name"] for c in sa.inspect(conn).get_columns("reseller_profiles")}
                self.assertIn("external_allocated_bytes", cols)
        engine.dispose()


class CountRetriesMigrationTests(unittest.TestCase):
    def test_a_filled_database_keeps_its_rows_up_twice_and_down(self) -> None:
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("retry_mig", ROOT / "alembic/versions/0204_volume_count_retries.py")
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.downgrade()
            conn.execute(text("CREATE TABLE reseller_profiles (id INTEGER PRIMARY KEY, user_id INTEGER)"))
            conn.execute(text("INSERT INTO reseller_profiles VALUES (1, 10)"))
            migration.upgrade()
            migration.upgrade()
            row = conn.execute(text(
                "SELECT user_id, volume_count_failures, volume_count_failed_at FROM reseller_profiles"
            )).one()
            self.assertEqual(tuple(row), (10, 0, None))
            migration.downgrade()
            migration.downgrade()
            self.assertEqual({c["name"] for c in sa.inspect(conn).get_columns("reseller_profiles")}, {"id", "user_id"})
            self.assertEqual(conn.execute(text("SELECT user_id FROM reseller_profiles")).scalar(), 10)


class CommittedVolumeMigrationTests(unittest.TestCase):
    def test_a_filled_database_keeps_its_rows_up_twice_and_down(self) -> None:
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("count_mig", ROOT / "alembic/versions/0202_committed_volume.py")
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE reseller_profiles (id INTEGER PRIMARY KEY, external_allocated_bytes BIGINT)"))
            conn.execute(text("CREATE TABLE volume_holds (id INTEGER PRIMARY KEY, bytes BIGINT, expires_at TIMESTAMPTZ)"))
            conn.execute(text("INSERT INTO reseller_profiles VALUES (1, 77)"))
            conn.execute(text("INSERT INTO volume_holds VALUES (1, 5, now())"))

            def names(table: str) -> set[str]:
                return {column["name"] for column in sa.inspect(conn).get_columns(table)}

            before = names("reseller_profiles"), names("volume_holds")
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertEqual(
                    conn.execute(text(
                        "SELECT external_allocated_bytes, committed_volume_bytes, committed_counted_at FROM reseller_profiles"
                    )).one(), (77, None, None),
                )
                self.assertEqual(conn.execute(text("SELECT bytes, granted_at FROM volume_holds")).one(), (5, None))
                migration.downgrade()
                self.assertEqual((names("reseller_profiles"), names("volume_holds")), before)
                self.assertEqual(conn.execute(text("SELECT external_allocated_bytes FROM reseller_profiles")).scalar(), 77)


if __name__ == "__main__":
    unittest.main()
