"""Staff cards as Telegram rich messages: the reseller's own service, the admin user card and the
PasarGuard user card. Each keeps its text card as the fallback."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import InlineKeyboardMarkup, InputRichMessage

from app.bot.handlers import admin, admin_pg_users
from app.services import reseller_service_card as rcard
from app.services.formatting import service_card
from app.services.staff_cards import StaffCustomerFacts, format_staff_customer_card

MARKUP = InlineKeyboardMarkup(inline_keyboard=[])


def dumped(rich: InputRichMessage) -> dict[str, Any]:
    return rich.model_dump(mode="json", exclude_none=True)


def texts(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [s for item in node for s in texts(item)]
    if isinstance(node, dict):
        return [s for key, value in node.items() if key not in {"type", "align", "valign"} for s in texts(value)]
    return []


def table_rows(rich: InputRichMessage) -> list[list[dict]]:
    (table,) = [b for b in dumped(rich)["blocks"] if b["type"] == "table"]
    return table["cells"]


def copy_button(value: str) -> dict:
    """A value the reader copies: a button labelled with the value that copies it."""
    return {"type": "button", "button": {"text": value, "copy_text": {"text": value}}}


def value_of(rich: InputRichMessage, label: str) -> dict:
    row = next(r for r in table_rows(rich) if len(r) == 2 and texts(r[0]["text"]) == [label])
    return row[1]["text"]


def profile() -> SimpleNamespace:
    return SimpleNamespace(pg_admin_username="mix_02", user_id=5, id=9, pg_role_id=None)


OVERVIEW = {
    "ready": True,
    "status_label": "فعال",
    "traffic": {"ratio_text": "10 از 100 گیگ", "has_limit": True, "remain_text": "90 گیگ"},
    "users": {"ratio_text": "3 از 50", "has_limit": False},
    "role_name": "نقش 2",
}


class ResellerCardTests(unittest.IsolatedAsyncioTestCase):
    async def load(self, overview: dict) -> rcard.ResellerServiceCard:
        plan = SimpleNamespace(name="پلن <50> گیگ", included_gb=0)
        with (
            patch.object(rcard, "load_reseller_plan", AsyncMock(return_value=plan)),
            patch.object(rcard, "build_reseller_pg_overview", AsyncMock(return_value=overview)),
            patch.object(rcard, "get_subscription", AsyncMock(return_value=None)),
            patch.object(rcard, "is_payg", return_value=False),
        ):
            return await rcard.load_reseller_service_card(MagicMock(), profile())

    async def test_text_card_copies_the_username_and_escapes_names(self) -> None:
        text = rcard.reseller_service_card_text(await self.load(OVERVIEW))
        self.assertIn("<code>mix_02</code>", text)
        self.assertIn("پلن &lt;50&gt; گیگ", text)
        self.assertIn("90 گیگ", text)

    async def test_rich_card_groups_rows_and_keeps_names_as_written(self) -> None:
        rich = rcard.reseller_service_card_rich(await self.load(OVERVIEW))
        headings = [texts(r[0]["text"]) for r in table_rows(rich) if r[0].get("is_header")]
        self.assertEqual(headings, [[rcard.ACCOUNT], [rcard.CAPACITY]])
        self.assertEqual(value_of(rich, "🛡 ادمین پاسارگارد"), copy_button("mix_02"))
        self.assertEqual(texts(value_of(rich, "💎 پلن")), ["پلن <50> گیگ"])
        self.assertEqual(texts(value_of(rich, "🎭 نقش")), ["نقش 2"])
        self.assertEqual(texts(value_of(rich, "📉 باقی‌مانده حجم")), ["۹۰ گیگ"])
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    async def test_a_panel_error_is_shown_as_written(self) -> None:
        card = await self.load({"ready": False, "error": "panel 503"})
        self.assertEqual(texts(value_of(rcard.reseller_service_card_rich(card), "⚠️ ظرفیت زنده")), ["panel 503"])

    async def test_my_service_screen_sends_rich_with_the_text_fallback(self) -> None:
        from app.bot.handlers import services

        card = await self.load(OVERVIEW)
        callback = MagicMock(answer=AsyncMock(), message=MagicMock())
        with (
            patch("app.services.reseller_access.load_reseller_my_service_profile", AsyncMock(return_value=profile())),
            patch("app.services.reseller_service_card.load_reseller_service_card", AsyncMock(return_value=card)),
            patch("app.services.reseller_capacity.load_reseller_plan", AsyncMock(return_value=None)),
            patch.object(services, "get_all_settings", AsyncMock(return_value={})),
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services.svc_reseller_view(callback, MagicMock(), MagicMock())
        self.assertIn("<code>mix_02</code>", edit.await_args.args[1])
        self.assertIsInstance(edit.await_args.kwargs["rich_message"], InputRichMessage)


def facts(**extra: Any) -> StaffCustomerFacts:
    values = dict(
        flags="🟢", display_name="<Ali>", telegram_id=123456, username="ali_99", wallet_text="‏5٬000 تومان",
        points_text="12", service_count=3, is_blocked=False, role="user", risk_tag="کم", alert_line="",
    )
    values.update(extra)
    return StaffCustomerFacts(**values)


class AdminUserCardTests(unittest.IsolatedAsyncioTestCase):
    def test_text_card_is_the_shared_customer_card(self) -> None:
        card = facts()
        self.assertEqual(
            card.text(),
            format_staff_customer_card(
                flags="🟢", display_name="<Ali>", telegram_id=123456, username="ali_99",
                wallet_text="‏5٬000 تومان", points_text="12", service_count=3, is_blocked=False,
                role="user", risk_tag="کم", alert_line="",
            ),
        )

    def test_rich_card_keeps_ids_copyable_and_shows_values_in_persian(self) -> None:
        rich = facts(alert_line="🔔 اعلان: انقضا 2 روز").rich(note="⚠️ حذف")
        self.assertEqual(texts(dumped(rich)["blocks"][0]), ["🟢 <Ali>"])
        self.assertEqual(value_of(rich, "🆔 آیدی تلگرام"), copy_button("123456"))
        self.assertEqual(value_of(rich, "👤 یوزرنیم"), copy_button("@ali_99"))
        self.assertEqual(texts(value_of(rich, "📦 سرویس‌ها")), ["۳"])
        self.assertIn("⚠️ حذف", texts(dumped(rich)))

    async def render(self, message: MagicMock, *, edit: bool) -> None:
        with (
            patch.object(admin, "_user_card_facts", AsyncMock(return_value=facts())),
            patch.object(admin, "_user_card_markup", AsyncMock(return_value=MARKUP)),
        ):
            await admin._render_user_card(message, MagicMock(), MagicMock(), edit=edit)

    def message(self) -> MagicMock:
        return MagicMock(edit_text=AsyncMock(), answer=AsyncMock(), answer_rich=AsyncMock())

    async def test_viewing_edits_the_card_into_the_rich_layout(self) -> None:
        msg = self.message()
        await self.render(msg, edit=True)
        self.assertIsInstance(msg.edit_text.await_args.kwargs["rich_message"], InputRichMessage)
        msg.answer_rich.assert_not_awaited()

    async def test_a_card_that_is_gone_is_sent_again_as_a_new_message(self) -> None:
        msg = self.message()
        gone = TelegramBadRequest(method=MagicMock(), message="Bad Request: message to edit not found")
        msg.edit_text.side_effect = [gone, gone]
        await self.render(msg, edit=True)
        self.assertIsInstance(msg.answer_rich.await_args.kwargs["rich_message"], InputRichMessage)

    async def test_a_refused_rich_edit_edits_the_text_card(self) -> None:
        msg = self.message()
        msg.edit_text.side_effect = [TelegramBadRequest(method=MagicMock(), message="Bad Request: no rich"), None]
        await self.render(msg, edit=True)
        self.assertIn("آیدی تلگرام", msg.edit_text.await_args.args[0])
        msg.answer_rich.assert_not_awaited()


PG_USER = {"id": 7, "username": "pg_user_1", "status": "active", "used_traffic": 0, "data_limit": 0, "expire": None}


class PasarGuardCardTests(unittest.IsolatedAsyncioTestCase):
    def test_action_result_titles_both_cards(self) -> None:
        text, rich = admin_pg_users.pg_user_card(PG_USER, notice="♻️ حجم ریست شد")
        self.assertEqual(text, "♻️ حجم ریست شد\n\n" + service_card(PG_USER))
        self.assertEqual(texts(dumped(rich)["blocks"][0]), ["♻️ حجم ریست شد"])
        self.assertIn("pg_user_1", texts(dumped(rich)))

    def test_a_card_with_a_panel_error_stays_text(self) -> None:
        _text, rich = admin_pg_users.pg_user_card({**PG_USER, "error_message": "x"})
        self.assertIsNone(rich)

    async def test_a_new_card_is_sent_rich(self) -> None:
        target = MagicMock(answer=AsyncMock(), answer_rich=AsyncMock())
        await admin_pg_users._show_user_card(target, 7, edit=False, user=PG_USER)
        self.assertEqual(
            texts(dumped(target.answer_rich.await_args.kwargs["rich_message"])["blocks"][0]),
            [admin_pg_users.PG_USER_CARD_TITLE],
        )
        target.answer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
