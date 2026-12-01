"""The sub-shop digest and the customer's wallet history are shown as Telegram rich messages,
with the text screen as fallback."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendRichMessage
from aiogram.types import InlineKeyboardMarkup, InputRichMessage

from app.bot import nav_inline
from app.bot.handlers import wallet as wallet_h
from app.services import daily_report_delivery as delivery
from app.services import subordinate_report as digest
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits as fa
from app.services.wallet import ActivityLine
from app.services.wallet_activity_view import activity_rich, activity_text

CURRENCY = "تومان"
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


def tables(rich: InputRichMessage) -> list[list[list[list[str]]]]:
    return [
        [[texts(cell.get("text")) for cell in row] for row in block["cells"]]
        for block in dumped(rich)["blocks"]
        if block["type"] == "table"
    ]


def shop_row(name: str, *, active: bool = True, revenue: int = 0, users_new: int = 0) -> digest.SubordinateStats:
    shop = digest.SubordinateShop(1, 1, 1, name, active)
    return digest.SubordinateStats(
        shop=shop, users_new=users_new, users_total=40, orders_new=3, orders_delivered=2,
        revenue_today=revenue, services_total=12, traffic_text="10 GB / 100 GB",
    )


class DigestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [shop_row("<b>الف</b>", revenue=100_000, users_new=2), shop_row("ب", active=False, revenue=50_000)]
        self.rich = digest.subordinate_report_rich(self.rows, title="گزارش نمایندگان")

    def test_activity_grid_has_a_row_per_shop_and_a_total(self) -> None:
        activity = tables(self.rich)[0]
        self.assertEqual(activity[0], [["نماینده"], ["کاربر جدید"], ["سفارش"], ["فروش"], ["مبلغ"]])
        self.assertEqual(activity[-1], [["جمع"], ["۲"], ["۶"], ["۴"], [fa(format_toman(150_000))]])

    def test_totals_grid_keeps_users_services_and_traffic(self) -> None:
        totals = tables(self.rich)[1]
        self.assertEqual(totals[1], [["<b>الف</b>"], ["۴۰"], ["۱۲"], ["۱۰ GB / ۱۰۰ GB"]])

    def test_inactive_shops_are_marked_and_names_stay_plain_text(self) -> None:
        names = [row[0] for row in tables(self.rich)[0][1:-1]]
        self.assertEqual(names, [["<b>الف</b>"], ["ب (غیرفعال)"]])

    def test_digest_validates_as_a_bot_api_send(self) -> None:
        SendRichMessage(chat_id=1, rich_message=self.rich)


class DigestDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_parent_digest_carries_both_the_text_and_the_rich_layout(self) -> None:
        parent = MagicMock()
        with (
            patch.object(digest, "list_direct_subordinate_shops", AsyncMock(return_value=[MagicMock()])),
            patch.object(digest, "collect_subordinate_stats", AsyncMock(return_value=[shop_row("الف")])),
            patch.object(digest, "is_owner_principal", return_value=True),
        ):
            built = await digest.build_subordinate_report_for_parent(MagicMock(), parent=parent)
        self.assertIn("گزارش نمایندگان", built.text)
        self.assertIsInstance(built.rich, InputRichMessage)

    async def test_owner_digest_is_sent_rich_with_the_text_fallback(self) -> None:
        built = digest.SubordinateDigest(text="📋 text", rich=digest.subordinate_report_rich([shop_row("الف")], title="t"))
        run = delivery.ReportRun(now=datetime.now(timezone.utc), day_key="2026-11-29")
        with (
            patch.object(delivery, "get_setting", AsyncMock(side_effect=["1", ""])),
            patch.object(delivery, "load_owner_parent", AsyncMock(return_value=MagicMock())),
            patch.object(delivery, "_subordinate_digest", AsyncMock(return_value=built)),
            patch.object(delivery, "get_settings", return_value=SimpleNamespace(admin_ids=[7])),
            patch.object(delivery, "set_setting", AsyncMock()),
            patch.object(delivery, "send_replacing_report", AsyncMock()) as send,
        ):
            await delivery._send_owner_subordinate_report(AsyncMock(), MagicMock(), run)
        self.assertEqual(send.await_args.args[3], "📋 text")
        self.assertIs(send.await_args.kwargs["rich_message"], built.rich)


def line(amount: int, reason: str, created_at: datetime | None) -> ActivityLine:
    return ActivityLine(amount=amount, reason=reason, created_at=created_at, sort_id=1)


class WalletActivityTests(unittest.TestCase):
    def test_text_escapes_reasons_and_signs_credits(self) -> None:
        text = activity_text([line(5000, "<b>x</b>", None)], currency=CURRENCY)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertIn("+" + format_toman(5000, CURRENCY), text)

    def test_rich_table_has_tehran_dates_signed_amounts_and_plain_reasons(self) -> None:
        rows = [
            line(-2000, "<b>خرید</b>", datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)),
            line(5000, "شارژ", datetime(2026, 11, 28, 20, 0)),  # stored naive: read as UTC
            line(1000, "هدیه", None),
        ]
        (grid,) = tables(activity_rich(rows, currency=CURRENCY))
        self.assertEqual(grid[0], [["تاریخ"], ["مبلغ"], ["شرح"]])
        self.assertEqual(grid[1], [["۲۰۲۶/۱۱/۲۸ ۲۳:۳۰"], [fa(format_toman(-2000, CURRENCY))], ["<b>خرید</b>"]])
        self.assertEqual(grid[2][0], ["۲۰۲۶/۱۱/۲۸ ۲۳:۳۰"])
        self.assertEqual(grid[3][0], ["—"])

    def test_reasons_and_shop_names_keep_their_own_digits(self) -> None:
        (grid,) = tables(activity_rich([line(5000, "سفارش 1205", None)], currency=CURRENCY))
        self.assertEqual(grid[1][2], ["سفارش 1205"])
        rich = digest.subordinate_report_rich([shop_row("shop24")], title="t")
        self.assertEqual(tables(rich)[0][1][0], ["shop24"])

    def test_no_activity_means_no_rich_layout(self) -> None:
        self.assertIsNone(activity_rich([], currency=CURRENCY))
        self.assertIn("تراکنشی ثبت نشده.", activity_text([], currency=CURRENCY))


class WalletHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_wallet_history_button_sends_rich_with_the_text_fallback(self) -> None:
        callback = MagicMock(answer=AsyncMock(), message=MagicMock())
        rows = [line(5000, "شارژ", None)]
        with (
            patch.object(wallet_h, "get_all_settings", AsyncMock(return_value={})),
            patch.object(wallet_h, "list_activity", AsyncMock(return_value=rows)),
            patch.object(wallet_h, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await wallet_h.wallet_tx(callback, MagicMock(), MagicMock(id=1))
        self.assertIn("شارژ", edit.await_args.args[1])
        self.assertIn("شارژ", texts(dumped(edit.await_args.kwargs["rich_message"])))


class PresentRichPanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.rich = activity_rich([line(5000, "شارژ", None)], currency=CURRENCY)

    def message(self, *, from_bot: bool) -> MagicMock:
        msg = MagicMock(from_user=SimpleNamespace(is_bot=from_bot))
        msg.edit_text = AsyncMock()
        msg.answer = AsyncMock(return_value=MagicMock())
        msg.answer_rich = AsyncMock(return_value=MagicMock())
        return msg

    async def present(self, msg: MagicMock) -> Any:
        with patch.object(nav_inline, "sweep_above", AsyncMock()), patch.object(nav_inline, "note_throwaway"):
            return await nav_inline.present_inline_only(msg, text="text panel", inline=MARKUP, rich_message=self.rich)

    async def test_a_bot_panel_is_edited_into_the_rich_layout(self) -> None:
        msg = self.message(from_bot=True)
        self.assertIs(await self.present(msg), msg)
        self.assertIs(msg.edit_text.await_args.kwargs["rich_message"], self.rich)
        msg.answer.assert_not_awaited()

    async def test_a_refused_rich_edit_edits_the_same_panel_as_text(self) -> None:
        msg = self.message(from_bot=True)
        msg.edit_text.side_effect = [TelegramBadRequest(method=MagicMock(), message="Bad Request: no rich"), None]
        self.assertIs(await self.present(msg), msg)
        self.assertEqual(msg.edit_text.await_args.args, ("text panel",))

    async def test_a_new_panel_is_sent_rich(self) -> None:
        msg = self.message(from_bot=False)
        await self.present(msg)
        self.assertIs(msg.answer_rich.await_args.kwargs["rich_message"], self.rich)
        msg.answer.assert_not_awaited()

    async def test_a_refused_rich_send_sends_the_text(self) -> None:
        msg = self.message(from_bot=False)
        msg.answer_rich.side_effect = TelegramBadRequest(method=MagicMock(), message="Bad Request: no rich")
        await self.present(msg)
        self.assertEqual(msg.answer.await_args.args, ("text panel",))

    async def test_a_send_that_may_have_arrived_is_not_repeated_as_text(self) -> None:
        msg = self.message(from_bot=False)
        msg.answer_rich.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        self.assertIsNone(await self.present(msg))
        msg.answer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
