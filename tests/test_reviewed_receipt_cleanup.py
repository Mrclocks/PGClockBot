"""Decided receipt cards leave the staff chats, or stay with the outcome and a delete button."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

from app.bot.handlers import queue_lists
from app.db.models import Payment
from app.services import payment_review_messages
from app.services.chat_cleanup_config import KEY_REVIEWED_RECEIPT_CLEANUP
from app.services.notice_links import NOTICE_CLOSE_CALLBACK
from app.services.orders import approve_payment
from tests.test_delivery_and_review_message_sync import AsyncDatabaseTest

ADMIN_TELEGRAM_ID = 201


def _datas(markup: InlineKeyboardMarkup | None) -> list[str | None]:
    if markup is None:
        return []
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def _refusal(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=MagicMock(), message=text)


class ReviewedReceiptCleanupTests(AsyncDatabaseTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.bot.delete_message = AsyncMock()
        self.bot_settings = AsyncMock(return_value={})
        patcher = patch.object(payment_review_messages, "sending_bot_settings", self.bot_settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _approve(self) -> None:
        async with self.Session() as session:
            payment = await session.get(Payment, self.payment_id)
            await approve_payment(session, payment, ADMIN_TELEGRAM_ID, bot=self.bot)

    async def test_a_decided_card_keeps_the_outcome_with_a_delete_button(self) -> None:
        await self._notify()

        await self._approve()

        self.assertEqual(self.bot.edit_message_text.await_count, 2)
        for call in self.bot.edit_message_text.await_args_list:
            datas = _datas(call.kwargs["reply_markup"])
            self.assertEqual(datas[-1], NOTICE_CLOSE_CALLBACK)
            self.assertIn("تأیید شد", call.kwargs["text"])
        self.bot.delete_message.assert_not_awaited()

    async def test_a_bot_that_answers_no_taps_gets_no_delete_button(self) -> None:
        self.bot_settings.return_value = None
        await self._notify()

        await self._approve()

        for call in self.bot.edit_message_text.await_args_list:
            self.assertNotIn(NOTICE_CLOSE_CALLBACK, _datas(call.kwargs["reply_markup"]))

    async def test_with_cleanup_on_every_copy_is_deleted_instead_of_edited(self) -> None:
        self.bot_settings.return_value = {KEY_REVIEWED_RECEIPT_CLEANUP: "1"}
        await self._notify()

        await self._approve()

        self.assertEqual({c.kwargs["chat_id"] for c in self.bot.delete_message.await_args_list}, {201, 202})
        self.bot.edit_message_text.assert_not_awaited()

    async def test_a_copy_telegram_will_not_delete_is_edited_with_the_outcome(self) -> None:
        self.bot_settings.return_value = {KEY_REVIEWED_RECEIPT_CLEANUP: "1"}
        self.bot.delete_message.side_effect = _refusal("message can't be deleted")
        await self._notify()

        await self._approve()

        self.assertEqual(self.bot.edit_message_text.await_count, 2)
        for call in self.bot.edit_message_text.await_args_list:
            self.assertEqual(_datas(call.kwargs["reply_markup"])[-1], NOTICE_CLOSE_CALLBACK)

    async def test_a_copy_already_gone_is_not_edited_again(self) -> None:
        self.bot_settings.return_value = {KEY_REVIEWED_RECEIPT_CLEANUP: "1"}
        self.bot.delete_message.side_effect = _refusal("message to delete not found")
        await self._notify()
        await self._approve()

        async with self.Session() as session:
            updated = await payment_review_messages.sync_review_messages(session, self.payment_id, bot=self.bot)

        self.assertEqual(updated, 2)
        self.bot.edit_message_text.assert_not_awaited()


class ListedReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_receipt_opened_from_the_list_is_registered_for_the_decision(self) -> None:
        payment = MagicMock(id=7, amount=1000, receipt_file_id="photo")
        customer = SimpleNamespace(full_name="Sara", username=None, telegram_id=1004)
        sent = MagicMock()
        callback = MagicMock()
        callback.from_user.id = 201
        callback.bot.send_photo = AsyncMock(return_value=sent)
        session = AsyncMock()
        scope = queue_lists.QueueScope(side=queue_lists.PLATFORM, shop_id=None)
        with patch.object(
            queue_lists.queues, "pending_receipt_in_queue", AsyncMock(return_value=(payment, customer))
        ), patch.object(queue_lists, "remember_review_message", AsyncMock()) as remember, patch.object(
            queue_lists, "sync_review_messages", AsyncMock(return_value=0)
        ) as sync:
            shown = await queue_lists.send_receipt(callback, session, scope, 7)

        self.assertTrue(shown)
        remember.assert_awaited_once_with(session, 7, callback.bot, sent)
        session.commit.assert_awaited()
        sync.assert_awaited_once_with(session, 7, bot=callback.bot)

    async def test_a_receipt_that_left_the_queue_is_not_sent(self) -> None:
        callback = MagicMock()
        callback.bot.send_photo = AsyncMock()
        scope = queue_lists.QueueScope(side=queue_lists.SHOP, shop_id=2)
        with patch.object(queue_lists.queues, "pending_receipt_in_queue", AsyncMock(return_value=None)), \
                patch.object(queue_lists, "remember_review_message", AsyncMock()) as remember:
            shown = await queue_lists.send_receipt(callback, AsyncMock(), scope, 7)

        self.assertFalse(shown)
        callback.bot.send_photo.assert_not_awaited()
        remember.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
