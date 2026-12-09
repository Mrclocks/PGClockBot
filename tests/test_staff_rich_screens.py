"""The finance report and the admin and shop dashboards are shown as Telegram rich messages,
with the text screen as fallback."""

from __future__ import annotations

import unittest
from contextlib import ExitStack
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.methods import EditMessageText
from aiogram.types import InputRichMessage

from app.bot.handlers import admin, reseller
from app.services.formatting import format_number, format_toman
from app.services.numbers import to_fa_digits as fa
from app.services.staff_rich_screens import admin_dashboard_rich, finance_report_rich, shop_dashboard_rich

CURRENCY = "تومان"


def report(**extra: Any) -> dict[str, Any]:
    return {
        "period": "week",
        "period_label": "۷ روز",
        "generated_at": "1405/09/07 10:00",
        "active": {"revenue": 900_000, "delivered": 9, "orders": 12, "avg_order": 100_000, "new_users": 4},
        "ops": {"total_users": 120, "blocked_users": 2, "no_service_users": 30, "pending_receipts": 3,
                "open_tickets": 1, "delivery_failures": 0, "expiring_services": 5, "low_volume_services": 6},
        "payment_methods": [{"method": "card", "label": "<b>کارت</b>", "count": 7, "amount": 700_000, "share_pct": 78}],
        "periods": {
            "day": {"revenue": 100_000, "delivered": 1, "orders": 2, "new_users": 1},
            "week": {"revenue": 900_000, "delivered": 9, "orders": 12, "new_users": 4},
            "month": {"revenue": 3_000_000, "delivered": 30, "orders": 41, "new_users": 15},
        },
        **extra,
    }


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
    """Each table as rows of cells, each cell as its strings (an empty cell is [])."""
    return [
        [[texts(cell.get("text")) for cell in row] for row in block["cells"]]
        for block in dumped(rich)["blocks"]
        if block["type"] == "table"
    ]


class FinanceReportTests(unittest.TestCase):
    def test_sections_hold_the_same_numbers_as_the_text_report(self) -> None:
        rich = finance_report_rich(report(), currency=CURRENCY)
        found = texts(dumped(rich))
        self.assertIn("📈 گزارش مالی — ۷ روز", found)
        self.assertIn(fa(format_toman(900_000, CURRENCY)), found)
        self.assertIn("۱۲۰", found)
        self.assertTrue(dumped(rich)["is_rtl"])

    def test_sales_users_and_operations_share_one_table(self) -> None:
        sections = [b for b in dumped(finance_report_rich(report(), currency=CURRENCY))["blocks"] if b["type"] == "table"]
        self.assertEqual(len(sections), 3)  # the shared table, payment methods, period comparison
        self.assertEqual(sum(1 for row in sections[0]["cells"] if row[0].get("is_header")), 3)

    def test_footer_links_to_the_web_report_only_when_the_panel_address_is_known(self) -> None:
        linked = dumped(finance_report_rich(report(), currency=CURRENCY, panel_url="https://panel.example/"))
        footer = linked["blocks"][-1]
        self.assertEqual(footer["type"], "footer")
        link = next(part for part in footer["text"] if isinstance(part, dict))
        self.assertEqual(link["url"], "https://panel.example/finance?tab=reports")
        for missing in ("", "panel.example"):
            with self.subTest(panel_url=missing):
                blocks = dumped(finance_report_rich(report(), currency=CURRENCY, panel_url=missing))["blocks"]
                self.assertNotEqual(blocks[-1]["type"], "footer")

    def test_periods_are_compared_in_one_grid_with_a_blank_corner(self) -> None:
        grid = tables(finance_report_rich(report(), currency=CURRENCY))[-1]
        self.assertEqual(grid[0], [[], ["امروز"], ["۷ روز"], ["۳۰ روز"]])
        self.assertEqual(grid[2], [["فروش"], ["۱"], ["۹"], ["۳۰"]])

    def test_period_amounts_carry_the_currency_in_the_row_label_only(self) -> None:
        revenue = tables(finance_report_rich(report(), currency=CURRENCY))[-1][1]
        self.assertEqual(revenue[0], [f"درآمد ({CURRENCY})"])
        self.assertEqual(revenue[3], [fa(format_number(3_000_000))])

    def test_payment_methods_grid_keeps_hostile_labels_as_plain_text(self) -> None:
        methods = tables(finance_report_rich(report(), currency=CURRENCY))[-2]
        self.assertEqual(methods[0], [["روش"], ["تعداد"], ["مبلغ"], ["سهم"]])
        self.assertEqual(methods[1], [["<b>کارت</b>"], ["۷"], [fa(format_toman(700_000, CURRENCY))], ["۷۸٪"]])

    def test_no_payment_methods_means_no_methods_section(self) -> None:
        rich = finance_report_rich(report(payment_methods=[]), currency=CURRENCY)
        self.assertNotIn("💳 روش پرداخت (فروش موفق)", texts(dumped(rich)))

    def test_missing_or_broken_numbers_show_zero(self) -> None:
        rich = finance_report_rich(report(active={"revenue": "x"}, ops={}), currency=CURRENCY)
        self.assertIn(fa(format_toman(0, CURRENCY)), texts(dumped(rich)))

    def test_report_validates_as_a_bot_api_edit(self) -> None:
        EditMessageText(chat_id=1, message_id=2, rich_message=finance_report_rich(report(), currency=CURRENCY))


