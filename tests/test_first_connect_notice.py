"""First-connect notice: once per service, purchased only, per-shop switch, shop bots only."""
import asyncio
import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramForbiddenError
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, UserService
from app.services import first_connect_notice as notice
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
CONNECTED = {"status": "active", "used_traffic": 12000, "online_at": "2026-12-12T10:00:00"}
UNUSED = {"status": "active", "used_traffic": 0, "online_at": None}


class FakePanel:
    def __init__(self):
        self.infos = {}
        self.calls = []

    async def list_users_by_ids(self, ids):
        # A panel that finds none of them: every service is read by its subscription, as before.
        return {"users": []}

    async def subscription_info(self, token):
        self.calls.append(token)
        info = self.infos.get(token, UNUSED)
        if isinstance(info, Exception):
            raise info
        return info


class NoticeCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        clear_settings_cache()
        self.now = datetime.now(timezone.utc)
        self.session.add(BotUser(id=2, telegram_id=1002, referral_code="shop2", role="reseller"))
        await self.session.flush()
        self.session.add_all([
            BotUser(id=1, telegram_id=1001, referral_code="c1"),
            BotUser(id=4, telegram_id=1004, referral_code="c4", reseller_id=2),
            BotUser(id=5, telegram_id=1005, referral_code="c5", is_blocked=True),
        ])
        await self.session.flush()
        self.session.add_all([
            self.service(10, 1, "plat-service", display_name="کانفیگ خانه"),
            self.service(11, 4, "shop-service", shop_id=2),
            self.service(14, 1, "imported", remark="imported"),
            self.service(15, 5, "blocked-owner"),
            self.service(16, 1, "cancelled", is_cancelled=True),
            self.service(17, 1, "no-token", token=None),
            self.service(18, 1, "no-panel-user", pg_user_id=None),
            self.service(19, 1, "panel-missing", panel_missing_at=self.now),
            self.service(20, 1, "needs-review", shop_needs_review=True),
        ])
        await self.session.commit()
        async with self.Session() as session:
            await set_setting(session, notice.SETTING_KEY, "1")
            await set_setting(session, notice.SETTING_KEY, "1", reseller_id=2)
        clear_settings_cache()
        self.panel = FakePanel()
        self.platform_bot, self.shop_bot = AsyncMock(), AsyncMock()

    async def asyncTearDown(self):
        await self.session.close()
        await self.engine.dispose()
        clear_settings_cache()

    def service(self, service_id, user_id, name, *, shop_id=None, remark="order:1", token="auto",
                pg_user_id="auto", is_cancelled=False, display_name=None, panel_missing_at=None,
                shop_needs_review=False):
        return UserService(
            id=service_id, bot_user_id=user_id, pg_username=name, shop_id=shop_id, remark=remark,
            display_name=display_name, is_cancelled=is_cancelled, panel_missing_at=panel_missing_at,
            shop_needs_review=shop_needs_review,
            pg_user_id=service_id if pg_user_id == "auto" else pg_user_id,
            subscription_token=f"tok{service_id}" if token == "auto" else token,
        )

    def bot_for(self, shop_id):
        return {None: self.platform_bot, 2: self.shop_bot}.get(shop_id)

    async def run_check(self, bot_for=None):
        async with self.Session() as session:
            return await notice.run_first_connect_check(session, self.panel, bot_for or self.bot_for, now=self.now)

    async def stamped(self, service_id):
        row = await self.session.get(UserService, service_id)
        await self.session.refresh(row)
        return row.first_connect_notified_at is not None


