"""The staff queues show their sub-lists as tabs: waiting/answered tickets and receipt categories."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot.handlers import queue_lists
from app.bot.view_switch import ACTIVE_MARK, ACTIVE_STYLE
from app.services.numbers import to_fa_digits

SHOP = queue_lists.shop_scope(51)


class TicketTabsTests(unittest.TestCase):
    def test_both_tabs_carry_their_counts_and_the_open_one_is_active(self) -> None:
        tabs = queue_lists.ticket_tabs(queue_lists.PLATFORM_SCOPE, answered=True, waiting=13, answered_count=2)
        self.assertEqual(
            [(t.label, t.callback_data, t.active) for t in tabs],
            [
                (f"🎫 در انتظار پاسخ ({to_fa_digits(13)})", "oq:p:t:w:0", False),
                (f"💬 پاسخ‌داده‌شده ({to_fa_digits(2)})", "oq:p:t:a:0", True),
            ],
        )

    def test_a_shop_tab_stays_on_the_shop_side(self) -> None:
        tabs = queue_lists.ticket_tabs(SHOP, answered=False, waiting=0, answered_count=0)
        self.assertEqual([t.callback_data for t in tabs], ["oq:s:t:w:0", "oq:s:t:a:0"])
        self.assertTrue(all(len(t.callback_data.encode()) <= 64 for t in tabs))


class ReceiptCategoryTabsTests(unittest.TestCase):
    def test_all_and_each_waiting_category_are_tabs(self) -> None:
        counts = {"purchase": 3, "renew": 0, "wallet": 2, "addon": 0, "reseller": 0}
        tabs = queue_lists.receipt_category_tabs(SHOP, counts, current="wallet")
        self.assertEqual([t.callback_data for t in tabs], ["oq:s:rc:all:0", "oq:s:rc:purchase:0", "oq:s:rc:wallet:0"])
        self.assertEqual([t.active for t in tabs], [False, False, True])
        self.assertEqual(tabs[0].label, f"📋 همه ({to_fa_digits(5)})")

    def test_a_single_waiting_kind_needs_no_tabs(self) -> None:
        counts = {"purchase": 0, "renew": 0, "wallet": 4, "addon": 0, "reseller": 0}
        self.assertEqual(queue_lists.receipt_category_tabs(SHOP, counts, current="wallet"), [])
        self.assertEqual(queue_lists.receipt_category_tabs(SHOP, counts, current="all"), [])

    def test_an_emptied_open_category_keeps_its_tab(self) -> None:
        counts = {"purchase": 1, "renew": 0, "wallet": 0, "addon": 0, "reseller": 0}
        tabs = queue_lists.receipt_category_tabs(SHOP, counts, current="renew")
        self.assertEqual([t.callback_data for t in tabs], ["oq:s:rc:all:0", "oq:s:rc:purchase:0", "oq:s:rc:renew:0"])
        self.assertTrue(tabs[-1].active)


class ShowTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_refused_rich_list_shows_the_tabs_on_its_keyboard(self) -> None:
        message = MagicMock()
        message.edit_text = AsyncMock(side_effect=[TelegramBadRequest(method=MagicMock(), message="rich refused"), None])
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="#1", callback_data="x")]])
        tabs = queue_lists.ticket_tabs(queue_lists.PLATFORM_SCOPE, answered=False, waiting=1, answered_count=0)

        await queue_lists._show(message, "<b>🎫 تیکت‌ها: ۱</b>\n#1 — <i>a</i>", markup, edit=True, tabs=tabs)

        rich_call, text_call = message.edit_text.await_args_list
        rich_rows = rich_call.kwargs["rich_message"].model_dump(exclude_none=True)["blocks"]
        self.assertEqual(rich_rows[0]["text"], ["🎫 تیکت‌ها: ۱"])
        self.assertEqual([b.get("style") for b in rich_rows[1]["buttons"]], [ACTIVE_STYLE, None])
        self.assertEqual(rich_call.kwargs["reply_markup"], markup)
        keyboard = text_call.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keyboard[0][0].text, f"{ACTIVE_MARK}🎫 در انتظار پاسخ (۱)")
        self.assertEqual(keyboard[-1][0].callback_data, "x")

    async def test_a_list_without_tabs_stays_plain_text(self) -> None:
        message = MagicMock()
        message.edit_text = AsyncMock()
        markup = InlineKeyboardMarkup(inline_keyboard=[])
        await queue_lists._show(message, "متن", markup, edit=True)
        message.edit_text.assert_awaited_once()
        self.assertNotIn("rich_message", message.edit_text.await_args.kwargs)


if __name__ == "__main__":
    unittest.main()
