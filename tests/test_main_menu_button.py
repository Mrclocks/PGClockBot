"""Tests for automatic «🏠 منوی اصلی» button attachment, menu:main routing, and decision notice delivery."""

from __future__ import annotations

import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageText, SendDocument, SendMessage, SendRichMessage
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockParagraph,
    InputRichMessage,
    ReplyKeyboardMarkup,
)

from app.bot import chat_cleanup, chat_screen, keyboards as kb
from app.bot.chat_cleanup import ThrowawayLog
from app.bot.handlers import main_menu, payments
from app.services import main_menu_button as mmb
from app.services import payer_notify, table_bulk_ext
from app.services.notice_cleanup import DELETE_NOTICE_LABEL, with_delete_button
from app.services.notice_links import NOTICE_CLOSE_CALLBACK


def _callbacks(markup: InlineKeyboardMarkup | None) -> list[str]:
    if markup is None:
        return []
    return [b.callback_data or "" for row in markup.inline_keyboard for b in row]


class MainMenuButtonHelperTests(unittest.TestCase):
    def test_adds_main_menu_to_empty_or_action_only_markup(self) -> None:
        self.assertEqual(_callbacks(mmb.with_main_menu_button(None)), [mmb.MAIN_MENU_CALLBACK])
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👤 کاربر", callback_data="nto:adm:users:view:1")]])
        self.assertEqual(_callbacks(mmb.with_main_menu_button(markup)), ["nto:adm:users:view:1", mmb.MAIN_MENU_CALLBACK])

    def test_inserts_main_menu_above_red_delete_button(self) -> None:
        base = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📊 داشبورد", callback_data="nto:adm:dash")]])
        with_del = with_delete_button(base)
        result = mmb.with_main_menu_button(with_del)
        self.assertEqual(_callbacks(result), ["nto:adm:dash", mmb.MAIN_MENU_CALLBACK, NOTICE_CLOSE_CALLBACK])
        self.assertEqual(result.inline_keyboard[-1][0].text, DELETE_NOTICE_LABEL)

    def test_does_not_duplicate_when_back_or_home_or_cancel_exists(self) -> None:
        cases = [
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data="svc:list")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ بازگشت", callback_data=NOTICE_CLOSE_CALLBACK)]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خانه", callback_data="menu:home")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="منوی اصلی", callback_data=mmb.MAIN_MENU_CALLBACK)]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ انصراف", callback_data="inp:cancel:1")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="بستن", callback_data="x:close")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ عضو شدم", callback_data="forcejoin:check")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ می‌پذیرم", callback_data="terms:ok:entry")]]),
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔁 درخواست دوباره", callback_data="eapx:retry")]]),
        ]
        for markup in cases:
            with self.subTest(callbacks=_callbacks(markup)):
                self.assertIs(mmb.with_main_menu_button(markup), markup)

    def test_transient_texts_detected(self) -> None:
        for text in ("", "  ", "⏳ در حال باز کردن…", "بسته شد.", "⌨️", "·"):
            self.assertTrue(mmb.is_transient_text(text))
        self.assertFalse(mmb.is_transient_text("پرداخت شما رد شد."))


class ScreenRequestsMainMenuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        for name, value in (("_log", ThrowawayLog()), ("_homes", ThrowawayLog())):
            patcher = patch.object(chat_cleanup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(chat_screen, "_shown_keyboard", OrderedDict())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bot = MagicMock(id=1)

    async def _run(self, method):
        sent = MagicMock(message_id=10, chat=SimpleNamespace(id=method.chat_id, type="private"), bot=self.bot)
        make_request = AsyncMock(return_value=sent)
        with patch.object(chat_screen, "Message", MagicMock):
            await chat_screen.screen_requests(make_request, self.bot, method)
        return make_request.await_args.args[1]

    async def test_plain_private_message_and_inline_without_back_get_main_menu(self) -> None:
        plain = await self._run(SendMessage(chat_id=100, text="پرداخت رد شد."))
        self.assertEqual(_callbacks(plain.reply_markup), [mmb.MAIN_MENU_CALLBACK])

        inline = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✉️ پشتیبانی", callback_data="nto:nv:s:home")]])
        with_btn = await self._run(SendMessage(chat_id=100, text="اعلان", reply_markup=inline))
        self.assertEqual(_callbacks(with_btn.reply_markup), ["nto:nv:s:home", mmb.MAIN_MENU_CALLBACK])

        edited = await self._run(EditMessageText(chat_id=100, message_id=5, text="اعلان", reply_markup=inline))
        self.assertEqual(_callbacks(edited.reply_markup), ["nto:nv:s:home", mmb.MAIN_MENU_CALLBACK])

    async def test_reply_kb_loading_group_rich_document_broadcast_and_plain_edit_are_untouched(self) -> None:
        menu = kb.main_reply_keyboard("user", ui={})
        first = await self._run(SendMessage(chat_id=100, text="خوش آمدید", reply_markup=menu))
        self.assertIsInstance(first.reply_markup, ReplyKeyboardMarkup)
        second = await self._run(SendMessage(chat_id=100, text="لغو شد.", reply_markup=menu))
        self.assertIsNone(second.reply_markup)

        loading = await self._run(SendMessage(chat_id=100, text="⏳ در حال باز کردن…"))
        self.assertIsNone(loading.reply_markup)

        group = await self._run(SendMessage(chat_id=-100123456, text="پیام گروه"))
        self.assertIsNone(group.reply_markup)

        settled = await self._run(EditMessageText(chat_id=100, message_id=5, text="بسته شد.", reply_markup=None))
        self.assertIsNone(settled.reply_markup)

        doc = await self._run(SendDocument(chat_id=100, document="file_id_backup"))
        self.assertIsNone(doc.reply_markup)

        with mmb.suppress_main_menu():
            broadcast = await self._run(SendMessage(chat_id=100, text="پیام همگانی"))
        self.assertIsNone(broadcast.reply_markup)

        rich = InputRichMessage(blocks=[InputRichBlockParagraph(text="سلام")], is_rtl=True)
        rich_plain = await self._run(SendRichMessage(chat_id=100, rich_message=rich))
        self.assertIsNone(rich_plain.reply_markup)

        rich_inline = await self._run(
            SendRichMessage(chat_id=100, rich_message=rich, reply_markup=with_delete_button(None))
        )
        self.assertEqual(_callbacks(rich_inline.reply_markup), [mmb.MAIN_MENU_CALLBACK, NOTICE_CLOSE_CALLBACK])


class MainMenuHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_customer_restarts_home_with_fresh_keyboard(self) -> None:
        callback = SimpleNamespace(message=MagicMock(), answer=AsyncMock())
        state = AsyncMock()
        with (
            patch.object(main_menu, "effective_menu_role", AsyncMock(return_value="user")),
            patch.object(main_menu, "render_home", AsyncMock()) as render_home,
        ):
            await main_menu.cb_main_menu(callback, MagicMock(), MagicMock(), state)
        state.clear.assert_awaited_once()
        render_home.assert_awaited_once()
        self.assertTrue(render_home.await_args.kwargs["seed_reply_kb"])

    async def test_platform_admin_opens_admin_panel(self) -> None:
        callback = SimpleNamespace(message=MagicMock(), answer=AsyncMock())
        state = AsyncMock()
        with (
            patch.object(main_menu, "effective_menu_role", AsyncMock(return_value="admin")),
            patch.object(main_menu, "open_admin_home", AsyncMock()) as open_admin,
        ):
            await main_menu.cb_main_menu(callback, MagicMock(), MagicMock(), state, is_reseller_bot=False)
        state.clear.assert_awaited_once()
        open_admin.assert_awaited_once()
        self.assertFalse(open_admin.await_args.kwargs["prefer_edit"])

    async def test_shop_staff_on_reseller_bot_opens_shop_panel(self) -> None:
        callback = SimpleNamespace(message=MagicMock(), answer=AsyncMock())
        state = AsyncMock()
        with (
            patch.object(main_menu, "effective_menu_role", AsyncMock(return_value="reseller")),
            patch.object(main_menu, "open_reseller_home", AsyncMock()) as open_reseller,
        ):
            await main_menu.cb_main_menu(
                callback, MagicMock(), MagicMock(), state, is_reseller_bot=True, reseller_owner_id=42
            )
        state.clear.assert_awaited_once()
        open_reseller.assert_awaited_once()
        self.assertFalse(open_reseller.await_args.kwargs["prefer_edit"])


class DecisionNotificationReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_notify_payer_reuses_live_bot_and_enqueues_retry_on_transient_error(self) -> None:
        user = SimpleNamespace(id=10, telegram_id=777, reseller_id=None)
        session = SimpleNamespace(get=AsyncMock(return_value=user))
        live_bot = MagicMock()
        live_bot.send_message = AsyncMock()
        live_bot.session = MagicMock(close=AsyncMock())

        with patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock()) as opener:
            ok = await payer_notify.notify_payer(
                session, 10, title="✅ تأیید", body="انجام شد", shop_id=None, bot=live_bot
            )
        self.assertTrue(ok)
        opener.assert_not_awaited()
        live_bot.send_message.assert_awaited_once()
        live_bot.session.close.assert_not_awaited()

        live_bot.send_message.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        with patch.object(payer_notify, "_enqueue_payer_retry", AsyncMock()) as enqueue:
            ok2 = await payer_notify.notify_payer(
                session, 10, title="❌ رد", body="رد شد", shop_id=None, bot=live_bot
            )
        self.assertFalse(ok2)
        enqueue.assert_awaited_once()

    async def test_bot_payment_reject_uses_notify_payer_with_live_bot(self) -> None:
        bot = MagicMock()
        callback = SimpleNamespace(bot=bot, answer=AsyncMock())
        payment = SimpleNamespace(id=5, user_id=10, order_id=None, reseller_id=None)
        db_user = SimpleNamespace(telegram_id=1)
        session = SimpleNamespace(get=AsyncMock(return_value=None))

        with (
            patch.object(payments, "reject_payment", AsyncMock()),
            patch.object(payments, "get_all_settings", AsyncMock(return_value={})),
            patch("app.services.payer_notify.notify_payer", AsyncMock(return_value=True)) as notify,
        ):
            ok = await payments._reject_with_reason(callback, session, db_user, payment, "رسید ناخوانا")
        self.assertTrue(ok)
        notify.assert_awaited_once()
        self.assertIs(notify.await_args.kwargs["bot"], bot)
        self.assertIsNotNone(notify.await_args.kwargs["reply_markup"])

    async def test_bulk_reseller_apps_notifies_applicants_on_approve_and_reject(self) -> None:
        app_ok = SimpleNamespace(id=1, user_id=11, status="awaiting_approval")
        app_no = SimpleNamespace(id=2, user_id=12, status="awaiting_approval")
        session = MagicMock()

        with (
            patch("app.services.resellers.get_application", AsyncMock(side_effect=[app_ok, app_no])),
            patch("app.services.resellers.get_reseller_panel_base_url", AsyncMock(return_value="https://p.test")),
            patch("app.services.resellers.approve_application", AsyncMock(return_value=MagicMock())),
            patch("app.services.resellers.format_credentials_message", return_value="<b>creds</b>"),
            patch("app.services.resellers.reject_application", AsyncMock()),
            patch("app.services.payer_notify.notify_payer", AsyncMock(return_value=True)) as notify,
        ):
            ok1, fail1 = await table_bulk_ext.bulk_reseller_app_action(session, {}, [1], "approve")
            ok2, fail2 = await table_bulk_ext.bulk_reseller_app_action(session, {}, [2], "reject")

        self.assertEqual((ok1, fail1), (1, 0))
        self.assertEqual((ok2, fail2), (1, 0))
        self.assertEqual(notify.await_count, 2)
        self.assertEqual(notify.await_args_list[0].args[1], 11)
        self.assertEqual(notify.await_args_list[1].args[1], 12)


if __name__ == "__main__":
    unittest.main()
