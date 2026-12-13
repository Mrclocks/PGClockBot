"""Staff notices carry a red delete button, and informational ones are deleted by the next interaction."""

from __future__ import annotations

import unittest
import unittest.mock
from unittest.mock import AsyncMock, MagicMock

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.services import reminder_messages
from app.services.notice_cleanup import DELETE_NOTICE_LABEL, remember_for_cleanup, with_delete_button
from app.services.notice_links import NOTICE_CLOSE_CALLBACK
from app.services.replaceable_notices import DAILY_REPORT_KEY, send_replacing_report


def _message(chat_id: int, message_id: int) -> Message:
    return Message.model_validate(
        {"message_id": message_id, "date": 0, "chat": {"id": chat_id, "type": "private"}}
    )


class DeleteButtonTests(unittest.TestCase):
    def test_button_is_red_and_last(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="a")]])
        rows = with_delete_button(markup).inline_keyboard
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1][0].text, DELETE_NOTICE_LABEL)
        self.assertEqual(rows[-1][0].callback_data, NOTICE_CLOSE_CALLBACK)
        self.assertEqual(rows[-1][0].style, "danger")

    def test_button_is_added_once_and_to_no_keyboard(self) -> None:
        once = with_delete_button(None)
        self.assertEqual(len(once.inline_keyboard), 1)
        self.assertEqual(len(with_delete_button(once).inline_keyboard), 1)


class ReportCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_gets_delete_button_and_is_left_for_the_next_sweep(self) -> None:
        bot = MagicMock(id=7)
        bot.send_message = AsyncMock(return_value=_message(55, 900))
        reminder_messages._reminders.clear()
        with unittest.mock.patch("app.services.replaceable_notices.replace_notices", AsyncMock()):
            count = await send_replacing_report(MagicMock(), bot, [55], "report", replace_key=DAILY_REPORT_KEY)
        self.assertEqual(count, 1)
        markup = bot.send_message.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[-1][0].callback_data, NOTICE_CLOSE_CALLBACK)
        self.assertEqual(reminder_messages.take_reminders((7, 55)), [900])

    def test_remember_for_cleanup_ignores_other_chats(self) -> None:
        reminder_messages._reminders.clear()
        remember_for_cleanup(MagicMock(id=7), [_message(55, 1)])
        self.assertEqual(reminder_messages.take_reminders((7, 56)), [])
        self.assertEqual(reminder_messages.take_reminders((7, 55)), [1])


if __name__ == "__main__":
    unittest.main()
