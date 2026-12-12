"""Job reminders: a newer one about the same service replaces the older, and the next interaction removes them."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import Chat, Message

from app.bot import chat_cleanup
from app.bot.chat_cleanup import ThrowawayLog
from app.services import reminder_messages as reminders
from app.services.customer_action_notices import deliver_notice
from app.services.customer_notice_queue import OUTCOME_SENT

KEY = (1, 100)


def sent(message_id: int, chat_id: int = 100) -> Message:
    return Message(message_id=message_id, date=datetime(2026, 12, 1, tzinfo=timezone.utc),
                   chat=Chat(id=chat_id, type="private"))


class ReminderListTests(unittest.TestCase):
    def setUp(self) -> None:
        reminders._reminders.clear()
        self.addCleanup(reminders._reminders.clear)

    def test_reminders_are_taken_once_and_kept_messages_stay(self) -> None:
        reminders.note_reminder(KEY, 5)
        reminders.note_reminder(KEY, 6)
        self.assertEqual(reminders.take_reminders(KEY, keep={6}), [5])
        self.assertEqual(reminders.take_reminders(KEY), [])

    def test_a_reminder_past_the_delete_window_is_dropped(self) -> None:
        with patch.object(reminders.time, "monotonic", return_value=0.0):
            reminders.note_reminder(KEY, 5)
        with patch.object(reminders.time, "monotonic", return_value=reminders.DELETE_WINDOW_SECONDS + 1):
            self.assertEqual(reminders.take_reminders(KEY), [])

    def test_the_lists_are_bounded(self) -> None:
        for message_id in range(reminders.REMINDERS_PER_CHAT + 5):
            reminders.note_reminder(KEY, message_id)
        self.assertEqual(len(reminders._reminders[KEY]), reminders.REMINDERS_PER_CHAT)
        self.assertNotIn(0, reminders._reminders[KEY])

    def test_without_a_subject_there_is_no_replace_key(self) -> None:
        self.assertIsNone(reminders.replace_key("cn:x", None))
        self.assertEqual(reminders.replace_key("cn:x", 7), "rem:cn:x:7")


class SweepTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        reminders._reminders.clear()
        self.addCleanup(reminders._reminders.clear)
        patcher = patch.object(chat_cleanup, "_log", ThrowawayLog())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bot = MagicMock(id=1, delete_messages=AsyncMock())

    def deleted(self) -> list[int]:
        return [i for call in self.bot.delete_messages.await_args_list for i in call.kwargs["message_ids"]]

    async def test_the_next_interaction_removes_the_reminders(self) -> None:
        reminders.remember_reminder(self.bot, sent(30))
        token = chat_cleanup._cleanup_on.set(True)
        try:
            await chat_cleanup.sweep_except(self.bot, KEY, {31})
        finally:
            chat_cleanup._cleanup_on.reset(token)
        self.assertEqual(self.deleted(), [30])

    async def test_with_the_chat_cleanup_off_reminders_stay(self) -> None:
        reminders.remember_reminder(self.bot, sent(30))
        await chat_cleanup.sweep_except(self.bot, KEY, {31})
        self.assertEqual(self.deleted(), [])
        self.assertIn(30, reminders._reminders[KEY])


class NoticeTrackingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        reminders._reminders.clear()
        self.addCleanup(reminders._reminders.clear)

    async def deliver(self):
        bot = MagicMock(id=1)
        bot.send_message = AsyncMock(return_value=sent(44, chat_id=107))
        notice = SimpleNamespace(id=1, shop_id=None, bot_user_id=3, telegram_id=107, action="service_delete",
                                 service_name="svc", reason="r", service_id=None)
        user = SimpleNamespace(is_blocked=False)
        session = SimpleNamespace(get=AsyncMock(return_value=user))
        replaced = AsyncMock()
        with (
            patch("app.services.customer_action_notices._notice_settings", AsyncMock(return_value={})),
            patch.object(reminders, "replace_notices", replaced),
        ):
            outcome = await deliver_notice(session, AsyncMock(return_value=bot), notice)
        return outcome, replaced

    async def test_a_notice_without_a_service_is_remembered_but_replaces_nothing(self) -> None:
        outcome, replaced = await self.deliver()
        self.assertEqual(outcome.kind, OUTCOME_SENT)
        replaced.assert_not_awaited()
        self.assertIn(44, reminders._reminders[(1, 107)])

    async def test_a_notice_about_a_service_uses_a_per_service_key(self) -> None:
        bot = MagicMock(id=1)
        bot.send_message = AsyncMock(return_value=sent(45, chat_id=107))
        notice = SimpleNamespace(id=1, shop_id=None, bot_user_id=3, telegram_id=107, action="service_delete",
                                 service_name="svc", reason="r", service_id=12)
        replaced = AsyncMock()
        with (
            patch("app.services.customer_action_notices._notice_settings", AsyncMock(return_value={})),
            patch.object(reminders, "replace_notices", replaced),
        ):
            await deliver_notice(SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(is_blocked=False))),
                                 AsyncMock(return_value=bot), notice)
        self.assertEqual(replaced.await_args.args[2], "rem:cn:service_delete:12")
        self.assertIn(45, reminders._reminders[(1, 107)])


if __name__ == "__main__":
    unittest.main()
