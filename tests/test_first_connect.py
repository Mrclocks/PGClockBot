"""«تبریک! متصل شدی»: queued once per on-hold service, sent by the notice queue through the shop's own bot, and a safe migration."""
from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, CustomerNotice, UserService
from app.services import first_connect as watch
from app.services.customer_action_notices import deliver_notice
from app.services.customer_notice_queue import process_notice_batch
from app.services.first_connect_texts import ACTION, ENABLED_KEY, TEXT_KEY
from app.services.users import _SETTINGS_CACHE, clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
ON_HOLD = {"status": "on_hold", "used_traffic": 0, "online_at": None}
CONNECTED = {"status": "active", "used_traffic": 1024, "online_at": "2026-12-10T08:00:00"}
NEVER_HELD = {"status": "active", "used_traffic": 0, "online_at": None}


class FakePanel:
    """Answers the batched user list with the configured state of each service."""

    def __init__(self) -> None:
        self.states: dict[int, dict | None] = {}
        self.read_ids: list[int] = []

    async def list_users_by_ids(self, ids):
        self.read_ids.extend(ids)
        rows = []
        for pg_id in ids:
            state = self.states.get(pg_id, ON_HOLD)
            if state is not None:
                rows.append({"id": pg_id, "username": f"svc{pg_id}", **state})
        return {"users": rows}

    async def subscription_info(self, token):
        raise RuntimeError("panel down")


class WatchCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        _SETTINGS_CACHE.clear()
        self.now = datetime.now(timezone.utc)
        async with self.Session() as session:
            session.add(BotUser(id=2, telegram_id=1002, referral_code="shop2", role="reseller"))
            await session.flush()
            session.add_all([
                BotUser(id=1, telegram_id=1001, referral_code="c1"),
                BotUser(id=4, telegram_id=1004, referral_code="c4", reseller_id=2),
                BotUser(id=5, telegram_id=1005, referral_code="c5", is_blocked=True),
            ])
            await session.flush()
            session.add_all([
                self.service(10, 1),
                self.service(11, 4, shop_id=2),
                self.service(15, 5),
                self.service(16, 1, is_cancelled=True),
                self.service(17, 1, age_days=200),
            ])
            await session.commit()
        clear_settings_cache()
        self.panel = FakePanel()
        self.platform_bot, self.shop_bot = AsyncMock(), AsyncMock()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        clear_settings_cache()

    def service(self, service_id: int, user_id: int, *, shop_id: int | None = None, age_days: int = 1,
                is_cancelled: bool = False) -> UserService:
        return UserService(
            id=service_id, bot_user_id=user_id, pg_user_id=service_id, pg_username=f"svc{service_id}",
            shop_id=shop_id, remark="order:1", subscription_token=f"tok{service_id}", is_cancelled=is_cancelled,
            created_at=self.now - timedelta(days=age_days),
        )

    async def bot_for(self, shop_id: int | None):
        return {None: self.platform_bot, 2: self.shop_bot}.get(shop_id)

    async def run_watch(self, *, minutes_later: int = 0) -> int:
        async with self.Session() as session:
            return await watch.run_first_connect_watch(
                session, self.panel, now=self.now + timedelta(minutes=minutes_later)
            )

    async def connect(self, *service_ids: int) -> int:
        """Let the watch see the services waiting, then connected; returns how many notices were queued."""
        await self.run_watch()
        for service_id in service_ids:
            self.panel.states[service_id] = CONNECTED
        return await self.run_watch(minutes_later=5)

    async def deliver(self, *, minutes_later: int = 0) -> int:
        """Run one batch of the customer notice worker, as its scheduler job does."""
        async with self.Session() as session:
            async def send(notice: CustomerNotice):
                return await deliver_notice(session, self.bot_for, notice)

            return await process_notice_batch(session, send, now=self.now + timedelta(minutes=minutes_later))

    async def notices(self) -> list[CustomerNotice]:
        async with self.Session() as session:
            return list(await session.scalars(select(CustomerNotice).order_by(CustomerNotice.id)))

    async def row(self, service_id: int) -> UserService:
        async with self.Session() as session:
            return await session.get(UserService, service_id)


