"""Staff service lists stay inside Telegram's message length limit."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.services.bot_user_admin import ServiceSnapshot, snapshot_telegram_lines
from app.services.staff_cards import (
    STAFF_SERVICES_PAGE_SIZE,
    TELEGRAM_TEXT_LIMIT,
    format_services_list,
    format_services_list_header,
)

LINK = "https://sub.example-panel.com:2096/sub/Y2xrX3NhcwgNMTA3LDE3MzAwMDAwMDA.MTA3.joziaNayocXGLc"


def snapshot(service_id: int) -> ServiceSnapshot:
    service = SimpleNamespace(
        id=service_id, pg_username=f"clk_customer_{service_id}", plan=SimpleNamespace(name="30 گیگ یک ماهه")
    )
    return ServiceSnapshot(
        service=service,
        pg=None,
        status_fa="فعال",
        used_text="2.63 گیگ",
        limit_text="30 گیگ",
        volume_text="2.63 / 30 گیگ",
        remain_gb_text="27.4 گیگ",
        days_left=30,
        expire_text="2026/12/03",
        subscription_url=f"{LINK}{service_id}",
    )


def telegram_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class ServiceListLimitTests(unittest.TestCase):
    def test_a_long_list_is_cut_before_the_limit_and_counts_the_rest(self) -> None:
        entries = [snapshot_telegram_lines(snapshot(sid)) for sid in range(1, 31)]

        text = format_services_list(format_services_list_header(4), entries)

        self.assertLessEqual(telegram_length(text), TELEGRAM_TEXT_LIMIT)
        shown = sum(1 for entry in entries if entry in text)
        self.assertLess(shown, len(entries))
        self.assertIn(f"… و {len(entries) - shown} سرویس دیگر", text)

    def test_a_short_list_is_shown_whole_without_a_note(self) -> None:
        entries = [snapshot_telegram_lines(snapshot(sid), with_link=False) for sid in range(1, 4)]

        text = format_services_list(format_services_list_header(4), entries)

        for entry in entries:
            self.assertIn(entry, text)
        self.assertNotIn("سرویس دیگر", text)

    def test_fifteen_services_fit_once_links_are_left_to_the_service_screen(self) -> None:
        entries = [snapshot_telegram_lines(snapshot(sid), with_link=False) for sid in range(1, 16)]

        text = format_services_list(format_services_list_header(4), entries)

        self.assertLessEqual(telegram_length(text), TELEGRAM_TEXT_LIMIT)
        self.assertNotIn("سرویس دیگر", text)

    def test_list_entries_leave_out_the_subscription_link(self) -> None:
        snap = snapshot(7)

        self.assertIn(snap.subscription_url, snapshot_telegram_lines(snap))
        self.assertNotIn(snap.subscription_url, snapshot_telegram_lines(snap, with_link=False))
        self.assertIn("clk_customer_7", snapshot_telegram_lines(snap, with_link=False))


    def test_the_page_line_closes_the_list_and_counts_against_the_limit(self) -> None:
        entries = [snapshot_telegram_lines(snapshot(sid)) for sid in range(1, 31)]
        footer = "\n\nصفحه ۲ از ۴ · ۳۰ مورد"

        text = format_services_list(format_services_list_header(4), entries, footer=footer)

        self.assertLessEqual(telegram_length(text), TELEGRAM_TEXT_LIMIT)
        self.assertTrue(text.endswith(footer))

    def test_a_full_page_fits_one_message_with_its_page_line(self) -> None:
        entries = [
            snapshot_telegram_lines(snapshot(sid), with_link=False) for sid in range(1, STAFF_SERVICES_PAGE_SIZE + 1)
        ]

        text = format_services_list(format_services_list_header(4), entries, footer="\n\nصفحه ۱ از ۹")

        for entry in entries:
            self.assertIn(entry, text)
        self.assertNotIn("سرویس دیگر", text)


class ServiceListKeyboardTests(unittest.TestCase):
    def test_each_listed_service_gets_a_button_and_the_pager_comes_last_before_back(self) -> None:
        from aiogram.types import InlineKeyboardButton

        from app.bot import keyboards as kb
        from app.bot.handlers import reseller_customer_services as shop

        ids = list(range(1, STAFF_SERVICES_PAGE_SIZE + 1))
        pager = [InlineKeyboardButton(text="بعدی ▶️", callback_data="x:p:1")]
        for markup in (
            kb.admin_user_services_keyboard(4, ids, pager=pager),
            shop._services_keyboard(4, ids, pager=pager),
            shop._services_keyboard(4, ids, can_import=True, pager=pager),
        ):
            buttons = [b for row in markup.inline_keyboard for b in row]
            services = [b for b in buttons if b.text.startswith("سرویس #")]
            self.assertEqual(len(services), len(ids))
            datas = [b.callback_data for b in buttons]
            self.assertIn("x:p:1", datas)
            self.assertLess(datas.index("x:p:1"), len(datas) - 1, "back stays the last button")

    def test_a_single_page_has_no_pager_row(self) -> None:
        from app.bot import keyboards as kb

        markup = kb.admin_user_services_keyboard(4, [1, 2])
        datas = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertFalse(any(":p:" in (data or "") for data in datas))
