"""Staff report screens (funnel, staff log, shop account, group message card) as rich messages,
and the nav panel that shows a rich layout with its text as fallback."""

from __future__ import annotations

import unittest
from typing import Any
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import InputRichMessage

from app.bot import nav_inline
from app.bot.handlers import admin_pg_nodes, loyalty, reseller
from app.services.formatting import format_system_stats
from app.services.report_rich_screens import (
    BroadcastCard,
    broadcast_card_rich,
    funnel_rich,
    loyalty_overview_rich,
    pg_nodes_rich,
    pg_overview_rich,
    shop_stats_rich,
    staff_actions_rich,
)
from app.services.staff_audit import StaffActionView


def dumped(rich: InputRichMessage) -> dict[str, Any]:
    return rich.model_dump(mode="json", exclude_none=True)


def tables(rich: InputRichMessage) -> list[list[list[Any]]]:
    return [block["cells"] for block in dumped(rich)["blocks"] if block["type"] == "table"]


def cell_text(cell: dict[str, Any]) -> str:
    text = cell.get("text", "")
    return text if isinstance(text, str) else str(text.get("text", ""))


def view(**extra: Any) -> StaffActionView:
    fields: dict[str, Any] = {
        "id": 1, "when": "1405/09/19 10:00", "actor": "<owner>", "actor_kind": "مالک فروشگاه",
        "action": "شارژ کیف پول", "target": "کاربر #6", "amount": 50_000, "reason": "<b>gift</b>",
    }
    return StaffActionView(**{**fields, **extra})


class FunnelTests(unittest.TestCase):
    def test_each_step_shows_its_count_and_share_of_the_first(self) -> None:
        rich = funnel_rich([("باز کردن", 200), ("دیدن پلن", 50), ("تحویل", 10)], title="🧭", subtitle="۷ روز")
        (grid,) = tables(rich)
        self.assertEqual([cell_text(c) for c in grid[0]], ["مرحله", "تعداد", "سهم"])
        self.assertEqual([cell_text(c) for c in grid[2]], ["دیدن پلن", "۵۰", "۲۵٪"])
        self.assertEqual(cell_text(grid[1][2]), "—")
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    def test_no_opens_shows_no_share(self) -> None:
        (grid,) = tables(funnel_rich([("باز کردن", 0), ("تحویل", 0)], title="🧭", subtitle=""))
        self.assertEqual(cell_text(grid[2][2]), "—")


class StaffLogTests(unittest.TestCase):
    def test_staff_text_stays_plain_and_every_field_is_shown(self) -> None:
        rich = staff_actions_rich([view(), view(id=2, amount=None, reason="")])
        found = str(dumped(rich))
        self.assertIn("<owner>", found)
        self.assertIn("<b>gift</b>", found)
        self.assertIn("1405/09/19 10:00 — شارژ کیف پول", found)
        self.assertEqual(found.count("دلیل"), 1)
        self.assertEqual(found.count("مبلغ"), 1)
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    def test_a_long_reason_is_cut(self) -> None:
        self.assertNotIn("x" * 121, str(dumped(staff_actions_rich([view(reason="x" * 500)]))))

    def test_an_empty_log_says_so(self) -> None:
        self.assertIn("هنوز اقدامی ثبت نشده است.", str(dumped(staff_actions_rich([]))))


class ShopStatsTests(unittest.TestCase):
    def test_account_names_get_copy_buttons_and_missing_ones_a_dash(self) -> None:
        rich = shop_stats_rich(approves_receipts=True, web_username="shop1", bot_username="", panel_admin="pg_1")
        found = str(dumped(rich))
        self.assertIn("بله", found)
        self.assertIn("copy_text", found)
        self.assertIn("pg_1", found)
        self.assertNotIn("'@'", found)
        self.assertIn("—", found)
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)


