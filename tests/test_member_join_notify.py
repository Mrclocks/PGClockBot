"""«عضو جدید»: staff hear about a new person once, off by default, and only the right staff."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pathlib import Path

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text

from app.bot import entry_gate
from app.db.models import BotUser, EntryApproval, Setting
from app.services import entry_approval
from app.services import member_join_notify as join
from app.services import reminder_messages
from app.services.entry_approval_notify import REQUEST_TITLE
from app.services.notice_links import NOTICE_CLOSE_CALLBACK
from app.services.users import clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
PLATFORM_ADMINS = [7001]
SHOP_STAFF = [9001]
SHOP_ID = 5
JOINED = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)


class JoinCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP_ID)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=111, referral_code="r1", full_name="Ali <b>", username="ali_x",
                        created_at=JOINED),
                BotUser(id=2, telegram_id=222, referral_code="r2", full_name="Sara", reseller_id=SHOP_ID,
                        created_at=JOINED),
                BotUser(id=3, telegram_id=333, referral_code="r3", full_name="Old", created_at=JOINED,
                        join_notified_at=JOINED),
            ])
            await session.commit()
        self.send = AsyncMock(return_value=1)
        shop_bot = (MagicMock(session=MagicMock(close=AsyncMock())), True)
        patches = (
            patch("app.services.notifications._send_to_chats", self.send),
            patch("app.services.notifications.get_settings", return_value=SimpleNamespace(admin_ids=PLATFORM_ADMINS)),
            patch("app.services.notifications._shop_recipient_chat_ids", AsyncMock(return_value=SHOP_STAFF)),
            patch("app.services.resellers.get_reseller_profile", AsyncMock(return_value=MagicMock(bot_token="shop:t"))),
            patch("app.services.reseller_bots.open_notify_bot_for_reseller", AsyncMock(return_value=shop_bot)),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        clear_settings_cache()

    async def turn_on(self, *, shop: bool = False) -> None:
        async with self.Session() as session:
            await set_settings_bulk(session, {join.NOTIFY_KEY: "1"}, reseller_id=SHOP_ID if shop else 0)
        clear_settings_cache()

    async def announce(self, user_id: int) -> int:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            return await join.announce_new_member(MagicMock(token="main:t", id=getattr(self, "bot_id", 1)), session, user)

    async def notified_at(self, user_id: int) -> datetime | None:
        async with self.Session() as session:
            return await session.scalar(select(BotUser.join_notified_at).where(BotUser.id == user_id))


class JoinNoticeTests(JoinCase):
    async def test_the_notice_can_be_deleted_by_hand_and_by_the_next_sweep(self) -> None:
        await self.turn_on()
        reminder_messages._reminders.clear()
        self.bot_id = 4242

        async def deliver(bot, chat_ids, text, **kwargs):
            kwargs["sent_messages"].append(Message.model_validate(
                {"message_id": 77, "date": 0, "chat": {"id": chat_ids[0], "type": "private"}}
            ))
            return 1

        self.send.side_effect = deliver
        self.assertEqual(await self.announce(1), 1)
        last_row = self.send.await_args.kwargs["markup"].inline_keyboard[-1]
        self.assertEqual(last_row[0].callback_data, NOTICE_CLOSE_CALLBACK)
        self.assertEqual(last_row[0].style, "danger")
        self.assertEqual(reminder_messages.take_reminders((self.bot_id, PLATFORM_ADMINS[0])), [77])

    async def test_the_notice_is_off_by_default(self) -> None:
        self.assertEqual(await self.announce(1), 0)
        self.send.assert_not_awaited()

    async def test_a_new_platform_member_reaches_the_platform_admins_with_their_details(self) -> None:
        await self.turn_on()
        self.assertEqual(await self.announce(1), 1)
        chats, text = self.send.await_args.args[1], self.send.await_args.args[2]
        self.assertEqual(chats, PLATFORM_ADMINS)
        for expected in ("عضو جدید", "@ali_x", "111", join.NO_PHONE, "۱۴۰۵/۰۹/۱۰ ۱۳:۰۰"):
            self.assertIn(expected, text)

    async def test_a_person_is_announced_once_even_when_two_updates_race(self) -> None:
        await self.turn_on()
        results = await asyncio.gather(self.announce(1), self.announce(1))
        self.assertEqual(sorted(results), [0, 1])
        self.assertEqual(self.send.await_count, 1)
        self.assertIsNotNone(await self.notified_at(1))

    async def test_people_who_existed_before_are_never_announced(self) -> None:
        await self.turn_on()
        self.assertEqual(await self.announce(3), 0)
        self.send.assert_not_awaited()

    async def test_a_shop_member_reaches_that_shop_only_and_needs_the_shops_switch(self) -> None:
        await self.turn_on()
        self.assertEqual(await self.announce(2), 0)
        self.send.assert_not_awaited()
        async with self.Session() as session:
            await session.execute(BotUser.__table__.update().where(BotUser.id == 2).values(join_notified_at=None))
            await session.commit()
        await self.turn_on(shop=True)
        await self.announce(2)
        self.assertEqual(self.send.await_args.args[1], SHOP_STAFF)

    async def test_hostile_names_are_escaped(self) -> None:
        await self.turn_on()
        await self.announce(1)
        text = self.send.await_args.args[2]
        self.assertIn("Ali &lt;b&gt;", text)
        self.assertNotIn("Ali <b>", text)

    async def test_a_telegram_failure_never_breaks_the_start(self) -> None:
        await self.turn_on()
        with patch.object(join, "_dispatch_dual_notify", AsyncMock(side_effect=TelegramAPIError(MagicMock(), "down"))):
            self.assertEqual(await self.announce(1), 0)
        # Claimed before sending: a failure is not retried on every later message.
        self.assertIsNotNone(await self.notified_at(1))

    async def test_staff_accounts_are_not_announced(self) -> None:
        await self.turn_on()
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            user.role = "admin"
            await session.commit()
        self.assertEqual(await self.announce(1), 0)
        self.send.assert_not_awaited()


class EntryApprovalJoinTests(JoinCase):
    """With admin approval on, the entry request card is the only message about a new person."""

    async def gate_on(self, *, shop: bool = False, **extra: str) -> None:
        await self.turn_on(shop=shop)
        async with self.Session() as session:
            await set_settings_bulk(
                session,
                {"entry_approval_enabled": "1", **extra},
                reseller_id=SHOP_ID if shop else 0,
            )
            # Everyone in this case joined after the switch.
            since = datetime(2026, 11, 1, tzinfo=timezone.utc).isoformat()
            await session.execute(
                Setting.__table__.update().where(Setting.key.like("%entry_approval_since")).values(value=since)
            )
            await session.commit()
        clear_settings_cache()

    async def request(self, user_id: int) -> MagicMock:
        bot = MagicMock(token="main:t", id=1, delete_message=AsyncMock())
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            config = await entry_approval.gate_config(session, 0)
            state = await entry_approval.resolve_gate(session, user, shop_key=0, config=config)
            await entry_gate.notify_if_due(bot, session, user, state, shop_key=0)
        return bot

    def titles(self) -> list[str]:
        return [
            title for call in self.send.await_args_list for title in (join.TITLE, REQUEST_TITLE)
            if title in call.args[2]
        ]

    async def test_only_the_request_is_sent_before_and_after_the_approval(self) -> None:
        await self.gate_on()
        self.assertEqual(await self.announce(1), 0)
        await self.request(1)
        self.assertEqual(await self.announce(1), 0)
        async with self.Session() as session:
            row = await session.scalar(select(EntryApproval).where(EntryApproval.bot_user_id == 1))
            await entry_approval.decide(
                session, row.id, shop_key=0, action=entry_approval.Action.APPROVE, decided_by="t"
            )
        self.assertEqual(await self.announce(1), 0)
        self.assertEqual(self.titles(), [REQUEST_TITLE])

    async def test_a_decision_made_while_the_request_is_going_out_removes_the_late_cards(self) -> None:
        await self.gate_on()

        async def deliver(bot, chat_ids, text, **kwargs):
            kwargs["sent_messages"].append(Message.model_validate(
                {"message_id": 77, "date": 0, "chat": {"id": chat_ids[0], "type": "private"}}
            ))
            async with self.Session() as session:
                row = await session.scalar(select(EntryApproval).where(EntryApproval.bot_user_id == 1))
                await entry_approval.decide(
                    session, row.id, shop_key=0, action=entry_approval.Action.REJECT, decided_by="t"
                )
            return 1

        self.send.side_effect = deliver
        bot = await self.request(1)
        bot.delete_message.assert_awaited_once_with(chat_id=PLATFORM_ADMINS[0], message_id=77)

    async def test_an_invited_person_who_needs_no_approval_is_still_announced(self) -> None:
        await self.gate_on(entry_approval_skip_referred="1")
        async with self.Session() as session:
            await session.execute(BotUser.__table__.update().where(BotUser.id == 1).values(referred_by_id=3))
            await session.commit()
        self.assertEqual(await self.announce(1), 1)
        self.assertEqual(self.titles(), [join.TITLE])

    async def test_the_join_notice_stays_when_the_request_notice_is_off(self) -> None:
        await self.gate_on(notify_entry_approval="0")
        self.assertEqual(await self.announce(1), 1)
        self.assertEqual(self.titles(), [join.TITLE])

    async def test_the_platforms_gate_does_not_silence_a_shops_join_notice(self) -> None:
        await self.gate_on()
        await self.turn_on(shop=True)
        await self.announce(2)
        self.assertEqual(self.send.await_args.args[1], SHOP_STAFF)
        self.assertEqual(self.titles(), [join.TITLE])


class JoinCardTests(JoinCase):
    async def test_a_shared_phone_is_shown_as_code(self) -> None:
        user = BotUser(id=9, telegram_id=999, full_name="N", referral_code="x")
        card = join.new_member_card(user, joined_at=JOINED, phone="+989121234567")
        self.assertIn("<code>+989121234567</code>", card.text())


class JoinMigrationTests(unittest.TestCase):
    def test_existing_users_are_marked_and_upgrade_twice_then_downgrade_keeps_them(self) -> None:
        spec = importlib.util.spec_from_file_location("join_migration", ROOT / "alembic/versions/0165_member_join_notice.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY, created_at TIMESTAMPTZ)"))
            conn.execute(text("INSERT INTO bot_users VALUES (1, '2026-01-02T03:04:05+00'), (2, NULL)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                marked = dict(conn.execute(text("SELECT id, join_notified_at IS NOT NULL FROM bot_users")).all())
                self.assertEqual(marked, {1: True, 2: True})
                conn.execute(text("INSERT INTO bot_users VALUES (3, now())"))
                migration.upgrade()
                # The rerun leaves a person who joined after the column existed unannounced.
                self.assertIsNone(conn.execute(text("SELECT join_notified_at FROM bot_users WHERE id = 3")).scalar())
                migration.downgrade()
                self.assertEqual(conn.execute(text("SELECT count(*) FROM bot_users")).scalar(), 3)
                migration.downgrade()
        engine.dispose()