class FirstConnectWatchTests(WatchCase):
    async def test_a_waiting_service_that_connects_is_congratulated_once(self) -> None:
        self.assertEqual(await self.run_watch(), 0)
        self.assertIsNotNone((await self.row(10)).on_hold_seen_at)
        self.panel.states[10] = CONNECTED
        self.assertEqual(await self.run_watch(minutes_later=5), 1)
        [notice] = await self.notices()
        self.assertEqual((notice.action, notice.telegram_id, notice.service_id, notice.shop_id, notice.status),
                         (ACTION, 1001, 10, None, "pending"))
        row = await self.row(10)
        self.assertIsNotNone(row.first_connect_done_at)
        self.assertEqual(row.first_connected_at, datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(await self.deliver(), 1)
        self.platform_bot.send_message.assert_awaited_once()
        chat_id, body = self.platform_bot.send_message.await_args.args
        self.assertEqual(chat_id, 1001)
        self.assertIn("تبریک! متصل شدی", body)
        self.assertIn("svc10", body)
        self.assertEqual(await self.run_watch(minutes_later=10), 0)
        self.assertEqual(await self.deliver(minutes_later=10), 0)
        self.platform_bot.send_message.assert_awaited_once()
        self.assertEqual([n.status for n in await self.notices()], ["sent"])

    async def test_a_service_never_seen_waiting_is_closed_without_a_message(self) -> None:
        self.panel.states[10] = NEVER_HELD
        await self.run_watch()
        self.assertEqual(await self.notices(), [])
        self.assertIsNotNone((await self.row(10)).first_connect_done_at)
        self.assertIsNone((await self.row(10)).first_connected_at)

    async def test_a_shop_service_is_congratulated_by_the_shop_bot_only(self) -> None:
        await self.connect(11)
        self.assertEqual([n.shop_id for n in await self.notices()], [2])
        await self.deliver()
        self.shop_bot.send_message.assert_awaited_once()
        self.assertEqual(self.shop_bot.send_message.await_args.args[0], 1004)
        self.platform_bot.send_message.assert_not_awaited()

    async def test_a_shop_with_the_notice_off_is_not_read_and_leaves_the_watch(self) -> None:
        async with self.Session() as session:
            await set_setting(session, ENABLED_KEY, "0", reseller_id=2)
        clear_settings_cache()
        await self.run_watch()
        self.assertNotIn(11, self.panel.read_ids)
        self.assertIsNotNone((await self.row(11)).first_connect_done_at)
        self.assertIsNone((await self.row(10)).first_connect_done_at)

    async def test_the_shop_text_is_used_and_customer_values_are_escaped(self) -> None:
        async with self.Session() as session:
            await set_setting(session, TEXT_KEY, "وصل شدی {service_name} در {shop_title}")
            await set_setting(session, "shop_title", "<b>Shop</b>")
        clear_settings_cache()
        await self.connect(10)
        await self.deliver()
        body = self.platform_bot.send_message.await_args.args[1]
        self.assertTrue(body.startswith("وصل شدی svc10"))
        self.assertIn("&lt;b&gt;Shop&lt;/b&gt;", body)

    async def test_a_blocked_customer_gets_no_notice_and_leaves_the_watch(self) -> None:
        self.assertEqual(await self.connect(10, 15), 1)
        self.assertEqual([n.service_id for n in await self.notices()], [10])
        self.assertIsNotNone((await self.row(15)).first_connect_done_at)

    async def test_a_flood_limited_notice_is_sent_after_the_wait(self) -> None:
        await self.connect(10)
        self.platform_bot.send_message.side_effect = TelegramRetryAfter(method=None, message="flood", retry_after=30)
        await self.deliver()
        [notice] = await self.notices()
        self.assertEqual(notice.status, "pending")
        self.assertEqual(notice.next_attempt_at, self.now + timedelta(seconds=31))
        self.platform_bot.send_message.side_effect = None
        self.assertEqual(await self.deliver(), 0)  # still inside the wait
        self.assertEqual(await self.deliver(minutes_later=1), 1)
        self.assertEqual(self.platform_bot.send_message.await_count, 2)
        self.assertEqual([n.status for n in await self.notices()], ["sent"])

    async def test_a_customer_who_blocked_the_bot_is_not_retried(self) -> None:
        await self.connect(10)
        self.platform_bot.send_message.side_effect = TelegramForbiddenError(method=None, message="blocked")
        await self.deliver()
        await self.deliver(minutes_later=5)
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual([n.status for n in await self.notices()], ["skipped"])

    async def test_a_send_with_an_unknown_outcome_goes_to_review_and_is_not_repeated(self) -> None:
        await self.connect(10)
        self.platform_bot.send_message.side_effect = RuntimeError("connection reset after the request")
        await self.deliver()
        self.platform_bot.send_message.side_effect = None
        await self.deliver(minutes_later=10)
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual([n.status for n in await self.notices()], ["review"])

    async def test_an_unread_service_stays_watched_and_old_or_cancelled_services_are_skipped(self) -> None:
        self.panel.states[10] = None
        await self.run_watch()
        row = await self.row(10)
        self.assertIsNone(row.on_hold_seen_at)
        self.assertIsNone(row.first_connect_done_at)
        self.assertNotIn(16, self.panel.read_ids)
        self.assertNotIn(17, self.panel.read_ids)

    async def test_a_second_claim_of_the_same_service_loses_and_queues_nothing(self) -> None:
        async with self.Session() as session:
            item = watch.WatchItem(await session.get(UserService, 10), await session.get(BotUser, 1), {})
            first = await watch.claim_first_connect(session, item, connected_at=self.now, now=self.now)
            second = await watch.claim_first_connect(session, item, connected_at=self.now, now=self.now)
        self.assertEqual((first, second), (True, False))
        self.assertEqual(len(await self.notices()), 1)

    async def test_a_waiting_service_checked_in_this_run_is_not_read_twice(self) -> None:
        await self.run_watch()
        self.assertEqual(sorted(self.panel.read_ids), [10, 11, 15])


class ClassifyTests(unittest.TestCase):
    def test_outcomes(self) -> None:
        self.assertEqual(watch.classify(ON_HOLD, seen_waiting=True), watch.Outcome.WAITING)
        self.assertEqual(watch.classify(CONNECTED, seen_waiting=True), watch.Outcome.CONNECTED)
        self.assertEqual(watch.classify(CONNECTED, seen_waiting=False), watch.Outcome.CLOSE)
        self.assertEqual(watch.classify(NEVER_HELD, seen_waiting=True), watch.Outcome.CLOSE)
        self.assertEqual(watch.classify({"status": "active", "used_traffic": True}, seen_waiting=True), watch.Outcome.CLOSE)


class FirstConnectMigrationTests(unittest.TestCase):
    def test_connected_services_are_closed_and_upgrade_twice_then_downgrade_keeps_them(self) -> None:
        spec = importlib.util.spec_from_file_location("connect_migration", ROOT / "alembic/versions/0166_first_connect_watch.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, activity_online_at TIMESTAMPTZ)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, now()), (2, NULL)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                done = dict(conn.execute(text("SELECT id, first_connect_done_at IS NOT NULL FROM user_services")).all())
                self.assertEqual(done, {1: True, 2: False})
                conn.execute(text("INSERT INTO user_services VALUES (3, now())"))
                migration.upgrade()
                # The rerun leaves a service added after the columns existed to the watch.
                self.assertIsNone(conn.execute(text("SELECT first_connect_done_at FROM user_services WHERE id = 3")).scalar())
                migration.downgrade()
                self.assertEqual(conn.execute(text("SELECT count(*) FROM user_services")).scalar(), 3)
                migration.downgrade()
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
