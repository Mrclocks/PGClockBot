"""Where the shop overview, the payment settings and a representative's subscription are opened from."""

from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PgAdminSubscription, ResellerProfile
from app.services.billing import GB
from app.services.finance_tabs import PAYMENT_SETTINGS_HREF
from app.services.home_subscription import HomeSubscription, load_home_subscription
from app.services.nav_areas import settings_sections
from app.services.pg_overview import traffic_meter, users_meter
from tests.test_sidebar_pages import OWNER, SHOP, lit, nav_of
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness


def settings_rows(staff: dict) -> dict[str, str]:
    return {row.href: row.label for section in settings_sections(nav_of(staff, "/home").areas) for row in section.rows}


class PlacesTests(unittest.TestCase):
    def test_the_overview_belongs_to_finance_and_lights_the_report(self) -> None:
        for staff in (OWNER, SHOP):
            nav = nav_of(staff, "/dashboard")
            self.assertEqual([area.key for area in nav.areas if area.active], ["finance"])
            self.assertEqual(lit(nav), ["گزارش"])
            self.assertNotIn("/dashboard", settings_rows(staff))

    def test_without_finance_pages_the_overview_stays_in_settings(self) -> None:
        staff = {**SHOP, "permissions": ["dashboard", "tickets"]}
        self.assertEqual(settings_rows(staff)["/dashboard"], "نمای کلی فروشگاه")
        self.assertNotIn("finance", [area.key for area in nav_of(staff, "/home").areas])

    def test_settings_have_a_door_to_the_payment_settings_for_whoever_may_change_them(self) -> None:
        for staff in (OWNER, SHOP):
            self.assertEqual(settings_rows(staff)[PAYMENT_SETTINGS_HREF], "پرداخت و کارت بانکی")
        for missing in ("shop_settings", "orders,payments"):
            held = [key for key in SHOP["permissions"] if key not in missing.split(",")]
            self.assertNotIn(PAYMENT_SETTINGS_HREF, settings_rows({**SHOP, "permissions": held}), missing)


class PlacesPageTests(RoutesHarness):
    async def test_the_report_leads_to_the_overview_and_back(self) -> None:
        report = (await self.call(OWNER_SESSION, "GET", "/finance?tab=reports")).text
        self.assertRegex(report, r'<a class="hub-row" href="/dashboard">.*نمای کلی فروشگاه')
        overview = (await self.call(OWNER_SESSION, "GET", "/dashboard")).text
        self.assertRegex(overview, r'<a class="page-back"[^>]*href="/finance\?tab=reports"')

    async def test_the_settings_row_opens_the_payment_settings(self) -> None:
        page = await self.call(OWNER_SESSION, "GET", PAYMENT_SETTINGS_HREF)
        self.assertEqual(page.status_code, 200)
        self.assertIn("payment_cards", page.text)


class HomeSubscriptionTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session = AsyncSession(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.session.close)
        self.profile = (await self.session.scalars(select(ResellerProfile))).one()
        self.profile.pg_admin_username = "agent"

    async def line(self, staff: dict = SHOP_SESSION, *, days: float = 20, gb: int = 100, used: int | None = 30):
        now = datetime.now(timezone.utc)
        self.session.add(PgAdminSubscription(pg_username="agent", access_status="active", base_gb=gb, base_users=0,
                                             expires_at=now + timedelta(days=days)))
        await self.session.commit()
        limits = None if used is None else {"traffic": traffic_meter(used * GB, 0), "users": users_meter(3, 0)}
        return await load_home_subscription(self.session, staff, self.profile, limits)

    async def test_days_and_volume_left_of_the_package(self) -> None:
        line = await self.line()
        self.assertRegex(line.text, re.compile(r"^(۱۹|۲۰) روز · ۷۰.* مانده$"))
        self.assertEqual(line.tone, "ok")

    async def test_a_panel_that_does_not_answer_leaves_only_the_days(self) -> None:
        self.assertRegex((await self.line(used=None)).text, r"^\S+ روز$")

    async def test_an_ended_package_says_so(self) -> None:
        line = await self.line(days=-1)
        self.assertEqual((line.tone, line.text.split(" · ")[0]), ("err", "تمام شده"))

    async def test_staff_of_the_shop_and_a_pay_per_use_shop_have_no_line(self) -> None:
        self.assertIsNone(await self.line({**SHOP_SESSION, "role": "reseller_staff"}))
        self.profile.billing_mode = "payg"
        self.assertIsNone(await load_home_subscription(self.session, SHOP_SESSION, self.profile, None))

    async def test_the_home_page_shows_it(self) -> None:
        sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        shown = AsyncMock(return_value=HomeSubscription("warn", "رو به پایان", "۲ روز · ۷۰ گیگ مانده"))
        with patch("app.api.home_pages.SessionLocal", sessions), patch(
            "app.api.home_pages._shop_pg_state", AsyncMock(return_value=(None, {"ok": True}))
        ), patch("app.api.home_pages.load_home_subscription", shown):
            response = await self.call(SHOP_SESSION, "GET", "/home/body")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.text, r'href="/my-subscription">.*رو به پایان.*<span class="hub-value">۲ روز · ۷۰ گیگ مانده</span>'
        )