class FirstConnectNoticeTests(NoticeCase):
    async def test_no_database_connection_is_held_while_the_panel_is_called(self):
        held = {"connections": 0}
        pool = self.engine.sync_engine.pool

        def checked_out(*_args) -> None:
            held["connections"] += 1

        def checked_in(*_args) -> None:
            held["connections"] -= 1

        event.listen(pool, "checkout", checked_out)
        event.listen(pool, "checkin", checked_in)
        self.addCleanup(event.remove, pool, "checkout", checked_out)
        self.addCleanup(event.remove, pool, "checkin", checked_in)
        during_panel: list[int] = []
        lookup = self.panel.subscription_info

        async def counting_lookup(token):
            during_panel.append(held["connections"])
            return await lookup(token)

        self.panel.subscription_info = counting_lookup
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await self.session.close()  # the fixture's session is not the job's
        self.assertEqual(await self.run_check(), 2)
        self.assertTrue(during_panel)
        self.assertEqual(set(during_panel), {0})

    async def test_only_connected_services_are_messaged_from_their_own_bot(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        self.assertEqual(await self.run_check(), 2)
        self.assertEqual([c.args[0] for c in self.platform_bot.send_message.await_args_list], [1001])
        self.assertEqual([c.args[0] for c in self.shop_bot.send_message.await_args_list], [1004])
        message = self.platform_bot.send_message.await_args
        self.assertIn("کانفیگ خانه", message.args[1])
        self.assertIn("اولین بار", message.args[1])
        self.assertEqual(
            [b.callback_data for row in message.kwargs["reply_markup"].inline_keyboard for b in row],
            ["svc:view:10"],
        )
        for service_id in (14, 15, 16, 17, 18, 19, 20):
            self.assertFalse(await self.stamped(service_id), service_id)

    async def test_a_service_is_notified_once_and_an_unread_one_is_never_asked_again(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await self.run_check()
        await self.run_check()
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual(self.shop_bot.send_message.await_count, 1)
        # Stamped services leave the candidates, so the second run reads nothing.
        self.assertEqual(len(self.panel.calls), 2)

    async def test_a_service_that_never_connected_is_not_stamped(self):
        await self.run_check()
        self.platform_bot.send_message.assert_not_awaited()
        self.shop_bot.send_message.assert_not_awaited()
        for service_id in (10, 11):
            self.assertFalse(await self.stamped(service_id), service_id)

    async def test_traffic_without_online_at_and_online_at_without_traffic_both_count(self):
        self.panel.infos["tok10"] = {"status": "active", "used_traffic": 5000, "online_at": None}
        self.panel.infos["tok11"] = {"status": "on_hold", "used_traffic": 0, "online_at": "2026-12-12T10:00:00"}
        await self.run_check()
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual(self.shop_bot.send_message.await_count, 1)

    async def test_an_unreachable_or_broken_panel_answer_leaves_the_service_for_the_next_run(self):
        self.panel.infos["tok10"] = TimeoutError("panel down")
        self.panel.infos["tok11"] = {"error": "panel error", "online_at": "2026-12-12T10:00:00"}
        await self.run_check()
        self.assertFalse(await self.stamped(10))
        self.assertFalse(await self.stamped(11))
        self.platform_bot.send_message.assert_not_awaited()
        self.shop_bot.send_message.assert_not_awaited()
        del self.panel.infos["tok10"]
        del self.panel.infos["tok11"]
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await self.run_check()
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual(self.shop_bot.send_message.await_count, 1)

    async def test_the_switch_is_per_shop_and_an_off_shop_costs_no_panel_call(self):
        async with self.Session() as session:
            await set_setting(session, notice.SETTING_KEY, "0", reseller_id=2)
        clear_settings_cache()
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await self.run_check()
        self.shop_bot.send_message.assert_not_awaited()
        self.assertNotIn("tok11", self.panel.calls)
        self.assertFalse(await self.stamped(11))
        self.assertEqual(self.platform_bot.send_message.await_count, 1)

    async def test_a_shop_without_a_running_bot_is_skipped_and_never_messaged_from_the_platform_bot(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await self.run_check(bot_for=lambda shop_id: self.platform_bot if shop_id is None else None)
        self.assertEqual([c.args[0] for c in self.platform_bot.send_message.await_args_list], [1001])
        self.assertFalse(await self.stamped(11))

    async def test_a_failed_or_unconfirmed_send_is_never_repeated(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        self.platform_bot.send_message.side_effect = TelegramForbiddenError(method=MagicMock(), message="blocked")
        self.shop_bot.send_message.side_effect = TimeoutError("lost response")
        self.assertEqual(await self.run_check(), 0)
        await self.run_check()
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual(self.shop_bot.send_message.await_count, 1)
        self.assertTrue(await self.stamped(10))
        self.assertTrue(await self.stamped(11))

    async def test_two_runs_at_once_message_a_customer_once(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        await asyncio.gather(self.run_check(), self.run_check())
        self.assertEqual(self.platform_bot.send_message.await_count, 1)
        self.assertEqual(self.shop_bot.send_message.await_count, 1)

    async def test_one_run_is_bounded(self):
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok11"] = CONNECTED
        with patch.object(notice, "BATCH_SIZE", 2), patch.object(notice, "MAX_BATCHES", 1):
            await self.run_check()
        # One batch of the two newest (the blocked-owner one and 11): 10 waits for the next run.
        self.assertEqual(self.platform_bot.send_message.await_count + self.shop_bot.send_message.await_count, 1)
        self.assertNotIn("tok10", self.panel.calls)
        self.assertFalse(await self.stamped(10))

    async def test_the_newest_candidates_are_checked_first(self):
        self.session.add(self.service(31, 1, "newest"))
        await self.session.commit()
        self.panel.infos["tok10"] = CONNECTED
        self.panel.infos["tok31"] = CONNECTED
        with patch.object(notice, "BATCH_SIZE", 2), patch.object(notice, "MAX_BATCHES", 1):
            await self.run_check()
        # One batch of the two newest (31, then 10): 31 is greeted, 10 waits for the next run.
        self.assertEqual([c.args[0] for c in self.platform_bot.send_message.await_args_list], [1001])
        self.assertIn("tok31", self.panel.calls)
        self.assertNotIn("tok10", self.panel.calls)
        self.assertTrue(await self.stamped(31))
        self.assertFalse(await self.stamped(10))

class NoticePureLogicTests(unittest.TestCase):
    def test_is_connected_reads_the_panel_traffic_and_online_time(self):
        for info, expected in (
            ({"status": "active", "used_traffic": 0, "online_at": None}, False),
            ({"status": "on_hold", "used_traffic": 1}, True),
            ({"status": "active", "online_at": "2026-12-12T10:00:00"}, True),
            ({"status": "expired", "used_traffic": "x", "online_at": None}, False),
            ({}, False),
        ):
            self.assertEqual(notice.is_connected(info), expected, info)

    def test_names_are_escaped_and_the_settings_are_registered(self):
        service = UserService(id=1, pg_username="panel-name", display_name="<i>bad</i>")
        html = notice.notice_text_html({}, service)
        self.assertNotIn("<i>", html)
        self.assertIn("&lt;i&gt;bad&lt;/i&gt;", html)
        self.assertNotIn("panel-name", html)  # the customer's own label wins over the panel username
        markup = notice.notice_markup({}, 7)
        self.assertEqual(
            [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row],
            [("مشاهده سرویس", "svc:view:7")],
        )
        self.assertEqual(DEFAULT_SETTINGS[notice.SETTING_KEY], "1")
        fields = [item for group in SETTING_GROUPS.values() for item in group if item[0] == notice.SETTING_KEY]
        self.assertEqual([item[2] for item in fields], ["toggle"])


class FirstConnectMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_services(self):
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(
            "first_connect_migration", ROOT / "alembic/versions/0165_first_connect_notice.py"
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, 'old-service')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertIsNone(conn.execute(text("SELECT first_connect_notified_at FROM user_services")).scalar())
                self.assertIn(migration.INDEX, {i["name"] for i in sa.inspect(conn).get_indexes("user_services")})
                migration.downgrade()
                self.assertEqual(conn.execute(text("SELECT pg_username FROM user_services")).scalar(), "old-service")
                self.assertNotIn(migration.INDEX, {i["name"] for i in sa.inspect(conn).get_indexes("user_services")})
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
