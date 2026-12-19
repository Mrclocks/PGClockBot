"""The admin's plans screen carries «کاربران / نمایندگان» tabs inside its rich message."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import nav_inline
from app.bot.plans_audience_tabs import plans_overview_rich, plans_overview_text_keyboard
from app.bot.view_switch import ACTIVE_STYLE

OVERVIEW = "💎 <b>پلن‌های کاربران</b>\nزیرعنوان &amp; توضیح\n\nپلن‌های ثابت: <b>3</b>\nبرای ویرایش روی پلن بزنید."


def tabs(rich) -> list[dict]:
    return [b for block in rich.model_dump(exclude_none=True)["blocks"] if "buttons" in block for b in block["buttons"]]


def _session_with_plans(plans: list) -> MagicMock:
    result = MagicMock()
    result.scalars.return_value.all.return_value = plans
    return MagicMock(execute=AsyncMock(return_value=result))


class TabsTests(unittest.TestCase):
    def test_the_open_audience_is_the_active_tab_under_the_title(self) -> None:
        rich = plans_overview_rich(OVERVIEW, "resellers")
        blocks = rich.model_dump(exclude_none=True)["blocks"]
        self.assertEqual(blocks[0]["text"], ["💎 پلن‌های کاربران"])
        self.assertIn("buttons", blocks[1])
        self.assertEqual([t["callback_data"] for t in tabs(rich)], ["nv:adm:plans:aud:users", "nv:adm:plans:aud:resellers"])
        self.assertEqual([t.get("style") for t in tabs(rich)], [None, ACTIVE_STYLE])
        # Tags are dropped and entities read as text, so nothing from the HTML shows as markup.
        self.assertEqual(blocks[2]["text"], ["زیرعنوان & توضیح"])
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    def test_the_text_version_gets_the_tabs_as_its_first_row(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="y")]])
        keyboard = plans_overview_text_keyboard(markup, "users")
        self.assertEqual([b.text for b in keyboard.inline_keyboard[0]], ["✓ کاربران", "نمایندگان"])
        self.assertEqual(keyboard.inline_keyboard[1][0].callback_data, "y")


class OverviewScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_users_overview_is_shown_rich_with_a_text_keyboard_holding_the_tabs(self) -> None:
        from app.bot.handlers import admin_plans

        present = AsyncMock()
        with (
            patch("app.bot.nav_inline.present_nav_panel", new=present),
            patch.object(admin_plans, "get_all_settings", new=AsyncMock(return_value={})),
        ):
            await admin_plans.send_users_plans_overview(MagicMock(answer=AsyncMock()), _session_with_plans([]), None)
        kwargs = present.await_args.kwargs
        self.assertEqual(tabs(kwargs["rich_message"])[0].get("style"), ACTIVE_STYLE)
        inline = [b.callback_data for row in kwargs["inline"].inline_keyboard for b in row]
        self.assertNotIn("nv:adm:plans:aud:resellers", inline)
        self.assertEqual(kwargs["text_inline"].inline_keyboard[0][1].callback_data, "nv:adm:plans:aud:resellers")


class PanelFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_refused_rich_panel_shows_the_text_with_its_own_keyboard(self) -> None:
        inline = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="a", callback_data="a")]])
        text_inline = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="tab", callback_data="t")]])
        message = MagicMock()
        message.edit_text = AsyncMock(side_effect=[TelegramBadRequest(method=MagicMock(), message="rich refused"), None])
        with (
            patch.object(nav_inline, "is_bot_panel_message", return_value=True),
            patch.object(nav_inline, "panel_from_edit"),
            patch.object(nav_inline, "remember_nav_panel", AsyncMock()),
            patch.object(nav_inline, "sweep_above", AsyncMock()),
        ):
            await nav_inline.present_nav_panel(
                message, text="t", inline=inline, rich_message=plans_overview_rich(OVERVIEW, "users"),
                text_inline=text_inline,
            )
        rich_call, text_call = message.edit_text.await_args_list
        self.assertIs(rich_call.kwargs["reply_markup"], inline)
        self.assertIs(text_call.kwargs["reply_markup"], text_inline)

    async def test_without_a_text_keyboard_the_text_keeps_the_panel_keyboard(self) -> None:
        inline = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="a", callback_data="a")]])
        message = MagicMock(edit_text=AsyncMock())
        with (
            patch.object(nav_inline, "is_bot_panel_message", return_value=True),
            patch.object(nav_inline, "panel_from_edit"),
            patch.object(nav_inline, "remember_nav_panel", AsyncMock()),
            patch.object(nav_inline, "sweep_above", AsyncMock()),
        ):
            await nav_inline.present_nav_panel(message, text="t", inline=inline)
        self.assertIs(message.edit_text.await_args.kwargs["reply_markup"], inline)


if __name__ == "__main__":
    unittest.main()