class DashboardTests(unittest.TestCase):
    def test_admin_dashboard_shows_every_count_and_the_version(self) -> None:
        summary = {"users": 10, "orders": 20, "pending_orders": 3, "pending": 4, "services": 50}
        rich = admin_dashboard_rich(summary, version="0.7.9")
        (table,) = tables(rich)
        self.assertEqual([row[1] for row in table], [["۱۰"], ["۲۰"], ["۳"], ["۴"], ["۵۰"]])
        self.assertIn("🔢 نسخه v0.7.9", texts(dumped(rich)))
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    def test_shop_dashboard_shows_its_counts(self) -> None:
        (table,) = tables(shop_dashboard_rich({"users": 1, "orders": 2, "pending": 3, "tickets": 4}))
        self.assertEqual([row[1] for row in table], [["۱"], ["۲"], ["۳"], ["۴"]])


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def run_admin(self, handler, data: str, **patches: Any) -> AsyncMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        with ExitStack() as stack:
            stack.enter_context(patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)))
            stack.enter_context(patch.object(admin, "_is_admin", return_value=True))
            stack.enter_context(patch.object(admin, "get_all_settings", AsyncMock(return_value={}), create=True))
            stack.enter_context(patch("app.services.users.get_all_settings", AsyncMock(return_value={})))
            stack.enter_context(patch.object(admin, "public_panel_base_url", return_value="https://panel.example"))
            edit = stack.enter_context(patch.object(admin, "safe_edit_text", new_callable=AsyncMock))
            for name, value in patches.items():
                stack.enter_context(patch.object(admin, name, value))
            await handler(callback, MagicMock(), MagicMock())
        return edit

    async def test_admin_dashboard_sends_rich_with_the_text_fallback(self) -> None:
        summary = {"users": 10, "orders": 20, "pending_orders": 3, "pending": 4, "services": 50}
        edit = await self.run_admin(admin.adm_dash, "adm:dash", bot_dashboard_summary=AsyncMock(return_value=summary))
        self.assertIn("داشبورد", edit.await_args.args[1])
        self.assertIsInstance(edit.await_args.kwargs["rich_message"], InputRichMessage)
        self.assertIsNotNone(edit.await_args.kwargs["reply_markup"])

    async def test_admin_report_sends_rich_with_the_text_fallback(self) -> None:
        with patch("app.services.finance_reports.build_finance_report", AsyncMock(return_value=report())):
            edit = await self.run_admin(admin.adm_reports, "adm:reports:week")
        self.assertIn("گزارش مالی", edit.await_args.args[1])
        self.assertIn(fa(format_toman(900_000, CURRENCY)), texts(dumped(edit.await_args.kwargs["rich_message"])))

    async def test_shop_screens_send_rich_with_the_text_fallback(self) -> None:
        callback = MagicMock(data="res:reports:day", answer=AsyncMock(), message=MagicMock())
        summary = {"users": 1, "orders": 2, "pending": 3, "tickets": 4}
        with (
            patch.object(reseller, "_actor", AsyncMock(return_value=(5, MagicMock()))),
            patch.object(reseller, "has_bot_perm", return_value=True),
            patch.object(reseller, "get_reseller_panel_base_url", AsyncMock(return_value="https://shop.example")),
            patch.object(reseller, "reseller_shop_summary", AsyncMock(return_value=summary)),
            patch("app.services.finance_reports.build_finance_report", AsyncMock(return_value=report())),
            patch.object(reseller, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await reseller.res_dash(callback, MagicMock(), MagicMock(), is_reseller_bot=True, reseller_owner_id=5)
            dash = edit.await_args
            await reseller.res_reports(callback, MagicMock(), MagicMock(), is_reseller_bot=True, reseller_owner_id=5)
            reports = edit.await_args
        self.assertIsInstance(dash.kwargs["rich_message"], InputRichMessage)
        self.assertIn("گزارش مالی", reports.args[1])
        self.assertIsInstance(reports.kwargs["rich_message"], InputRichMessage)


if __name__ == "__main__":
    unittest.main()