class BroadcastCardTests(unittest.TestCase):
    def test_counts_and_the_message_text_as_plain_text(self) -> None:
        card = BroadcastCard(
            log_id=7, status="در حال ارسال", audience="<همه>", ok_count=4, fail_count=1,
            review_count=0, total=10, text="<b>hello</b>",
        )
        rich = broadcast_card_rich(card)
        found = str(dumped(rich))
        self.assertIn("<b>hello</b>", found)
        self.assertIn("<همه>", found)
        self.assertIn("۱۰", found)
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)


class PasarGuardTests(unittest.TestCase):
    def test_the_overview_shows_the_same_rows_as_the_text_with_panel_text_plain(self) -> None:
        stats = {"version": "<b>1.0</b>", "total_user": 12, "mem_used": 2048, "nested": {"a": 1}}
        rich = pg_overview_rich(stats)
        (table,) = tables(rich)
        self.assertEqual(len(table), 3)
        self.assertEqual(format_system_stats(stats).count("•"), 3)
        self.assertIn("<b>1.0</b>", str(dumped(rich)))
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)

    def test_no_stats_says_so(self) -> None:
        self.assertIn("آماری نیست.", str(dumped(pg_overview_rich({}))))

    def test_nodes_show_name_status_and_address(self) -> None:
        nodes = [{"id": 3, "name": "<de>", "status": "connected", "address": "1.2.3.4", "port": 62050}, "junk"]
        (grid,) = tables(pg_nodes_rich(nodes))
        self.assertEqual([cell_text(c) for c in grid[1]], ["#3 <de>", "متصل", "1.2.3.4:62050"])
        self.assertEqual(len(grid), 2)
        self.assertIn("نودی یافت نشد.", str(dumped(pg_nodes_rich([]))))


class LoyaltyOverviewTests(unittest.TestCase):
    def test_every_metric_is_a_row_and_broken_values_show_zero(self) -> None:
        rich = loyalty_overview_rich({"total_referrals": 1200, "points_issued": "x"}, enabled=False)
        (table,) = tables(rich)
        self.assertEqual(len(table), 7)
        self.assertEqual(cell_text(table[0][1]), "غیرفعال")
        self.assertEqual(cell_text(table[1][1]), "۱٬۲۰۰")
        self.assertEqual(cell_text(table[3][1]), "۰")
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)


class LoyaltyOverviewHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_overview_passes_the_rich_layout_with_the_text(self) -> None:
        with patch.object(loyalty, "resolve_loyalty_manage_scope", AsyncMock(return_value=(5, False))), \
                patch.object(loyalty, "ensure_loyalty_defaults", AsyncMock()), \
                patch.object(loyalty, "overview_metrics", AsyncMock(return_value={"total_referrals": 3})), \
                patch.object(loyalty, "loyalty_enabled", AsyncMock(return_value=True)), \
                patch.object(loyalty, "_staff_loyalty_answer", AsyncMock()) as answer:
            await loyalty.open_admin_loyalty_overview(MagicMock(), MagicMock(), MagicMock())
        self.assertIn("نمای کلی باشگاه", answer.await_args.args[3])
        self.assertIn("۳", str(dumped(answer.await_args.kwargs["rich_message"])))


class NodesHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_node_list_is_rich_with_the_text_fallback(self) -> None:
        nodes = [{"id": 3, "name": "de", "status": "connected", "address": "1.2.3.4"}]
        callback = MagicMock(message=MagicMock())
        with patch("app.services.bot_pg_object_authz.list_scoped_pg_objects", AsyncMock(return_value=nodes)), \
                patch.object(admin_pg_nodes, "safe_edit_text", AsyncMock()) as edit:
            await admin_pg_nodes._render_nodes_list(callback, MagicMock())
        self.assertIn("<b>de</b>", edit.await_args.args[1])
        self.assertIn("1.2.3.4", str(dumped(edit.await_args.kwargs["rich_message"])))


class ShopStatsHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_stats_screen_is_rich_with_the_text_fallback(self) -> None:
        profile = SimpleNamespace(
            web_username="shop1", bot_username="shop_bot", pg_admin_username="pg_1", bot_permissions=None,
        )
        callback = MagicMock(data="res:stats", answer=AsyncMock(), message=MagicMock())
        with patch.object(reseller, "_actor", AsyncMock(return_value=(5, profile))), \
                patch.object(reseller, "has_bot_perm", return_value=True), \
                patch.object(reseller, "safe_edit_text", AsyncMock()) as edit:
            await reseller.res_stats(callback, MagicMock(), MagicMock())
        self.assertIn("shop_bot", edit.await_args.args[1])
        self.assertIn("@shop_bot", str(dumped(edit.await_args.kwargs["rich_message"])))


def bot_message() -> MagicMock:
    message = MagicMock()
    message.from_user = MagicMock(is_bot=True)
    message.edit_text = AsyncMock()
    message.answer = AsyncMock()
    message.answer_rich = AsyncMock()
    return message


def refused() -> TelegramBadRequest:
    return TelegramBadRequest(method=MagicMock(), message="Bad Request: rich messages are not supported")


class NavPanelRichTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.rich = funnel_rich([("باز کردن", 1)], title="🧭", subtitle="")

    async def test_a_bot_panel_is_edited_into_the_rich_layout(self) -> None:
        message = bot_message()
        await nav_inline.present_nav_panel(message, text="<b>t</b>", inline=None, rich_message=self.rich)
        message.edit_text.assert_awaited_once()
        self.assertIs(message.edit_text.await_args.kwargs["rich_message"], self.rich)

    async def test_a_refused_rich_edit_shows_the_text_in_the_same_message(self) -> None:
        message = bot_message()
        message.edit_text.side_effect = [refused(), None]
        await nav_inline.present_nav_panel(message, text="<b>t</b>", inline=None, rich_message=self.rich)
        self.assertEqual(message.edit_text.await_args.args, ("<b>t</b>",))
        message.answer.assert_not_awaited()
        message.answer_rich.assert_not_awaited()

    async def test_a_typed_open_sends_the_rich_layout_once(self) -> None:
        message = bot_message()
        message.from_user = MagicMock(is_bot=False)
        await nav_inline.present_nav_panel(message, text="<b>t</b>", inline=None, rich_message=self.rich)
        message.answer_rich.assert_awaited_once()
        message.answer.assert_not_awaited()

    async def test_a_refused_rich_send_falls_back_to_the_text(self) -> None:
        message = bot_message()
        message.from_user = MagicMock(is_bot=False)
        message.answer_rich.side_effect = refused()
        await nav_inline.present_nav_panel(message, text="<b>t</b>", inline=None, rich_message=self.rich)
        message.answer.assert_awaited_once()

    async def test_the_tracked_panel_tries_rich_then_text(self) -> None:
        bot = MagicMock(edit_message_text=AsyncMock(side_effect=[refused(), None]))
        message = MagicMock(bot=bot)
        panel = nav_inline._TrackedPanel(chat_id=1, message_id=2)
        edited = await nav_inline._edit_tracked_panel(message, panel, "<b>t</b>", None, self.rich, {})
        self.assertTrue(edited)
        first, second = bot.edit_message_text.await_args_list
        self.assertIs(first.kwargs["rich_message"], self.rich)
        self.assertEqual(second.kwargs["text"], "<b>t</b>")

    async def test_without_rich_the_tracked_panel_edits_the_text_only(self) -> None:
        bot = MagicMock(edit_message_text=AsyncMock())
        panel = nav_inline._TrackedPanel(chat_id=1, message_id=2)
        await nav_inline._edit_tracked_panel(MagicMock(bot=bot), panel, "t", None, None, {})
        bot.edit_message_text.assert_awaited_once()
        self.assertNotIn("rich_message", bot.edit_message_text.await_args.kwargs)


if __name__ == "__main__":
    unittest.main()
