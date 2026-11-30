"""The default daily report goes out as a Telegram rich message, with the text report as fallback."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendRichMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, Setting
from app.services.daily_report import DEFAULT_REPORT_TEMPLATE, render_daily_report_outbound
from app.services.daily_report_delivery import deliver_daily_reports
from app.services.replaceable_notices import DAILY_REPORT_KEY, send_replacing_report
from app.services.users import clear_settings_cache
from tests.postgres_support import scoped_async_engine

# 02:00 UTC on 10 Nov 2026 is 05:30 in Tehran: past the default 04:00 send hour.
RUN_AT = datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)
VALUES = {"users_new": "۳", "orders_new": "۹", "staff_summary": "• &lt;b&gt;Ali &amp; Co&lt;/b&gt;: 2 اقدام"}


def rich_of(kw: dict[str, Any]) -> InputRichMessage:
    rich = kw.get("rich_message")
    assert isinstance(rich, InputRichMessage), kw
    return rich


def texts(node: Any) -> list[str]:
    """Every plain string inside a rich message, in order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [s for item in node for s in texts(item)]
    if isinstance(node, dict):
        return [s for key, value in node.items() if key not in {"type", "align", "valign"} for s in texts(value)]
    return []


def dumped(rich: InputRichMessage) -> dict[str, Any]:
    return rich.model_dump(mode="json", exclude_none=True)


def bad_request() -> TelegramBadRequest:
    return TelegramBadRequest(method=MagicMock(), message="Bad Request: rich messages are not supported")


class RenderTests(unittest.TestCase):
    def test_default_template_gets_a_rich_layout_with_only_enabled_metrics(self) -> None:
        text, kw = render_daily_report_outbound(
            DEFAULT_REPORT_TEMPLATE, VALUES, enabled_keys=["users_new", "staff_summary"]
        )
        found = texts(dumped(rich_of(kw)))
        self.assertIn("کاربران جدید", found)
        self.assertIn("۳", found)
        self.assertNotIn("سفارش‌ها", found)
        self.assertNotIn("۹", found)
        self.assertIn("کاربران جدید: ۳", text)

    def test_rich_layout_is_right_to_left_with_a_table(self) -> None:
        _text, kw = render_daily_report_outbound(DEFAULT_REPORT_TEMPLATE, VALUES, enabled_keys=["users_new"])
        data = dumped(rich_of(kw))
        self.assertTrue(data["is_rtl"])
        self.assertIn("table", [block["type"] for block in data["blocks"]])

    def test_date_and_recipient_share_one_line_instead_of_a_row_each(self) -> None:
        values = {"admin_name": "علی", "period_label": "روزانه", "day": "۱۸", "month_name": "آبان", "year": "۱۴۰۵",
                  "date_from": "۱۴۰۵/۸/۱۸", "date_to": "۱۴۰۵/۸/۱۸"}
        _text, kw = render_daily_report_outbound(DEFAULT_REPORT_TEMPLATE, values, enabled_keys=list(values))
        blocks = dumped(rich_of(kw))["blocks"]
        self.assertEqual(texts(blocks[1]), ["👤 علی  ·  روزانه ۱۸ آبان ۱۴۰۵"])
        self.assertNotIn("table", [block["type"] for block in blocks])

    def test_with_every_date_part_off_the_subtitle_falls_back_to_the_date(self) -> None:
        values = {"date_from": "۱۴۰۵/۸/۱۸"}
        _text, kw = render_daily_report_outbound(DEFAULT_REPORT_TEMPLATE, values, enabled_keys=["date_from"])
        self.assertIn("۱۴۰۵/۸/۱۸", texts(dumped(rich_of(kw))))

    def test_staff_names_appear_as_plain_text_not_markup(self) -> None:
        _text, kw = render_daily_report_outbound(DEFAULT_REPORT_TEMPLATE, VALUES, enabled_keys=["staff_summary"])
        found = texts(dumped(rich_of(kw)))
        self.assertIn("<b>Ali & Co</b>", found)
        self.assertIn("۲ اقدام", found)
        self.assertFalse(any("&lt;" in s or "&amp;" in s for s in found))

    def test_sections_share_one_table_with_a_full_width_row_per_heading(self) -> None:
        values = {**VALUES, "pending": "4"}
        _text, kw = render_daily_report_outbound(
            DEFAULT_REPORT_TEMPLATE, values, enabled_keys=["users_new", "pending", "staff_summary"]
        )
        tables = [b for b in dumped(rich_of(kw))["blocks"] if b["type"] == "table"]
        self.assertEqual(len(tables), 1)
        headings = [row[0] for row in tables[0]["cells"] if row[0].get("is_header")]
        self.assertEqual([texts(cell["text"]) for cell in headings], [["📊 فعالیت روز گزارش"], ["🛠 عملیات باز"], ["👥 کارکنان"]])
        self.assertTrue(all(cell["colspan"] == 2 for cell in headings))

    def test_values_show_persian_digits_while_staff_names_keep_their_own(self) -> None:
        values = {"users_new": "12", "staff_summary": "• 84104: 3 اقدام"}
        _text, kw = render_daily_report_outbound(
            DEFAULT_REPORT_TEMPLATE, values, enabled_keys=["users_new", "staff_summary"]
        )
        found = texts(dumped(rich_of(kw)))
        self.assertIn("۱۲", found)
        self.assertIn("84104", found)
        self.assertIn("۳ اقدام", found)

    def test_a_day_without_staff_actions_says_so_in_the_table(self) -> None:
        _text, kw = render_daily_report_outbound(
            DEFAULT_REPORT_TEMPLATE, {"staff_summary": "—"}, enabled_keys=["staff_summary"]
        )
        self.assertIn("اقدامی ثبت نشده", texts(dumped(rich_of(kw))))

    def test_an_admin_template_keeps_its_own_text_layout(self) -> None:
        text, kw = render_daily_report_outbound("📊 {users_new}", VALUES, enabled_keys=["users_new"])
        self.assertEqual(text, "📊 ۳")
        self.assertNotIn("rich_message", kw)

    def test_an_empty_template_uses_the_rich_default(self) -> None:
        _text, kw = render_daily_report_outbound("", VALUES, enabled_keys=["users_new"])
        self.assertIn("rich_message", kw)


class SendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _text, kw = render_daily_report_outbound(DEFAULT_REPORT_TEMPLATE, VALUES, enabled_keys=["users_new"])
        self.rich = rich_of(kw)
        self.bot = MagicMock()
        self.bot.send_rich_message = AsyncMock(return_value=MagicMock())
        self.bot.send_message = AsyncMock(return_value=MagicMock())

    async def send(self, **kw: Any) -> int:
        with patch("app.services.replaceable_notices.replace_notices", AsyncMock()) as replace:
            count = await send_replacing_report(
                MagicMock(), self.bot, [5], "text report", replace_key=DAILY_REPORT_KEY,
                rich_message=self.rich, parse_mode="HTML", **kw,
            )
        self.replaced = replace.await_args.args[3]
        return count

    async def test_rich_report_is_sent_with_its_buttons_and_no_text_copy(self) -> None:
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📊", callback_data="adm:dash")]])
        self.assertEqual(await self.send(reply_markup=markup), 1)
        kwargs = self.bot.send_rich_message.await_args.kwargs
        self.assertIs(kwargs["rich_message"], self.rich)
        self.assertEqual(kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "nto:adm:dash")
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(len(self.replaced), 1)

    async def test_a_rejected_rich_report_falls_back_to_the_text_report(self) -> None:
        self.bot.send_rich_message.side_effect = bad_request()
        self.assertEqual(await self.send(), 1)
        self.assertEqual(self.bot.send_message.await_args.args, (5, "text report"))
        self.assertEqual(self.bot.send_message.await_args.kwargs["parse_mode"], "HTML")

    async def test_a_network_error_does_not_resend_the_report_as_text(self) -> None:
        self.bot.send_rich_message.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        self.assertEqual(await self.send(), 0)
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.replaced, [])


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(Setting(key="subordinate_report_enabled", value="0"))
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def deliver(self) -> MagicMock:
        bot = MagicMock(id=1)
        message = SimpleNamespace(chat=SimpleNamespace(id=501), message_id=7)
        bot.send_rich_message = AsyncMock(return_value=message)
        bot.send_message = AsyncMock(return_value=message)
        async with self.Session() as session:
            with patch("app.services.daily_report_delivery.get_settings", return_value=SimpleNamespace(admin_ids=[501])):
                await deliver_daily_reports(session, bot, now=RUN_AT)
        return bot

    async def test_platform_report_with_the_default_template_is_sent_rich_once_per_day(self) -> None:
        bot = await self.deliver()
        self.assertEqual(bot.send_rich_message.await_count, 1)
        bot.send_message.assert_not_awaited()
        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        SendRichMessage(chat_id=501, rich_message=rich)  # the payload validates as a Bot API request
        self.assertIn("کاربران جدید", texts(dumped(rich)))
        again = await self.deliver()
        again.send_rich_message.assert_not_awaited()
        async with self.Session() as session:
            last = await session.scalar(select(Setting.value).where(Setting.key == "admin_daily_report_last"))
        self.assertEqual(last, "2026-11-10")

    async def test_platform_report_with_an_admin_template_is_sent_as_text(self) -> None:
        async with self.Session() as session:
            session.add(Setting(key="admin_daily_report_template", value="📊 {users_new}"))
            await session.commit()
        clear_settings_cache()
        bot = await self.deliver()
        bot.send_rich_message.assert_not_awaited()
        self.assertEqual(bot.send_message.await_args.args, (501, "📊 0"))


if __name__ == "__main__":
    unittest.main()
