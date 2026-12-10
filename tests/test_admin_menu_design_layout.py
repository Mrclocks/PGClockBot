"""The owner's panel follows the menu design: one main action on top, plain settings buttons,
and every «بازگشت» with the bot's own label and color, even where a screen passes no settings."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError

from app.bot import keyboards as kb
from app.bot.admin_menu_entries import NEW_BROADCAST_CALLBACK
from app.bot.broadcast_segments import PLATFORM_LIST
from app.bot.handlers.admin_plan_editor import _plan_detail_keyboard
from app.bot.handlers.plan_catalog_manage import _cat_list_markup
from app.bot.nav_inline import (
    admin_broadcast_audience_keyboard,
    admin_broadcast_hub_keyboard,
    admin_resellers_hub_keyboard,
)
from app.bot.panel_history import panel_history
from app.bot.screen_settings import ScreenSettingsMiddleware, screen_settings, using_screen_settings
from app.db.models import BotUser
from app.services.notifications import _send_to_chats
from app.services.retired_text_defaults import refresh_retired_defaults
from app.services.users import DEFAULT_SETTINGS
from tests.chat_sim import ChatSim

CUSTOM_BACK = {**DEFAULT_SETTINGS, "btn_back": "🔙 قبلی", "btn_style_back": "danger"}


def _rows(markup: InlineKeyboardMarkup) -> list[list[InlineKeyboardButton]]:
    return markup.inline_keyboard


def _data(markup: InlineKeyboardMarkup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


class BackButtonTests(unittest.TestCase):
    def test_a_back_button_built_without_settings_uses_the_bots_own(self) -> None:
        with using_screen_settings(CUSTOM_BACK):
            button = kb.back_button(None, "adm:x")
        self.assertEqual(button.text, "🔙 قبلی")
        self.assertEqual(button.style, "danger")

    def test_a_hand_labelled_back_button_shows_the_configured_label(self) -> None:
        with using_screen_settings(CUSTOM_BACK):
            button = kb._ikb("⬅️ برگشت", callback_data="adm:x", label_key=kb.BACK_LABEL_KEY)
        self.assertEqual((button.text, button.style), ("🔙 قبلی", "danger"))

    def test_outside_an_update_the_default_back_button_is_shown(self) -> None:
        self.assertIsNone(screen_settings())
        self.assertEqual(kb.back_button(None, "adm:x").text, DEFAULT_SETTINGS["btn_back"])


class ScreenSettingsMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_handler_sees_the_settings_of_its_bot(self) -> None:
        seen: list[dict | None] = []

        async def handler(_event: object, _data: dict) -> None:
            seen.append(screen_settings())

        with patch("app.bot.screen_settings.get_all_settings", AsyncMock(return_value=CUSTOM_BACK)):
            await ScreenSettingsMiddleware()(handler, SimpleNamespace(), {"session": object()})
        self.assertEqual(seen, [CUSTOM_BACK])
        self.assertIsNone(screen_settings())

    async def test_a_database_error_still_runs_the_handler(self) -> None:
        handler = AsyncMock(return_value="done")
        failing = AsyncMock(side_effect=SQLAlchemyError("down"))
        with (
            patch("app.bot.screen_settings.get_all_settings", failing),
            patch("app.bot.screen_settings.rollback_quiet", AsyncMock()) as rollback,
        ):
            result = await ScreenSettingsMiddleware()(handler, SimpleNamespace(), {"session": object()})
        self.assertEqual(result, "done")
        rollback.assert_awaited_once()


class LayoutTests(unittest.TestCase):
    def test_representatives_open_with_search_alone_and_blue(self) -> None:
        rows = _rows(admin_resellers_hub_keyboard(dict(DEFAULT_SETTINGS)))
        self.assertEqual([b.callback_data for b in rows[0]], ["adm:resellers:search"])
        self.assertEqual(rows[0][0].style, "primary")
        self.assertEqual([b.callback_data for b in rows[1]], ["adm:resellers:list:0", "adm:resellers:add"])
        self.assertIsNone(rows[1][1].style)

    def test_an_owner_who_kept_the_old_blue_add_button_gets_the_new_default(self) -> None:
        stored = {"btn_style_adm_res_add": "primary", "btn_style_adm_res_search": ""}
        refreshed = refresh_retired_defaults(stored, DEFAULT_SETTINGS)
        self.assertEqual(refreshed["btn_style_adm_res_add"], "")
        self.assertEqual(refreshed["btn_style_adm_res_search"], "primary")

    def test_a_kept_old_audience_caption_moves_to_the_new_hub_caption(self) -> None:
        stored = {"screen_caption_a_broadcast": "مخاطبان پیام را انتخاب کنید:"}
        refreshed = refresh_retired_defaults(stored, DEFAULT_SETTINGS)
        self.assertEqual(refreshed["screen_caption_a_broadcast"], DEFAULT_SETTINGS["screen_caption_a_broadcast"])
        self.assertNotIn("مخاطب", refreshed["screen_caption_a_broadcast"])

    def test_group_messages_offer_one_new_message_button_instead_of_five_audiences(self) -> None:
        markup = admin_broadcast_hub_keyboard(dict(DEFAULT_SETTINGS))
        self.assertEqual([b.callback_data for b in _rows(markup)[0]], [NEW_BROADCAST_CALLBACK])
        self.assertFalse([d for d in _data(markup) if d.startswith("adm:broadcast:aud:")])

    def test_the_audience_step_lists_every_audience_and_returns_to_group_messages(self) -> None:
        data = _data(admin_broadcast_audience_keyboard(dict(DEFAULT_SETTINGS)))
        for audience in ("all", "users", "resellers", "admins"):
            self.assertIn(f"adm:broadcast:aud:{audience}", data)
        self.assertIn(PLATFORM_LIST, data)
        self.assertEqual(data[-1], "nv:adm:broadcast")

    def test_plan_edit_buttons_are_plain_and_only_delete_is_red(self) -> None:
        plan = SimpleNamespace(id=4, is_active=True, pg_template_id=2, pg_group_ids=[1])
        styles = {
            b.callback_data: b.style
            for row in _plan_detail_keyboard(plan, dict(DEFAULT_SETTINGS)).inline_keyboard
            for b in row
            if b.callback_data and "back" not in b.callback_data
        }
        colored = {data: style for data, style in styles.items() if style}
        self.assertTrue(all(style == "danger" for style in colored.values()), colored)

    def test_each_category_name_has_a_full_row(self) -> None:
        cats = [SimpleNamespace(id=3, name="دستهٔ بسیار طولانی برای آزمایش", is_active=True)]
        rows = _rows(_cat_list_markup(cats, ui=dict(DEFAULT_SETTINGS)))
        name_rows = [row for row in rows if any("دستهٔ بسیار طولانی" in b.text for b in row)]
        self.assertEqual(len(name_rows), 1)
        self.assertEqual(len(name_rows[0]), 1)


class NewBroadcastFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(5411)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add(BotUser(id=1, telegram_id=5411, referral_code="own", role="admin"))
            await session.commit()

    async def test_the_owner_picks_the_audience_after_new_message(self) -> None:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="پیام", callback_data="nv:adm:broadcast")]]
        )
        await _send_to_chats(self.sim.bot, [self.sim.telegram_id], "📢", markup=markup)
        await self.sim.tap("پیام")
        await self.sim.tap(DEFAULT_SETTINGS["btn_adm_bc_new"])
        await self.sim.tap(DEFAULT_SETTINGS["btn_bc_aud_all"])
        screen = "\n".join(m.text for m in self.sim.telegram.visible())
        self.assertIn("📢 مخاطب:", screen)
