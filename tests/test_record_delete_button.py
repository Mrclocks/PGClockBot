"""Messages the chat keeps (deliveries, payment results) carry their own «🗑 حذف پیام».

/start and «🏠 منوی اصلی» leave a record in place, so the record gets a red delete button,
unless the sending bot switched that off or cannot answer the tap.
"""

from __future__ import annotations

import unittest
from collections import OrderedDict
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import chat_cleanup, chat_screen
from app.bot.chat_cleanup import ThrowawayLog
from app.services.chat_cleanup_config import (
    KEY_RECORD_DELETE_BUTTON,
    KEY_REVIEWED_RECEIPT_CLEANUP,
    chat_cleanup_payload,
    is_record_delete_button_on,
    is_reviewed_receipt_cleanup_on,
)
from app.services.chat_records import keep_sent
from app.services.main_menu_button import MAIN_MENU_KEEP_CALLBACK
from app.services.notice_cleanup import DELETE_NOTICE_LABEL, withholding_delete_button
from app.services.notice_links import NOTICE_CLOSE_CALLBACK
from tests.test_chat_cleanup import _Chat

LINK_ROW = [InlineKeyboardButton(text="🔗 لینک", url="https://example.com/sub")]


def _datas(markup: InlineKeyboardMarkup | None) -> list[str | None]:
    if markup is None:
        return []
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class RecordDeleteButtonTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        for name in ("_log", "_homes"):
            patcher = patch.object(chat_cleanup, name, ThrowawayLog())
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(chat_screen, "_shown_keyboard", OrderedDict())
        patcher.start()
        self.addCleanup(patcher.stop)
        token = chat_cleanup._cleanup_on.set(True)
        self.addCleanup(chat_cleanup._cleanup_on.reset, token)
        self.chat = _Chat(chat_id=100)
        self.bot_settings = AsyncMock(return_value={})

    async def send(self, markup: InlineKeyboardMarkup | None, *, keep: bool) -> SendMessage:
        sent = self.chat.message()
        make_request = AsyncMock(return_value=sent)
        method = SendMessage(chat_id=100, text="✅ سرویس شما آماده است", reply_markup=markup)
        with patch.object(chat_screen, "Message", MagicMock), patch.object(
            chat_screen, "sending_bot_settings", self.bot_settings
        ):
            if keep:
                with keep_sent():
                    await chat_screen.screen_requests(make_request, self.chat.bot, method)
            else:
                await chat_screen.screen_requests(make_request, self.chat.bot, method)
        return make_request.await_args.args[1]

    async def test_a_record_gets_the_delete_button_under_its_main_menu_row(self) -> None:
        sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=True)

        rows = sent.reply_markup.inline_keyboard
        self.assertEqual(rows[-1][0].callback_data, NOTICE_CLOSE_CALLBACK)
        self.assertEqual(rows[-1][0].text, DELETE_NOTICE_LABEL)
        self.assertEqual(rows[-2][0].callback_data, MAIN_MENU_KEEP_CALLBACK)

    async def test_a_record_without_buttons_gets_the_menu_and_the_delete_button(self) -> None:
        sent = await self.send(None, keep=True)

        self.assertEqual(_datas(sent.reply_markup), [MAIN_MENU_KEEP_CALLBACK, NOTICE_CLOSE_CALLBACK])

    async def test_a_temporary_message_gets_no_delete_button(self) -> None:
        sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=False)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))

    async def test_a_bot_that_switched_it_off_sends_records_without_it(self) -> None:
        self.bot_settings.return_value = {KEY_RECORD_DELETE_BUTTON: "0"}

        sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=True)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))

    async def test_a_bot_that_answers_no_taps_gets_no_delete_button(self) -> None:
        self.bot_settings.return_value = None  # the notification bot

        sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=True)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))

    async def test_a_review_card_waiting_for_a_decision_gets_no_delete_button(self) -> None:
        review = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ تأیید", callback_data="payrev:ok:7"),
                    InlineKeyboardButton(text="❌ رد", callback_data="payrev:no:7"),
                ]
            ]
        )

        sent = await self.send(review, keep=True)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))

    async def test_a_withheld_notice_gets_no_delete_button(self) -> None:
        with withholding_delete_button():
            sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=True)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))

    async def test_the_button_is_added_once_to_a_notice_that_already_has_it(self) -> None:
        own = InlineKeyboardMarkup(
            inline_keyboard=[LINK_ROW, [InlineKeyboardButton(text=DELETE_NOTICE_LABEL, callback_data=NOTICE_CLOSE_CALLBACK)]]
        )

        sent = await self.send(own, keep=True)

        self.assertEqual(_datas(sent.reply_markup).count(NOTICE_CLOSE_CALLBACK), 1)

    async def test_the_update_bot_uses_its_loaded_settings_without_a_lookup(self) -> None:
        turn_key = (int(self.chat.bot.id), 100)
        with chat_screen.turn(turn_key), patch.object(
            chat_screen, "screen_settings", return_value={KEY_RECORD_DELETE_BUTTON: "0"}
        ):
            sent = await self.send(InlineKeyboardMarkup(inline_keyboard=[LINK_ROW]), keep=True)

        self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(sent.reply_markup))
        self.bot_settings.assert_not_awaited()


class ChatSwitchTests(unittest.TestCase):
    def test_the_record_button_is_on_by_default_and_off_without_settings(self) -> None:
        self.assertTrue(is_record_delete_button_on({}))
        self.assertFalse(is_record_delete_button_on({KEY_RECORD_DELETE_BUTTON: "0"}))
        self.assertFalse(is_record_delete_button_on(None))

    def test_reviewed_receipt_cleanup_is_off_by_default(self) -> None:
        self.assertFalse(is_reviewed_receipt_cleanup_on({}))
        self.assertFalse(is_reviewed_receipt_cleanup_on(None))
        self.assertTrue(is_reviewed_receipt_cleanup_on({KEY_REVIEWED_RECEIPT_CLEANUP: "1"}))

    def test_the_settings_form_saves_both_new_switches(self) -> None:
        saved = chat_cleanup_payload({KEY_REVIEWED_RECEIPT_CLEANUP: "1"})

        self.assertEqual(saved[KEY_REVIEWED_RECEIPT_CLEANUP], "1")
        self.assertEqual(saved[KEY_RECORD_DELETE_BUTTON], "0", "an unticked box posts nothing and means off")


if __name__ == "__main__":
    unittest.main()
