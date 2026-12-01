"""Editable fixed bot texts: rendering, validation, the in-menu editor and shop isolation."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, RichTextCustomEmoji
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import edit_mode
from app.bot.handlers import bot_text_editor as editor
from app.bot.service_name_step import service_name_keyboard, service_name_prompt
from app.db.models import Base
from app.services.bot_text_edits import group_text, save_bot_text, validate_bot_text
from app.services.bot_text_render import button, label_row, text_html, text_rich
from app.services.bot_texts import GROUPS, SERVICE_NAME, TEXTS, bot_setting_subs, web_setting_groups
from app.services.rich_text import is_message_rich_key, pack_rich_text, utf16_len
from app.services.screen_editor import EditorActor, edit_mode_store
from app.services.service_card_rich import build_service_card_rich
from app.services.users import DEFAULT_SETTINGS, clear_settings_cache, get_all_settings
from tests.postgres_support import add_shop_users, scoped_async_engine

SHOP_A = 51
SHOP_B = 52
OWNER = EditorActor(user_id=1, shop_id=None)


def premium(text: str, emoji: str, emoji_id: str) -> str:
    offset = utf16_len(text[: text.index(emoji)])
    entity = MessageEntity(type="custom_emoji", offset=offset, length=utf16_len(emoji), custom_emoji_id=emoji_id)
    return pack_rich_text(text, [entity])


def typed(text: str, emoji: str | None = None, emoji_id: str = "9") -> SimpleNamespace:
    entities = None
    if emoji:
        offset = utf16_len(text[: text.index(emoji)])
        entities = [MessageEntity(type="custom_emoji", offset=offset, length=utf16_len(emoji), custom_emoji_id=emoji_id)]
    return SimpleNamespace(text=text, entities=entities)


class CatalogTests(unittest.TestCase):
    def test_every_text_has_a_default_setting_and_keeps_premium_emoji(self) -> None:
        for key, text in TEXTS.items():
            with self.subTest(key=key):
                self.assertEqual(DEFAULT_SETTINGS[key], text.default)
                self.assertTrue(is_message_rich_key(key))

    def test_every_text_is_offered_in_the_bot_and_web_settings(self) -> None:
        bot_keys = {field[0] for _sub, _title, fields in bot_setting_subs() for field in fields}
        web_keys = {field[0] for fields in web_setting_groups().values() for field in fields}
        self.assertEqual(bot_keys, set(TEXTS))
        self.assertEqual(web_keys, set(TEXTS))
        for _sub, _title, fields in bot_setting_subs():
            self.assertLessEqual(len(fields), 8)

    def test_editor_callbacks_fit_telegram_limit(self) -> None:
        for group in GROUPS:
            for mode_view in ("g", "p"):
                request = editor.TextRequest("r", mode_view, group.id, mode="m" if mode_view == "g" else "p")
                _text, markup = editor.list_view(request, group, {})
                for row in markup.inline_keyboard:
                    for btn in row:
                        self.assertLessEqual(len(btn.callback_data.encode()), 64)
                        parsed = editor.parse_request(btn.callback_data)
                        self.assertTrue(parsed is not None or btn.callback_data.startswith("ed:"), btn.callback_data)


class RenderTests(unittest.TestCase):
    def test_blank_value_uses_the_built_in_wording(self) -> None:
        self.assertEqual(text_html({"wallet_label_balance": "  "}, "wallet_label_balance"), "💵 موجودی")

    def test_stored_text_is_escaped_and_keeps_premium_emoji(self) -> None:
        ui = {"service_name_prompt": premium("🔥 <b>اسم</b> & بفرستید", "🔥", "7")}
        self.assertEqual(
            text_html(ui, "service_name_prompt"),
            '<tg-emoji emoji-id="7">🔥</tg-emoji> &lt;b&gt;اسم&lt;/b&gt; &amp; بفرستید',
        )

    def test_placeholder_values_are_escaped(self) -> None:
        self.assertEqual(text_html({}, "checkout_title", order_id="<5>"), "🧾 سفارش #&lt;5&gt;")

    def test_label_row_keeps_the_icon_outside_the_bold_label(self) -> None:
        ui = {"wallet_label_balance": premium("💎 اعتبار", "💎", "8")}
        self.assertEqual(
            label_row(ui, "wallet_label_balance", "<b>1</b>"),
            '‏<tg-emoji emoji-id="8">💎</tg-emoji> <b>اعتبار:</b> <b>1</b>',
        )

    def test_rich_text_pieces_carry_the_premium_emoji(self) -> None:
        pieces = text_rich({"service_card_title": premium("  📦 سرویس", "📦", "3")}, "service_card_title")
        self.assertIsInstance(pieces[0], RichTextCustomEmoji)
        self.assertEqual(pieces[0].custom_emoji_id, "3")
        self.assertEqual(pieces[1:], [" سرویس"])

    def test_button_takes_the_premium_emoji_as_its_icon(self) -> None:
        ui = {"service_name_btn_random": premium("🎲 تصادفی", "🎲", "4")}
        built = button(ui, "service_name_btn_random", callback_data="x")
        self.assertEqual((built.text, built.icon_custom_emoji_id), ("تصادفی", "4"))


class ValidationTests(unittest.TestCase):
    def test_rules(self) -> None:
        _group, title = group_text("inv", 0)
        _group, cancel = group_text("snm", 3)
        cases = {
            "empty": (title, "   "),
            "unknown placeholder": (title, "سفارش {ordr_id}"),
            "button on two lines": (cancel, "لغو\nخرید"),
            "too long": (cancel, "x" * 65),
        }
        for name, (text, raw) in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                validate_bot_text(text, raw)
        self.assertEqual(validate_bot_text(title, " فاکتور {order_id} "), "فاکتور {order_id}")

    def test_unknown_group_or_index_is_refused(self) -> None:
        for group_id, index in (("zzz", 0), ("inv", 99), ("inv", -1)):
            with self.subTest(group_id=group_id, index=index), self.assertRaises(ValueError):
                group_text(group_id, index)

    def test_forged_callbacks_do_not_parse(self) -> None:
        for data in ("edt:a:t:inv:m", "edt:a:g:zzz", "edt:x:g:inv", "edt:a:t:inv:1", "edt:a:l:inv"):
            with self.subTest(data=data):
                self.assertIsNone(editor.parse_request(data))


class MessagesTests(unittest.TestCase):
    def test_service_name_step_uses_the_shops_texts(self) -> None:
        ui = {"service_name_title": premium("🪪 اسم دلخواه", "🪪", "6"), "service_name_btn_cancel": "بی‌خیال"}
        self.assertTrue(service_name_prompt(ui).startswith('<tg-emoji emoji-id="6">🪪</tg-emoji> <b>اسم دلخواه</b>'))
        rows = service_name_keyboard(ui, 7).inline_keyboard
        self.assertEqual([r[0].text for r in rows], ["🎲 اسم تصادفی", "بی‌خیال"])

    def test_unedited_service_card_is_unchanged_and_edited_one_is_premium(self) -> None:
        info = {"username": "u", "status": "active", "used_traffic": 1, "data_limit": 10, "expire": None}
        plain = build_service_card_rich(info, ui={}).model_dump(mode="json", exclude_none=True)
        self.assertEqual(plain["blocks"][0]["text"], "📦 سرویس شما")
        ui = {"service_card_title": premium("🛰 سرویس", "🛰", "2"), "service_card_label_used": "مصرف"}
        edited = build_service_card_rich(info, ui=ui).model_dump(mode="json", exclude_none=True)
        self.assertEqual(edited["blocks"][0]["text"][0]["custom_emoji_id"], "2")
        self.assertIn("مصرف", str(edited["blocks"][2]))


class EditRowTests(unittest.TestCase):
    def test_edit_row_only_for_an_active_editor(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="x")]])
        self.assertIs(edit_mode.with_text_edit_row(markup, SERVICE_NAME.id), markup)
        with edit_mode.editing_as(EditorActor(user_id=3, shop_id=SHOP_A)):
            added = edit_mode.with_text_edit_row(markup, SERVICE_NAME.id)
        self.assertEqual(added.inline_keyboard[-1][0].callback_data, "edt:r:g:snm")


class EditorStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(sessions, SHOP_A, SHOP_B)
        self.session = sessions()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        edit_mode_store.deactivate(EditorActor(user_id=3, shop_id=SHOP_A))
        await self.session.close()
        await self.engine.dispose()

    async def setting(self, key: str, shop_id: int) -> str:
        clear_settings_cache()
        return (await get_all_settings(self.session, reseller_id=shop_id)).get(key, "")

    async def test_a_shop_saves_only_its_own_copy_with_premium_emoji(self) -> None:
        _group, text = group_text("wal", 0)
        message = typed("💎 اعتبار", "💎", "8")
        await save_bot_text(
            self.session, EditorActor(user_id=3, shop_id=SHOP_A), text, raw=message.text, entities=message.entities
        )
        self.assertIn('"custom_emoji_id":"8"', await self.setting(text.key, SHOP_A))
        self.assertEqual(await self.setting(text.key, SHOP_B), text.default)
        self.assertEqual(await self.setting(text.key, 0), text.default)

    async def test_editor_refuses_when_edit_mode_is_off(self) -> None:
        callback = SimpleNamespace(answer=AsyncMock(), message=None)
        state = AsyncMock()
        request = editor.parse_request("edt:r:t:wal:0:m")
        with patch.object(editor, "is_editor_enabled", AsyncMock(return_value=True)):
            await editor._handle(callback, self.session, EditorActor(user_id=3, shop_id=SHOP_A), request, state)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))
        state.set_state.assert_not_awaited()

    async def test_typed_answer_is_saved_for_the_editing_shop(self) -> None:
        actor = EditorActor(user_id=3, shop_id=SHOP_A)
        edit_mode_store.activate(actor)
        state = AsyncMock()
        state.get_data.return_value = {"edt_group": "wal", "edt_index": 1, "edt_key": "wallet_label_points", "edt_mode": "m"}
        message = MagicMock(text="⭐ امتیاز من", entities=None, answer=AsyncMock())
        with (
            patch.object(editor, "is_editor_enabled", AsyncMock(return_value=True)),
            patch.object(editor, "is_menu_tap", return_value=False),
        ):
            await editor._save_text(message, state, self.session, actor)
        self.assertEqual(await self.setting("wallet_label_points", SHOP_A), "⭐ امتیاز من")
        self.assertEqual(await self.setting("wallet_label_points", SHOP_B), "⭐ امتیاز")
        self.assertIn(editor.TEXT_SAVED, message.answer.await_args.args[0])

    async def test_a_stale_prompt_for_another_text_is_refused(self) -> None:
        actor = EditorActor(user_id=3, shop_id=SHOP_A)
        edit_mode_store.activate(actor)
        state = AsyncMock()
        state.get_data.return_value = {"edt_group": "wal", "edt_index": 1, "edt_key": "checkout_title", "edt_mode": "m"}
        message = MagicMock(text="x", entities=None, answer=AsyncMock())
        with (
            patch.object(editor, "is_editor_enabled", AsyncMock(return_value=True)),
            patch.object(editor, "is_menu_tap", return_value=False),
        ):
            await editor._save_text(message, state, self.session, actor)
        self.assertEqual(await self.setting("wallet_label_points", SHOP_A), "⭐ امتیاز")
        state.set_state.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
