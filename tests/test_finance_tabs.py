"""The «مالی» tab strip offers the emergency and reservation desks only to staff whose route would open them,
keeps the pages that wait for a decision under one tab, and marks the page it is on."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.finance_tabs import FinanceTabAccess, finance_tab_access, trial_users_shop_scope
from app.services.nav_work_counts import WorkCounts

TEMPLATES = Path(__file__).resolve().parents[1] / "app/web/templates"

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
         "org_status": "active", "web_owner": True, "username": "owner"}


def shop_staff(permissions: list[str], *, bot_user_id: int | None = 5) -> dict:
    return {"role": "reseller", "bot_user_id": bot_user_id, "permissions": permissions, "username": "shop"}


def _render(active: str, access: FinanceTabAccess, *, cancel_alert: bool = False) -> str:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
    source = '{% from "_finance_tabs.html" import finance_tabs %}{{ finance_tabs(active, access, cancel_alert) }}'
    return env.from_string(source).render(active=active, access=access, cancel_alert=cancel_alert)


def _tools(active: str, access: FinanceTabAccess) -> str:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
    source = '{% from "_finance_tabs.html" import waiting_tools %}{{ waiting_tools(active, access) }}'
    return env.from_string(source).render(active=active, access=access)


class FinanceTabAccessTests(unittest.TestCase):
    def test_platform_owner_gets_every_tab(self) -> None:
        access = finance_tab_access(OWNER)
        self.assertTrue(all((access.orders, access.payments, access.payg, access.emergency, access.reservations)))

    def test_each_desk_tab_needs_its_own_permission(self) -> None:
        cases = {
            "emergency_service": "emergency",
            "reservations": "reservations",
        }
        for permission, field in cases.items():
            with self.subTest(permission=permission):
                access = finance_tab_access(shop_staff(["orders", permission]))
                self.assertTrue(getattr(access, field))
                others = set(cases.values()) - {field}
                self.assertFalse(any(getattr(access, other) for other in others))
                self.assertFalse(access.payg)

    def test_staff_without_a_shop_get_no_desk_tab(self) -> None:
        access = finance_tab_access(
            shop_staff(["emergency_service", "reservations"], bot_user_id=None)
        )
        self.assertFalse(access.emergency or access.reservations)

    def test_trial_users_manage_alone_does_not_open_the_list(self) -> None:
        with self.assertRaises(PermissionError):
            trial_users_shop_scope(shop_staff(["trial_users_manage"]))


class WaitingHrefTests(unittest.TestCase):
    def test_the_number_never_opens_an_empty_list(self) -> None:
        access = finance_tab_access(OWNER)
        self.assertEqual(access.waiting_href(WorkCounts(waiting=2, delivery=5)), "/finance?tab=waiting")
        self.assertEqual(access.waiting_href(WorkCounts(delivery=17, emergency=1)), "/finance?tab=delivery")
        self.assertEqual(access.waiting_href(WorkCounts(emergency=1)), "/emergency")
        self.assertEqual(access.waiting_href(WorkCounts(tickets=3)), "/finance?tab=waiting")


class FinanceTabStripTests(unittest.TestCase):
    def test_the_desk_pages_belong_to_the_waiting_tab_and_its_menu_marks_the_open_one(self) -> None:
        access = finance_tab_access(OWNER)
        for key, href in (("emergency", "/emergency"), ("reservations", "/reservations")):
            with self.subTest(tab=key):
                strip = _render(key, access)
                self.assertRegex(strip, r'class="active" href="/finance\?tab=waiting" aria-current="page">\s*منتظر')
                self.assertEqual(strip.count('aria-current="page"'), 1)
                menu = _tools(key, access)
                self.assertRegex(menu, rf'<a[^>]*href="{href}"[^>]*aria-current="page"')
                self.assertEqual(menu.count("aria-current"), 1)

    def test_the_strip_has_four_tabs_and_waiting_work_comes_first(self) -> None:
        html = _render("orders", finance_tab_access(OWNER))
        self.assertEqual(re.findall(r">([^<>]+)</a>", html), ["منتظر", "سفارش‌ها", "پرداخت‌ها", "گزارش"])

    def test_a_waiting_cancellation_shows_on_the_tab_and_inside_it(self) -> None:
        access = finance_tab_access(OWNER)
        for active in ("orders", "delivery"):
            with self.subTest(active=active):
                self.assertEqual(_render(active, access, cancel_alert=True).count("nav-dot"), 1)

    def test_a_shop_without_the_desk_permissions_sees_none_of_their_tabs(self) -> None:
        html = _render("orders", finance_tab_access(shop_staff(["orders", "payments"])))
        for href in ("/emergency", "/reservations", "/finance/payg"):
            self.assertNotIn(f'href="{href}"', html)
        self.assertIn('class="active" href="/finance?tab=orders"', html)

    def test_a_desk_only_staff_member_sees_just_that_tab(self) -> None:
        html = _render("emergency", finance_tab_access(shop_staff(["emergency_service"])))
        self.assertIn('href="/emergency"', html)
        self.assertNotIn('href="/finance?tab=', html)


if __name__ == "__main__":
    unittest.main()
