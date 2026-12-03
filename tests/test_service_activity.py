"""The activity sweep caches each service's connection and current-period usage, and the «بدون اتصال اخیر» and
«حجم رو به اتمام» audiences pick customers from that cache inside one tenant, never from a stale one."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Base, BotUser, UserService
from app.services.broadcast_audience import audience_clause, make_spec
from app.services.service_activity import BATCH_SIZE, FRESH_FOR, record_activity, sweep_service_activity
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
GB = 1024**3
NOW = datetime.now(timezone.utc)
OLD = NOW - timedelta(days=60)
SHOP, OTHER_SHOP = 50, 60


def _panel_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(tzinfo=None).isoformat()


class FakePanel:
    """Answers the batched user list; ``silent`` ids are left out, as when the panel does not know them."""

    def __init__(self, session: AsyncSession, rows: dict[int, dict]) -> None:
        self.session = session
        self.rows = rows
        self.silent: set[int] = set()
        self.calls_inside_transaction = 0

    async def list_users_by_ids(self, ids: list[int]) -> dict:
        self.calls_inside_transaction += int(self.session.in_transaction())
        return {"users": [self.rows[i] for i in ids if i in self.rows and i not in self.silent]}

    async def subscription_info(self, token: str) -> dict | None:
        return None


def _row(pg_id: int, *, online: datetime | None, used: int, limit: int, **extra) -> dict:
    return {"id": pg_id, "username": f"u{pg_id}", "status": "active", "expire": int((NOW + timedelta(days=20)).timestamp()),
            "online_at": _panel_time(online) if online else None, "used_traffic": used, "data_limit": limit, **extra}


class SweepTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
        await self.session.flush()
        self.session.add_all([
            UserService(id=i, bot_user_id=1, pg_user_id=i, pg_username=f"u{i}", subscription_token=f"t{i}")
            for i in (1, 2, 3, 4)
        ] + [
            UserService(id=5, bot_user_id=1, pg_user_id=5, pg_username="u5", subscription_token="t5", is_cancelled=True),
            UserService(id=6, bot_user_id=1, pg_user_id=6, pg_username="u6", subscription_token="t6", panel_missing_at=NOW),
        ])
        await self.session.commit()
        online = NOW - timedelta(hours=3)
        self.panel = FakePanel(self.session, {
            1: _row(1, online=online, used=3 * GB, limit=10 * GB),
            2: _row(2, online=None, used=0, limit=0),
            # Usage started at 4 GB with the last renewal: the period has 1 of 6 GB used.
            3: _row(3, online=online, used=5 * GB, limit=10 * GB),
            4: {"id": 4, "username": "u4", "status": "active", "expire": 0, "used_traffic": GB, "data_limit": 0},
            5: _row(5, online=online, used=GB, limit=GB),
            6: _row(6, online=online, used=GB, limit=GB),
        })
        service = await self.session.get(UserService, 3)
        service.period_used_baseline_bytes = 4 * GB
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def service(self, service_id: int) -> UserService:
        self.session.expire_all()
        return await self.session.get(UserService, service_id)

    async def test_a_sweep_caches_connection_and_period_usage(self) -> None:
        result = await sweep_service_activity(self.session, self.panel, now=NOW)
        self.assertEqual((result.read, result.next_after_id), (3, 0))
        first = await self.service(1)
        self.assertEqual(int(first.activity_online_at.timestamp()), int((NOW - timedelta(hours=3)).timestamp()))
        self.assertEqual((first.activity_used_bytes, first.activity_limit_bytes), (3 * GB, 10 * GB))
        self.assertEqual(first.quota_status, "active", "the quota cache is refreshed from the same answer")
        never = await self.service(2)
        self.assertIsNone(never.activity_online_at)
        self.assertEqual((never.activity_used_bytes, never.activity_limit_bytes), (0, 0))
        renewed = await self.service(3)
        self.assertEqual((renewed.activity_used_bytes, renewed.activity_limit_bytes), (1 * GB, 6 * GB))
        self.assertEqual(self.panel.calls_inside_transaction, 0, "no transaction is open during the panel call")

    async def test_an_answer_without_a_connection_time_is_not_stored_as_never_connected(self) -> None:
        await sweep_service_activity(self.session, self.panel, now=NOW)
        self.assertIsNone((await self.service(4)).activity_synced_at)

    async def test_cancelled_and_missing_services_are_not_read(self) -> None:
        await sweep_service_activity(self.session, self.panel, now=NOW)
        for service_id in (5, 6):
            self.assertIsNone((await self.service(service_id)).activity_synced_at)

    async def test_a_service_the_panel_did_not_answer_for_keeps_its_old_values(self) -> None:
        earlier = NOW - timedelta(hours=1)
        await sweep_service_activity(self.session, self.panel, now=earlier)
        self.panel.silent.add(1)
        self.panel.rows[2]["used_traffic"] = 2 * GB
        await sweep_service_activity(self.session, self.panel, now=NOW)
        kept = await self.service(1)
        self.assertEqual((kept.activity_synced_at, kept.activity_used_bytes), (earlier, 3 * GB))
        updated = await self.service(2)
        self.assertEqual((updated.activity_synced_at, updated.activity_used_bytes), (NOW, 2 * GB))

    async def test_a_run_is_bounded_and_the_next_one_continues_after_it(self) -> None:
        self.session.add_all([
            UserService(id=100 + i, bot_user_id=1, pg_user_id=100 + i, pg_username=f"u{100 + i}", subscription_token=f"x{i}")
            for i in range(BATCH_SIZE)
        ])
        await self.session.commit()
        first = await sweep_service_activity(self.session, self.panel, now=NOW, batches=1)
        self.assertEqual(first.next_after_id, 100 + BATCH_SIZE - 5)
        second = await sweep_service_activity(self.session, self.panel, now=NOW, after_id=first.next_after_id, batches=1)
        self.assertEqual(second.next_after_id, 0)

    def test_malformed_numbers_are_stored_as_unknown(self) -> None:
        service = UserService(id=9, bot_user_id=1, pg_username="u9")
        self.assertTrue(record_activity(service, {"online_at": "garbage", "used_traffic": True, "data_limit": -5}, now=NOW))
        self.assertEqual((service.activity_online_at, service.activity_used_bytes, service.activity_limit_bytes), (None, None, None))
        self.assertFalse(record_activity(service, {"error": "upstream_unavailable", "online_at": None, "used_traffic": 0}, now=NOW))


def _user(user_id: int, *, shop: int | None = None, role: str = "user") -> BotUser:
    return BotUser(id=user_id, telegram_id=2000 + user_id, referral_code=f"a{user_id}", role=role, reseller_id=shop, created_at=OLD)


def _service(user_id: int, *, online: datetime | None, used: int = 0, limit: int = 10 * GB, synced: datetime | None = NOW,
             shop: int | None = None, created: datetime = OLD, expires: datetime | None = NOW + timedelta(days=20),
             status: str = "active") -> UserService:
    return UserService(
        bot_user_id=user_id, pg_username=f"s{user_id}-{used}-{online}", shop_id=shop, created_at=created,
        quota_expire_at=expires, quota_status=status, quota_synced_at=NOW,
        activity_synced_at=synced, activity_online_at=online, activity_used_bytes=used, activity_limit_bytes=limit,
    )


class ActivitySegmentTests(unittest.IsolatedAsyncioTestCase):
    """Platform: 1 idle, 2 never connected, 3 connected yesterday, 4 one idle and one used service, 5 stale cache,
    6 service created two days ago, 7 idle but expired, 8 nearly used up, 9 unlimited volume, 10 half used.
    Shop 50: 21 idle and nearly used up. Shop 60: 31 idle and nearly used up."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        s = self.session
        s.add_all([_user(SHOP, role="reseller"), _user(OTHER_SHOP, role="reseller")])
        await s.flush()
        s.add_all([_user(i) for i in range(1, 11)] + [_user(21, shop=SHOP), _user(31, shop=OTHER_SHOP)])
        await s.flush()
        idle = NOW - timedelta(days=12)
        s.add_all([
            _service(1, online=idle),
            _service(2, online=None),
            _service(3, online=NOW - timedelta(days=1)),
            _service(4, online=idle), _service(4, online=NOW - timedelta(hours=2)),
            _service(5, online=idle, used=9 * GB, synced=NOW - FRESH_FOR - timedelta(hours=1)),
            _service(6, online=None, created=NOW - timedelta(days=2)),
            _service(7, online=idle, used=10 * GB, expires=NOW - timedelta(days=1), status="expired"),
            _service(8, online=NOW, used=8 * GB),
            _service(9, online=NOW, used=500 * GB, limit=0),
            _service(10, online=NOW, used=5 * GB),
            _service(21, online=idle, used=9 * GB, shop=SHOP),
            _service(31, online=idle, used=9 * GB, shop=OTHER_SHOP),
        ])
        await s.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def ids(self, segment: str, shop_id: int | None = None, **kw) -> list[int]:
        spec = make_spec(segment, shop_id=shop_id, as_of=NOW, **kw)
        rows = await self.session.scalars(select(BotUser.id).where(*audience_clause(spec, shop_id=shop_id)).order_by(BotUser.id))
        return list(rows)

    async def test_idle_picks_services_unused_in_the_window_from_a_fresh_cache(self) -> None:
        self.assertEqual(await self.ids("idle"), [1, 2])

    async def test_a_wider_window_leaves_out_who_connected_inside_it(self) -> None:
        self.assertEqual(await self.ids("idle", days=15), [2])
        self.assertEqual(await self.ids("idle", days=1), [1, 2, 6])

    async def test_quota_low_picks_the_share_used_of_limited_volume(self) -> None:
        self.assertEqual(await self.ids("quota_low"), [8])

    async def test_shop_audiences_hold_only_that_shops_customers(self) -> None:
        for segment in ("idle", "quota_low"):
            with self.subTest(segment=segment):
                self.assertEqual(await self.ids(segment, shop_id=SHOP), [21])
                self.assertEqual(await self.ids(segment, shop_id=OTHER_SHOP), [31])


class ActivityMigrationTests(unittest.TestCase):
    COLUMNS = {"activity_synced_at", "activity_online_at", "activity_used_bytes", "activity_limit_bytes"}

    def test_upgrade_twice_and_downgrade_keep_existing_services(self) -> None:
        spec = importlib.util.spec_from_file_location("service_activity_migration", ROOT / "alembic/versions/0155_service_activity.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, 'kept')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("user_services")}
                self.assertTrue(self.COLUMNS <= columns)
                migration.downgrade()
                migration.downgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("user_services")}
                self.assertFalse(self.COLUMNS & columns)
                self.assertEqual(conn.execute(text("SELECT pg_username FROM user_services")).scalar(), "kept")
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
