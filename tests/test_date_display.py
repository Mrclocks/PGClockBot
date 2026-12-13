"""Dates show in the Jalali calendar until the Owner turns on the Gregorian switch."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.services import date_display
from app.services.date_display import (
    SHOW_GREGORIAN_KEY,
    browser_calendar,
    date_parts,
    format_date,
    format_long_date,
    format_month,
    set_gregorian_display,
)
from app.services.formatting import format_expire_short
from app.services.users import (
    DEFAULT_SETTINGS,
    PLATFORM_ONLY_SETTING_KEYS,
    clear_settings_cache,
    get_all_settings,
    keys_for_tab,
    set_setting,
    set_settings_bulk,
)
from app.services.web_numbers import WEB_NUMBER_FILTERS
from tests.postgres_support import add_shop_users, scoped_async_engine

MOMENT = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
SHOP_ID = 41


class _ResetsCalendar(unittest.TestCase):
    def setUp(self) -> None:
        set_gregorian_display(False)
        self.addCleanup(set_gregorian_display, False)


class CalendarSwitchTests(_ResetsCalendar):
    def test_switch_is_off_by_default(self) -> None:
        self.assertEqual(DEFAULT_SETTINGS[SHOW_GREGORIAN_KEY], "0")
        self.assertFalse(date_display.is_gregorian_display())

    def test_dates_are_jalali_when_switch_is_off(self) -> None:
        self.assertEqual(format_date(MOMENT), "1405/09/10")
        self.assertEqual(format_date(MOMENT, with_time=True), "1405/09/10 13:30")
        self.assertEqual(format_date(MOMENT, with_seconds=True), "1405/09/10 13:30:00")
        self.assertEqual(format_month(MOMENT), "1405/09")
        self.assertEqual(format_long_date(MOMENT), "10 آذر 1405")
        self.assertEqual(browser_calendar(), "persian")

    def test_dates_are_gregorian_in_tehran_time_when_switch_is_on(self) -> None:
        set_gregorian_display(True)
        late_utc = datetime(2026, 11, 30, 21, 0, tzinfo=timezone.utc)
        self.assertEqual(format_date(late_utc, with_time=True), "2026/12/01 00:30")
        self.assertEqual(format_month(MOMENT), "2026/12")
        self.assertEqual(format_long_date(MOMENT), "1 دسامبر 2026")
        self.assertEqual(date_parts(MOMENT)["date"], "2026/12/1")
        self.assertEqual(browser_calendar(), "gregory")

    def test_service_expiry_follows_switch(self) -> None:
        expire = datetime(2026, 3, 21, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(format_expire_short(expire), "1405/01/01 · منقضی")
        set_gregorian_display(True)
        self.assertEqual(format_expire_short(expire), "2026/03/21 · منقضی")

    def test_unrelated_settings_leave_switch_alone(self) -> None:
        set_gregorian_display(True)
        date_display.apply_date_display_setting({"shop_title": "x"})
        self.assertTrue(date_display.is_gregorian_display())


class WebDateFilterTests(_ResetsCalendar):
    def test_filters_accept_datetimes_and_iso_text_with_persian_digits(self) -> None:
        self.assertEqual(WEB_NUMBER_FILTERS["datetime"]("2026-12-01T10:00:00+00:00"), "۱۴۰۵/۰۹/۱۰ ۱۳:۳۰")
        self.assertEqual(WEB_NUMBER_FILTERS["date"](MOMENT), "۱۴۰۵/۰۹/۱۰")
        self.assertEqual(WEB_NUMBER_FILTERS["month"](MOMENT), "۱۴۰۵/۰۹")

    def test_filters_show_dash_for_empty_and_keep_non_dates(self) -> None:
        self.assertEqual(WEB_NUMBER_FILTERS["datetime"](None), "—")
        self.assertEqual(WEB_NUMBER_FILTERS["datetime"](""), "—")
        self.assertEqual(WEB_NUMBER_FILTERS["date"]("<b>x</b>"), "<b>x</b>")

    def test_filters_follow_switch(self) -> None:
        set_gregorian_display(True)
        self.assertEqual(WEB_NUMBER_FILTERS["date"](MOMENT), "۲۰۲۶/۱۲/۰۱")


class SwitchSettingTests(unittest.TestCase):
    def test_switch_is_an_owner_only_setting_on_the_welcome_tab(self) -> None:
        self.assertIn(SHOW_GREGORIAN_KEY, PLATFORM_ONLY_SETTING_KEYS)
        self.assertIn(SHOW_GREGORIAN_KEY, keys_for_tab("welcome"))


class SwitchPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_gregorian_display(False)
        self.addCleanup(set_gregorian_display, False)
        self.addCleanup(clear_settings_cache)
        clear_settings_cache()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP_ID)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_owner_save_turns_gregorian_on_and_off(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SHOW_GREGORIAN_KEY, "1")
            self.assertTrue(date_display.is_gregorian_display())
            await set_settings_bulk(session, {SHOW_GREGORIAN_KEY: "0"})
            self.assertFalse(date_display.is_gregorian_display())

    async def test_loading_platform_settings_restores_saved_switch(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SHOW_GREGORIAN_KEY, "1")
        set_gregorian_display(False)
        clear_settings_cache()
        async with self.Session() as session:
            await get_all_settings(session)
        self.assertTrue(date_display.is_gregorian_display())

    async def test_shop_value_never_changes_the_platform_calendar(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SHOW_GREGORIAN_KEY, "1", reseller_id=SHOP_ID)
            await set_settings_bulk(session, {SHOW_GREGORIAN_KEY: "1"}, reseller_id=SHOP_ID)
            await get_all_settings(session, reseller_id=SHOP_ID)
        self.assertFalse(date_display.is_gregorian_display())


if __name__ == "__main__":
    unittest.main()
