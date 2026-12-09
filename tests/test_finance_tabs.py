"""The «مالی» tab strip offers the emergency desk, the reservation desk and trial users only to staff whose
route would open them, and marks the page it is on."""

from __future__ import annotations

import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.finance_tabs import FinanceTabAccess, finance_tab_access

TEMPLATES = Path(__file__).resolve().parents[1] / "app/web/templates"

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
         "org_status": "active", "web_owner": True, "username": "owner"}


def shop_staff(permissions: list[str], *, bot_user_id: int | None = 5) -> dict:
    return {"role": "reseller", "bot_user_id": bot_user_id, "permissions": permissions, "username": "shop"}


def _render(active: str, access: FinanceTabAccess) -> str:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
    source = '{% from "_finance_tabs.html" import finance_tabs %}{{ finance_tabs(active, access) }}'
    return env.from_string(source).render(active=active, access=access)


class FinanceTabAccessTests(unittest.TestCase):
    def test_platform_owner_gets_every_tab(self) -> None:
        access = finance_tab_access(OWNER)
        self.assertTrue(all((access.orders, access.payments, access.payg, access.emergency,
                             access.reservations, access.trial_users)))

    def test_each_desk_tab_needs_its_own_permission(self) -> None:
        cases = {
            "emergency_service": "emergency",
            "reservations": "reservations",
            "trial_users": "trial_users",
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
            shop_staff(["emergency_service", "reservations", "trial_users"], bot_user_id=None)
        )
        self.assertFalse(access.emergency or access.reservations or access.trial_users)

    def test_trial_users_manage_alone_does_not_open_the_list(self) -> None:
        self.assertFalse(finance_tab_access(shop_staff(["trial_users_manage"])).trial_users)


class FinanceTabStripTests(unittest.TestCase):
    def test_the_desk_pages_are_tabs_of_the_strip_and_the_open_one_is_marked(self) -> None:
        access = finance_tab_access(OWNER)
        for key, href in (("emergency", "/emergency"), ("reservations", "/reservations"),
                          ("trial_users", "/trial-users")):
            with self.subTest(tab=key):
                html = _render(key, access)
                self.assertIn('href="/finance?tab=orders"', html)
                self.assertIn(f'class="active" href="{href}" aria-current="page"', html)
                self.assertEqual(html.count('aria-current="page"'), 1)

    def test_a_shop_without_the_desk_permissions_sees_none_of_their_tabs(self) -> None:
        html = _render("orders", finance_tab_access(shop_staff(["orders", "payments"])))
        for href in ("/emergency", "/reservations", "/trial-users", "/finance/payg"):
            self.assertNotIn(f'href="{href}"', html)
        self.assertIn('class="active" href="/finance?tab=orders"', html)

    def test_a_desk_only_staff_member_sees_just_that_tab(self) -> None:
        html = _render("emergency", finance_tab_access(shop_staff(["emergency_service"])))
        self.assertIn('href="/emergency"', html)
        self.assertNotIn('href="/finance?tab=', html)


if __name__ == "__main__":
    unittest.main()
