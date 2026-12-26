"""Tests for automatic «🏠 منوی اصلی» button attachment, menu:main routing, and decision notice delivery."""

from __future__ import annotations

import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageText, SendDocument, SendMessage, SendPhoto, SendRichMessage
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockParagraph,
    InputRichMessage,
    ReplyKeyboardMarkup,
)

from app.bot import chat_cleanup, chat_screen, keyboards as kb
from app.bot.chat_cleanup import ThrowawayLog
from app.bot.handlers import main_menu
from app.bot.panel_back import BACK_LABEL_KEY
from app.bot.screen_settings import using_screen_settings
from app.services import receipt_rejection
from app.services.receipt_reject_reasons import SYSTEM_REASONS
from app.services import main_menu_button as mmb
from app.services import payer_notify, table_bulk_ext
from app.services import reseller_application_notify as applicant_notify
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

    def test_review_card_decisions_count_as_a_way_out(self) -> None:
        for ok, no in (("payrev:ok:105", "payrev:no:105"), ("ordrev:ok:7", "ordrev:no:7"), ("adm:resapp:ok:3", "adm:resapp:no:3")):
            card = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ تأیید", callback_data=ok),
                InlineKeyboardButton(text="❌ رد", callback_data=no),
            ]])
            with self.subTest(callback=ok):
                self.assertIs(mmb.with_main_menu_button(card), card)

    def test_action_labels_that_only_mention_an_exit_word_still_get_main_menu(self) -> None:
        for label in ("🗑 بستن بدون بازگشت وجه", "↩️ لغو و بازگشت وجه", "ابطال و بازگشت وجه به کیف", "↩️ بازگشت وجه"):
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data="void:x:1")]])
            with self.subTest(label=label):
                self.assertEqual(_callbacks(mmb.with_main_menu_button(markup)), ["void:x:1", mmb.MAIN_MENU_CALLBACK])

    def test_renamed_back_label_is_recognised(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 قبلی", callback_data="svc:list")]])
        self.assertEqual(_callbacks(mmb.with_main_menu_button(markup)), ["svc:list", mmb.MAIN_MENU_CALLBACK])
        self.assertIs(mmb.with_main_menu_button(markup, back_labels=["🔙 قبلی"]), markup)

    def test_empty_inline_keyboard_stays_empty(self) -> None:
        cleared = InlineKeyboardMarkup(inline_keyboard=[])
        self.assertIs(mmb.with_main_menu_button(cleared), cleared)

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


class ScreenRequestsExitRulesTests(ScreenRequestsMainMenuTests):
    async def test_reply_under_a_review_card_is_untouched(self) -> None:
        photo = await self._run(SendPhoto(chat_id=100, photo="file_id", caption="📎 تصویر دیگر رسید", reply_to_message_id=7))
        self.assertIsNone(photo.reply_markup)

    async def test_review_card_keeps_only_its_decision_buttons(self) -> None:
        card = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ تأیید", callback_data="payrev:ok:105"),
            InlineKeyboardButton(text="❌ رد", callback_data="payrev:no:105"),
        ]])
        sent = await self._run(SendMessage(chat_id=100, text="رسید #105", reply_markup=card))
        self.assertEqual(_callbacks(sent.reply_markup), ["payrev:ok:105", "payrev:no:105"])

    async def test_clearing_a_cards_buttons_adds_nothing(self) -> None:
        edited = await self._run(
            EditMessageText(chat_id=100, message_id=5, text="✅ تأیید شد", reply_markup=InlineKeyboardMarkup(inline_keyboard=[]))
        )
        self.assertEqual(_callbacks(edited.reply_markup), [])

    async def test_the_bots_renamed_back_button_counts_as_a_way_out(self) -> None:
        panel = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 قبلی", callback_data="svc:list")]])
        with using_screen_settings({BACK_LABEL_KEY: "🔙 قبلی"}):
            sent = await self._run(SendMessage(chat_id=100, text="سرویس‌ها", reply_markup=panel))
        self.assertEqual(_callbacks(sent.reply_markup), ["svc:list"])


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

    async def test_login_details_never_reach_the_plain_text_retry_queue(self) -> None:
        user = SimpleNamespace(id=10, telegram_id=777, reseller_id=None)
        session = SimpleNamespace(get=AsyncMock(return_value=user))
        live_bot = MagicMock()
        live_bot.send_message = AsyncMock(side_effect=TelegramNetworkError(method=MagicMock(), message="timeout"))
        creds = {"unified_credentials": True, "panel_username": "rep_user", "panel_password": "S3cret-pass", "panel_url": "https://p.test"}

        with patch.object(payer_notify, "_enqueue_payer_retry", AsyncMock()) as enqueue:
            delivered = await applicant_notify.tell_applicant_approved(session, 10, creds, bot=live_bot)

        self.assertFalse(delivered)
        self.assertIn("S3cret-pass", live_bot.send_message.await_args.args[1])
        queued = enqueue.await_args.kwargs["body"]
        self.assertNotIn("S3cret-pass", queued)
        self.assertEqual(queued, applicant_notify.CREDENTIALS_RETRY_TEXT)

    def test_admin_is_told_when_login_details_were_not_delivered(self) -> None:
        self.assertEqual(applicant_notify.credentials_delivery_note(True), applicant_notify.CREDENTIALS_SENT_NOTE)
        self.assertEqual(applicant_notify.credentials_delivery_note(False), applicant_notify.CREDENTIALS_NOT_SENT_NOTE)

    async def _reject(self, payment: SimpleNamespace, bot: MagicMock, order: SimpleNamespace | None = None) -> AsyncMock:
        session = SimpleNamespace(get=AsyncMock(return_value=order))
        with (
            patch.object(receipt_rejection, "get_all_settings", AsyncMock(return_value={})),
            patch.object(receipt_rejection, "notify_payer", AsyncMock(return_value=True)) as notify,
        ):
            ok = await receipt_rejection.tell_payer_rejected(session, payment, SYSTEM_REASONS[0], platform_bot=bot)
        self.assertTrue(ok)
        notify.assert_awaited_once()
        self.assertIsNotNone(notify.await_args.kwargs["reply_markup"])
        return notify

    async def test_platform_payment_reject_reuses_the_reviewers_bot(self) -> None:
        bot = MagicMock()
        notify = await self._reject(SimpleNamespace(id=5, user_id=10, order_id=None, reseller_id=None), bot)
        self.assertIs(notify.await_args.kwargs["bot"], bot)
        self.assertIsNone(notify.await_args.kwargs["shop_id"])

    async def test_shop_payment_reject_goes_through_the_shops_own_bot(self) -> None:
        notify = await self._reject(
            SimpleNamespace(id=6, user_id=10, order_id=9, is_wallet_topup=False), MagicMock(), SimpleNamespace(reseller_id=42)
        )
        self.assertIsNone(notify.await_args.kwargs["bot"])
        self.assertEqual(notify.await_args.kwargs["shop_id"], 42)

    async def test_bulk_reseller_apps_notifies_each_applicant_through_one_bot(self) -> None:
        app_ok = SimpleNamespace(id=1, user_id=11, status="awaiting_approval")
        app_no = SimpleNamespace(id=2, user_id=12, status="awaiting_approval")
        app_done = SimpleNamespace(id=3, user_id=13, status="approved")
        session = MagicMock()
        bot = MagicMock()
        bot.session = MagicMock(close=AsyncMock())

        with (
            patch("app.services.resellers.get_application", AsyncMock(side_effect=[app_ok, app_done, app_no])),
            patch("app.services.resellers.get_reseller_panel_base_url", AsyncMock(return_value="https://p.test")),
            patch("app.services.resellers.approve_application", AsyncMock(return_value={"plan_name": "x"})),
            patch("app.services.resellers.reject_application", AsyncMock()),
            patch.object(table_bulk_ext, "open_platform_notify_bot", MagicMock(return_value=bot)) as opener,
            patch.object(table_bulk_ext, "tell_applicant_approved", AsyncMock(return_value=True)) as approved,
            patch.object(table_bulk_ext, "tell_applicant_rejected", AsyncMock(return_value=True)) as rejected,
            patch.object(table_bulk_ext, "remove_review_cards", AsyncMock(return_value=set())) as removed,
        ):
            ok1, fail1 = await table_bulk_ext.bulk_reseller_app_action(session, {}, [1, 3], "approve")
            ok2, fail2 = await table_bulk_ext.bulk_reseller_app_action(session, {}, [2], "reject")

        self.assertEqual((ok1, fail1), (1, 1))
        self.assertEqual((ok2, fail2), (1, 0))
        self.assertEqual(approved.await_args.args[1], 11)
        self.assertIs(approved.await_args.kwargs["bot"], bot)
        self.assertEqual(rejected.await_args.args[1], 12)
        self.assertEqual([call.args[1] for call in removed.await_args_list], [1, 2])
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(bot.session.close.await_count, 2)


if __name__ == "__main__":
    unittest.main()
