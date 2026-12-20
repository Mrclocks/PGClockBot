"""Tab and sort buttons sit inside a rich screen, and on its keyboard when the screen falls back to text."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage

from app.bot.customer_list_screen import (
    ADMIN_LIST,
    SHOP_LIST,
    customer_list_screen,
    list_callback,
    parse_list_callback,
)
from app.bot.finance_report_view import period_options, report_period
from app.bot.handlers import admin, reseller
from app.bot.tg_utils import answer_rich_or_text, safe_edit_text
from app.bot.view_switch import ACTIVE_STYLE, ViewOption, keyboard_switch, rich_switch, with_keyboard_switch
from app.services.customer_list import SORT_EXPIRY, SORT_NEWEST, SORT_WALLET, CustomerPage


def options(count: int, active: int = 0) -> list[ViewOption]:
    return [ViewOption(label=f"o{i}", callback_data=f"x:{i}", active=i == active) for i in range(count)]


def rich_buttons(rich: InputRichMessage) -> list[list[dict]]:
    dumped = rich.model_dump(exclude_none=True)
    return [block["buttons"] for block in dumped["blocks"] if "buttons" in block]


def page(**extra) -> CustomerPage:
    values = {"users": [MagicMock()], "index": 0, "count": 1, "total": 1, "sort": SORT_NEWEST}
    return CustomerPage(**{**values, **extra})


class ViewSwitchTests(unittest.TestCase):
    def test_rows_hold_three_two_pairs_or_threes(self) -> None:
        self.assertEqual([len(r.buttons) for r in rich_switch(options(3))], [3])
        self.assertEqual([len(r.buttons) for r in rich_switch(options(4))], [2, 2])
        self.assertEqual([len(r) for r in keyboard_switch(options(5))], [3, 2])

    def test_only_the_chosen_option_is_styled_and_the_keyboard_also_marks_it(self) -> None:
        rich = [b for row in rich_switch(options(3, active=1)) for b in row.buttons]
        self.assertEqual([b.style for b in rich], [None, ACTIVE_STYLE, None])
        keyboard = keyboard_switch(options(3, active=1))[0]
        self.assertEqual([b.text for b in keyboard], ["o0", "✓ o1", "o2"])
        self.assertEqual([b.callback_data for b in keyboard], ["x:0", "x:1", "x:2"])

    def test_the_text_keyboard_puts_the_options_above_the_screens_own_rows(self) -> None:
        own = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="back", callback_data="b")]])
        rows = with_keyboard_switch(own, options(2)).inline_keyboard
        self.assertEqual([[b.text for b in row] for row in rows], [["✓ o0", "o1"], ["back"]])


class CustomerListScreenTests(unittest.TestCase):
    def test_list_callbacks_carry_sort_and_page_and_old_ones_still_open(self) -> None:
        self.assertEqual(parse_list_callback(list_callback(ADMIN_LIST, SORT_WALLET, 3), ADMIN_LIST), (SORT_WALLET, 3))
        self.assertEqual(parse_list_callback("adm:users:list:2", ADMIN_LIST), (SORT_NEWEST, 2))
        self.assertEqual(parse_list_callback("res:users:0", SHOP_LIST), (SORT_NEWEST, 0))
        for hostile in ("adm:users:list:zz:-1", "adm:users:list:", None, "other:3"):
            self.assertEqual(parse_list_callback(hostile, ADMIN_LIST), (SORT_NEWEST, 0))
        self.assertLessEqual(len(list_callback(SHOP_LIST, SORT_EXPIRY, 99_999).encode()), 64)

    def test_sort_buttons_are_in_the_message_and_restart_from_the_first_page(self) -> None:
        screen = customer_list_screen(
            title="👥", page=page(sort=SORT_WALLET, index=2, count=5, total=50), base=SHOP_LIST, buttons=[],
            empty_text="-",
        )
        buttons = [b for row in rich_buttons(screen.rich) for b in row]
        self.assertEqual([b["text"] for b in buttons], ["جدیدترین", "بیشترین موجودی", "زودترین انقضا", "نام"])
        self.assertEqual([b["callback_data"] for b in buttons], ["res:users:n:0", "res:users:w:0", "res:users:e:0", "res:users:a:0"])
        self.assertEqual([b.get("style") for b in buttons], [None, ACTIVE_STYLE, None, None])
        keyboard = [b.callback_data for row in screen.markup.inline_keyboard for b in row]
        # The keyboard keeps only the rows and the pager, which stays in the chosen order.
        self.assertEqual(keyboard, ["res:users:w:1", "res:users:w:3"])
        fallback = [b.text for b in screen.text_markup.inline_keyboard[0]]
        self.assertEqual(fallback, ["جدیدترین", "✓ بیشترین موجودی"])

    def test_the_list_validates_as_a_bot_api_edit(self) -> None:
        from aiogram.methods import EditMessageText

        screen = customer_list_screen(title="👥", page=page(), base=ADMIN_LIST, buttons=[], empty_text="-")
        EditMessageText(chat_id=1, message_id=2, rich_message=screen.rich, reply_markup=screen.markup)

    def test_page_line_uses_persian_digits_and_an_empty_list_says_so(self) -> None:
        screen = customer_list_screen(
            title="👥", page=page(users=[], total=0), base=ADMIN_LIST, buttons=[], empty_text="هنوز کاربری نیست",
        )
        self.assertIn("صفحه ۱ از ۱ · ۰ نفر", screen.text)
        self.assertIn("هنوز کاربری نیست", screen.text)
        self.assertIn("هنوز کاربری نیست", str(screen.rich.model_dump()))

    def test_a_hostile_title_or_name_stays_plain_text_in_the_rich_message(self) -> None:
        name = '<a href="x">Ali</a>'
        screen = customer_list_screen(
            title="👥", page=page(), base=ADMIN_LIST, empty_text="-",
            buttons=[InlineKeyboardButton(text=name, callback_data="adm:users:view:1")],
        )
        self.assertEqual(screen.markup.inline_keyboard[0][0].text, name)
        self.assertTrue(screen.rich.skip_entity_detection)


class TextFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_refused_rich_edit_shows_the_text_with_the_text_keyboard(self) -> None:
        message = MagicMock()
        message.edit_text = AsyncMock(side_effect=[TelegramBadRequest(MagicMock(), "rich refused"), None])
        rich_markup = InlineKeyboardMarkup(inline_keyboard=[])
        text_markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✓ o", callback_data="x")]])
        await safe_edit_text(
            message, "text", reply_markup=rich_markup, rich_message=MagicMock(), text_markup=text_markup
        )
        self.assertIs(message.edit_text.await_args_list[0].kwargs["reply_markup"], rich_markup)
        self.assertIs(message.edit_text.await_args_list[1].kwargs["reply_markup"], text_markup)

    async def test_a_refused_rich_message_is_sent_as_text_with_the_text_keyboard(self) -> None:
        message = MagicMock()
        message.answer_rich = AsyncMock(side_effect=TelegramBadRequest(MagicMock(), "rich refused"))
        message.answer = AsyncMock()
        text_markup = InlineKeyboardMarkup(inline_keyboard=[])
        await answer_rich_or_text(message, "text", rich_message=MagicMock(), text_markup=text_markup)
        self.assertIs(message.answer.await_args.kwargs["reply_markup"], text_markup)


class ReportPeriodTests(unittest.TestCase):
    def test_period_tabs_switch_the_report_and_mark_the_current_one(self) -> None:
        tabs = period_options("adm:reports", "month")
        self.assertEqual([t.callback_data for t in tabs], ["adm:reports:day", "adm:reports:week", "adm:reports:month"])
        self.assertEqual([t.active for t in tabs], [False, False, True])

    def test_an_unknown_period_opens_the_week(self) -> None:
        for data in ("adm:reports", "adm:reports:year", None, "res:reports:x:day;"):
            self.assertEqual(report_period(data), "week")
        self.assertEqual(report_period("res:reports:day"), "day")


class ListHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_shop_list_reads_only_the_signed_in_shop_in_the_tapped_order(self) -> None:
        callback = MagicMock(data="res:users:e:2", answer=AsyncMock(), message=MagicMock())
        empty = CustomerPage(users=[], index=0, count=1, total=0, sort=SORT_EXPIRY)
        with (
            patch.object(reseller, "_actor", AsyncMock(return_value=(5, MagicMock()))),
            patch.object(reseller, "has_bot_perm", return_value=True),
            patch.object(reseller, "customer_page", AsyncMock(return_value=empty)) as listed,
            patch.object(reseller, "load_services_by_user_ids", AsyncMock(return_value={})),
            patch.object(reseller, "marks_for", AsyncMock(return_value={})),
            patch.object(reseller, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await reseller.res_users_list(callback, MagicMock(), MagicMock(), is_reseller_bot=True, reseller_owner_id=5)
        self.assertEqual(
            (listed.await_args.kwargs["shop_id"], listed.await_args.kwargs["sort"], listed.await_args.kwargs["page"]),
            (5, SORT_EXPIRY, 2),
        )
        self.assertIsInstance(edit.await_args.kwargs["rich_message"], InputRichMessage)
        self.assertIsNotNone(edit.await_args.kwargs["text_markup"])

    async def test_a_shop_without_the_dashboard_permission_gets_no_list(self) -> None:
        callback = MagicMock(data="res:users:w:0", answer=AsyncMock(), message=MagicMock())
        with (
            patch.object(reseller, "_actor", AsyncMock(return_value=(5, MagicMock()))),
            patch.object(reseller, "has_bot_perm", return_value=False),
            patch.object(reseller, "customer_page", AsyncMock()) as listed,
        ):
            await reseller.res_users_list(callback, MagicMock(), MagicMock(), is_reseller_bot=True, reseller_owner_id=5)
        listed.assert_not_awaited()

    async def test_the_admin_report_puts_its_period_tabs_inside_the_rich_message(self) -> None:
        from tests.test_staff_rich_screens import report

        callback = MagicMock(data="adm:reports:day", answer=AsyncMock(), message=MagicMock())
        with (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)),
            patch.object(admin, "_is_admin", return_value=True),
            patch.object(admin, "get_all_settings", AsyncMock(return_value={})),
            patch("app.services.finance_reports.build_finance_report", AsyncMock(return_value=report())),
            patch.object(admin, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await admin.adm_reports(callback, MagicMock(), MagicMock())
        kwargs = edit.await_args.kwargs
        tabs = rich_buttons(kwargs["rich_message"])[0]
        self.assertEqual([t["callback_data"] for t in tabs], ["adm:reports:day", "adm:reports:week", "adm:reports:month"])
        self.assertEqual(tabs[0].get("style"), ACTIVE_STYLE)
        keyboard = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertNotIn("adm:reports:week", keyboard)
        self.assertEqual(kwargs["text_markup"].inline_keyboard[0][0].text, "✓ امروز")


if __name__ == "__main__":
    unittest.main()
