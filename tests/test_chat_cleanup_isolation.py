"""Regression tests for single-message deletion, notice preservation, and chat cleanup isolation."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, Message

from app.bot import chat_cleanup, chat_screen, nav_input
from app.bot.chat_cleanup import ThrowawayLog
from app.bot.handlers import notice_panels, service_import, services
from app.services import reminder_messages
from app.services.notice_cleanup import remember_for_cleanup
from app.services.chat_message_ledger import KIND_THROWAWAY, StoredMessage
from app.services.notice_links import NOTICE_CLOSE_CALLBACK

BOT_ID = 7
CHAT_ID = 555
KEY = (BOT_ID, CHAT_ID)


def _msg(message_id: int, *, text: str | None = "اعلان", from_bot: bool = True) -> Message:
    payload: dict = {
        "message_id": message_id,
        "date": 1700000000,
        "chat": {"id": CHAT_ID, "type": "private"},
        "from": {"id": BOT_ID if from_bot else CHAT_ID, "is_bot": from_bot, "first_name": "Bot" if from_bot else "User"},
    }
    if text is not None:
        payload["text"] = text
    return Message.model_validate(payload)


def _mock_bot() -> MagicMock:
    bot = MagicMock(id=BOT_ID)
    bot.delete_message = AsyncMock()
    bot.delete_messages = AsyncMock()
    bot.edit_message_text = AsyncMock()
    bot.edit_message_caption = AsyncMock()
    bot.edit_message_reply_markup = AsyncMock()
    bot.send_message = AsyncMock()
    return bot


class _CleanupIsolationBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        reminder_messages._reminders.clear()
        self.addCleanup(reminder_messages._reminders.clear)
        for name, value in (
            ("_log", ThrowawayLog()),
            ("_homes", ThrowawayLog()),
            ("_kept", ThrowawayLog()),
        ):
            patcher = patch.object(chat_cleanup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(chat_cleanup, "_ensure_loaded", AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        token = chat_cleanup._cleanup_on.set(True)
        self.addCleanup(chat_cleanup._cleanup_on.reset, token)


class NoticeDeleteButtonIsolationTests(_CleanupIsolationBase):
    async def test_deleting_one_notice_only_deletes_that_message_and_keeps_others(self) -> None:
        bot = _mock_bot()
        n1, n2, n3 = _msg(101), _msg(102), _msg(103)
        remember_for_cleanup(bot, [n1, n2, n3])
        callback = SimpleNamespace(data=NOTICE_CLOSE_CALLBACK, message=n2, answer=AsyncMock())

        with chat_screen.turn(KEY) as active:
            await notice_panels.close_notice_panel(callback, bot)
            await chat_screen.end_turn(bot, active)

        bot.delete_message.assert_awaited_once_with(chat_id=CHAT_ID, message_id=102)
        bot.delete_messages.assert_not_awaited()
        self.assertEqual(reminder_messages.take_reminders(KEY), [101, 103])

    async def test_undeletable_text_notice_edits_in_place_without_sweeping_other_notices(self) -> None:
        bot = _mock_bot()
        bot.delete_message.side_effect = TelegramBadRequest(method=MagicMock(), message="message can't be deleted")
        chat_cleanup.note_id(KEY, 90)
        n1, n2, n3 = _msg(101), _msg(102), _msg(103)
        remember_for_cleanup(bot, [n1, n2, n3])
        callback = SimpleNamespace(data=NOTICE_CLOSE_CALLBACK, message=n2, answer=AsyncMock())

        with chat_screen.turn(KEY) as active:
            # Simulate screen_requests recording the edit in active.shown.
            async def _record_edit(**kwargs):
                active.shown.add(int(kwargs["message_id"]))

            bot.edit_message_text.side_effect = _record_edit
            await notice_panels.close_notice_panel(callback, bot)
            await chat_screen.end_turn(bot, active)

        bot.edit_message_text.assert_awaited_once_with(
            chat_id=CHAT_ID, message_id=102, text=notice_panels.CLOSED_TEXT, reply_markup=None
        )
        bot.send_message.assert_not_awaited()
        bot.delete_messages.assert_not_awaited()
        self.assertEqual(reminder_messages.take_reminders(KEY), [101, 103])
        self.assertTrue(chat_cleanup._log.has(KEY, 90))

    async def test_undeletable_photo_notice_edits_caption_or_markup_never_sends_new_message(self) -> None:
        bot = _mock_bot()
        bot.delete_message.side_effect = TelegramBadRequest(method=MagicMock(), message="message can't be deleted")
        photo_notice = _msg(201, text=None)
        other_notice = _msg(202)
        remember_for_cleanup(bot, [photo_notice, other_notice])
        callback = SimpleNamespace(data=NOTICE_CLOSE_CALLBACK, message=photo_notice, answer=AsyncMock())

        with chat_screen.turn(KEY) as active:
            await notice_panels.close_notice_panel(callback, bot)
            await chat_screen.end_turn(bot, active)

        bot.edit_message_caption.assert_awaited_once_with(
            chat_id=CHAT_ID, message_id=201, caption=notice_panels.CLOSED_TEXT, reply_markup=None
        )
        bot.edit_message_text.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        bot.delete_messages.assert_not_awaited()
        self.assertEqual(reminder_messages.take_reminders(KEY), [202])

    async def test_undeletable_media_without_caption_clears_reply_markup(self) -> None:
        bot = _mock_bot()
        bot.delete_message.side_effect = TelegramBadRequest(method=MagicMock(), message="message can't be deleted")
        bot.edit_message_caption.side_effect = TelegramBadRequest(method=MagicMock(), message="no caption")
        media_notice = _msg(205, text=None)
        callback = SimpleNamespace(data=NOTICE_CLOSE_CALLBACK, message=media_notice, answer=AsyncMock())

        with chat_screen.turn(KEY) as active:
            await notice_panels.close_notice_panel(callback, bot)
            await chat_screen.end_turn(bot, active)

        bot.edit_message_reply_markup.assert_awaited_once_with(
            chat_id=CHAT_ID, message_id=205, reply_markup=None
        )
        bot.send_message.assert_not_awaited()
        bot.delete_messages.assert_not_awaited()


class NoticeOpenIsolationTests(_CleanupIsolationBase):
    async def test_opening_a_screen_from_a_notice_keeps_that_notice_and_all_other_notices(self) -> None:
        bot = _mock_bot()
        n1, n2, n3 = _msg(101), _msg(102), _msg(103)
        remember_for_cleanup(bot, [n1, n2, n3])
        panel = _msg(104, text=notice_panels.OPENING_TEXT)
        panel._bot = bot

        async def _fake_replay(_bot, *, user, chat_id, data, message):
            # Simulate a screen handler sweeping above its edited panel.
            chat_cleanup.note_id(KEY, message.message_id)
            await chat_cleanup.sweep_above(message)
            return True

        fake_replay_log = MagicMock()
        fake_replay_log.answers = []
        fake_replay_log.was_edited.return_value = True

        callback = SimpleNamespace(
            data="nto:adm:users:view:60",
            message=n1,
            from_user=SimpleNamespace(id=CHAT_ID),
            answer=AsyncMock(),
        )
        with (
            patch.object(Message, "reply", AsyncMock(return_value=panel)),
            patch.object(notice_panels, "replay_screen", AsyncMock(side_effect=_fake_replay)),
            patch.object(notice_panels, "watching_replay") as watch,
            chat_screen.turn(KEY) as active,
        ):
            watch.return_value.__enter__.return_value = fake_replay_log
            active.shown.add(panel.message_id)
            await notice_panels.open_notice_screen(callback, bot)
            await chat_screen.end_turn(bot, active)

        deleted = [mid for call in bot.delete_messages.await_args_list for mid in call.kwargs["message_ids"]]
        self.assertEqual(deleted, [])
        self.assertEqual(reminder_messages.take_reminders(KEY), [101, 102, 103])

    async def test_failed_notice_screen_open_does_not_sweep_existing_messages(self) -> None:
        bot = _mock_bot()
        chat_cleanup.note_id(KEY, 90)
        n1, n2 = _msg(101), _msg(102)
        remember_for_cleanup(bot, [n1, n2])
        panel = _msg(104, text=notice_panels.OPENING_TEXT)

        fake_replay_log = MagicMock()
        fake_replay_log.answers = []
        fake_replay_log.was_edited.return_value = False

        callback = SimpleNamespace(
            data="nto:adm:users:view:60",
            message=n1,
            from_user=SimpleNamespace(id=CHAT_ID),
            answer=AsyncMock(),
        )
        with (
            patch.object(Message, "reply", AsyncMock(return_value=panel)),
            patch.object(notice_panels, "replay_screen", AsyncMock(return_value=False)),
            patch.object(notice_panels, "watching_replay") as watch,
            chat_screen.turn(KEY) as active,
        ):
            watch.return_value.__enter__.return_value = fake_replay_log
            active.shown.add(panel.message_id)
            await notice_panels.open_notice_screen(callback, bot)
            await chat_screen.end_turn(bot, active)

        bot.delete_message.assert_awaited_once_with(chat_id=CHAT_ID, message_id=104)
        bot.delete_messages.assert_not_awaited()
        self.assertTrue(chat_cleanup._log.has(KEY, 90))
        self.assertEqual(reminder_messages.take_reminders(KEY), [101, 102])


class KeptAndContextCleanupTests(_CleanupIsolationBase):
    async def test_keep_message_forgets_reminders_and_sweep_deduplicates_ids(self) -> None:
        bot = _mock_bot()
        kept_msg = SimpleNamespace(message_id=50, chat=Chat(id=CHAT_ID, type="private"), bot=bot)
        chat_cleanup.note_id(KEY, 50)
        reminder_messages.note_reminder(KEY, 50)
        chat_cleanup.keep_message(kept_msg)
        self.assertFalse(chat_cleanup._log.has(KEY, 50))
        self.assertTrue(chat_cleanup.is_kept(KEY, 50))

        # Duplicate ids across _log and _reminders are deduplicated, and the kept message is not deleted.
        chat_cleanup.note_id(KEY, 51)
        reminder_messages.note_reminder(KEY, 51)
        reminder_messages.note_reminder(KEY, 52)
        await chat_cleanup.sweep_except(bot, KEY, {99})
        bot.delete_messages.assert_awaited_once_with(chat_id=CHAT_ID, message_ids=[51, 52])

    async def test_kept_card_read_back_from_the_ledger_after_a_restart_is_never_deleted(self) -> None:
        # The first update after a restart reads the chat's stored list back. When that update
        # keeps a panel stored before the restart (a checkout card paid from), its stored row is
        # still there until the queued removal is written.
        bot = _mock_bot()
        card = SimpleNamespace(message_id=60, chat=Chat(id=CHAT_ID, type="private"), bot=bot)
        chat_cleanup.keep_message(card)
        sent_at = datetime.now(timezone.utc)
        chat_cleanup._restore(
            KEY,
            [StoredMessage(61, KIND_THROWAWAY, sent_at), StoredMessage(60, KIND_THROWAWAY, sent_at)],
        )

        await chat_cleanup.sweep_except(bot, KEY, {60})
        await chat_cleanup.sweep_except(bot, KEY, {99})

        deleted = [mid for call in bot.delete_messages.await_args_list for mid in call.kwargs["message_ids"]]
        self.assertEqual(deleted, [61])

    async def test_nav_input_context_panel_survives_end_turn(self) -> None:
        bot = _mock_bot()
        chat_cleanup.note_id(KEY, 10)
        panel = SimpleNamespace(
            message_id=10, chat=Chat(id=CHAT_ID, type="private"), bot=bot,
            from_user=SimpleNamespace(is_bot=True),
        )
        prompt = SimpleNamespace(
            message_id=11, chat=Chat(id=CHAT_ID, type="private"), bot=bot,
            from_user=SimpleNamespace(is_bot=True),
        )
        with chat_screen.turn(KEY) as active:
            active.shown.add(11)
            await nav_input._tidy_after_step(panel, prompt)
            await chat_screen.end_turn(bot, active)

        bot.delete_messages.assert_not_awaited()
        self.assertTrue(chat_cleanup._log.has(KEY, 10))
        self.assertTrue(chat_cleanup._log.has(KEY, 11))

    async def test_qr_delete_and_home_offer_hide_skip_sweep_and_forget_message(self) -> None:
        bot = _mock_bot()
        chat_cleanup.note_id(KEY, 80)
        reminder_messages.note_reminder(KEY, 81)
        qr_msg = SimpleNamespace(
            message_id=81, chat=Chat(id=CHAT_ID, type="private"), bot=bot, delete=AsyncMock()
        )
        cb = SimpleNamespace(message=qr_msg, bot=bot, answer=AsyncMock())
        with chat_screen.turn(KEY) as active:
            active.shown.add(999)
            await services.svc_qr_delete(cb)
            await chat_screen.end_turn(bot, active)
        qr_msg.delete.assert_awaited_once()
        bot.delete_messages.assert_not_awaited()
        self.assertEqual(reminder_messages.take_reminders(KEY), [])

        offer_msg = SimpleNamespace(
            message_id=82, chat=Chat(id=CHAT_ID, type="private"), bot=bot, delete=AsyncMock()
        )
        chat_cleanup.note_id(KEY, 82)
        cb_offer = SimpleNamespace(message=offer_msg, bot=bot, answer=AsyncMock())
        with (
            patch.object(service_import, "dismiss_offer", AsyncMock()),
            patch.object(service_import, "current_shop_reseller_id", return_value=None),
            chat_screen.turn(KEY) as active,
        ):
            active.shown.add(999)
            await service_import.svc_hide_home_offer(cb_offer, MagicMock(), SimpleNamespace(id=1))
            await chat_screen.end_turn(bot, active)
        offer_msg.delete.assert_awaited_once()
        bot.delete_messages.assert_not_awaited()
        self.assertFalse(chat_cleanup._log.has(KEY, 82))


if __name__ == "__main__":
    unittest.main()
