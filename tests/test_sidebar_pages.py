"""The pages listed under each area of the desktop sidebar: which rows a person gets and which one is lit."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace

from app.api.app import templates
from app.services.finance_tabs import SETTINGS_VIEW
from app.services.marketing_nav import marketing_sections
from app.services.nav_areas import PanelNav, panel_nav
from app.services.nav_work_counts import WorkCounts
from app.services.tools_nav import tool_sections

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
         "org_status": "active", "web_owner": True, "username": "owner",
         "pg_permissions": ["pg_overview", "pg_users", "pg_groups", "pg_hosts"]}
SHOP = {"role": "reseller", "bot_user_id": 7, "permissions": ["dashboard", "orders", "payments", "plans", "tickets", "shop_settings"]}


def nav_of(staff: dict, path: str, tab: str = "", **identity) -> PanelNav:
    owner = staff["role"] == "admin"
    return panel_nav(staff, {"can_manage_representatives": owner, **identity}, is_owner=owner,
                     marketing_sections=marketing_sections(staff), tool_sections=tool_sections(staff), path=path, tab=tab)


def rows(nav: PanelNav, area: str) -> list[str]:
    return [page.label for page in nav.pages.get(area, ())]


def lit(nav: PanelNav) -> list[str]:
    return [page.label for pages in nav.pages.values() for page in pages if page.active]


class SidebarPagesTests(unittest.TestCase):
    def test_the_owner_sees_the_pages_of_every_area(self) -> None:
        nav = nav_of(OWNER, "/home")
        self.assertEqual(rows(nav, "customers"), ["کاربران", "نمایندگان", "پشتیبانی"])
        self.assertEqual(rows(nav, "finance"), ["منتظر", "سفارش‌ها", "پرداخت‌ها", "گزارش"])
        self.assertEqual(rows(nav, "store")[:4], ["پلن‌ها", "پلن نماینده", "حجم و زمان", "پیام گروهی"])
        self.assertIn("پاسارگارد", rows(nav, "settings"))
        self.assertNotIn("home", nav.pages)
        self.assertEqual(lit(nav), [])

    def test_the_open_page_is_the_only_lit_row(self) -> None:
        for path, tab, label in (
            ("/users", "", "کاربران"), ("/pg/users", "", "پاسارگارد"), ("/tickets", "", "پشتیبانی"),
            ("/finance", "", "منتظر"), ("/finance", "delivery", "منتظر"), ("/finance", "orders", "سفارش‌ها"),
            ("/finance/payg", "", "گزارش"), ("/emergency", "", "منتظر"),
            ("/plans", "", "پلن‌ها"), ("/plans", "packs", "حجم و زمان"), ("/resellers/plans/3", "", "پلن نماینده"),
            ("/gift-codes", "", "تخفیف‌ها"), ("/loyalty", "wheel", "باشگاه مشتریان"), ("/campaigns", "", "پیام گروهی"),
            ("/settings", "backup", "تنظیمات سیستم"), ("/settings", "messages", "تنظیمات ربات"),
            ("/security", "", "رمز و امنیت"), ("/pg/hosts", "", "پاسارگارد"), ("/pg/structure", "", "پاسارگارد"),
        ):
            with self.subTest(path=path, tab=tab):
                self.assertEqual(lit(nav_of(OWNER, path, tab)), [label])

    def test_a_finance_settings_page_is_none_of_the_finance_pages(self) -> None:
        self.assertEqual(lit(nav_of(OWNER, "/finance", SETTINGS_VIEW)), [])

    def test_the_deposits_and_the_trust_light_the_page_they_open_from(self) -> None:
        for path in ("/deposits", "/trust/3"):
            self.assertEqual(lit(nav_of(OWNER, path)), ["پرداخت‌ها"])
        self.assertEqual(lit(nav_of({**SHOP, "permissions": ["orders", "deposits"]}, "/deposits")), ["گزارش"])

    def test_a_shop_gets_only_the_pages_its_permissions_open(self) -> None:
        full = nav_of(SHOP, "/finance")
        self.assertNotIn("پلن نماینده", rows(full, "store"))
        self.assertNotIn("تنظیمات سیستم", rows(full, "settings"))
        orders_only = nav_of({**SHOP, "permissions": ["orders"]}, "/finance")
        self.assertEqual(rows(orders_only, "finance"), ["منتظر", "سفارش‌ها", "گزارش"])
        self.assertEqual(lit(orders_only), ["گزارش"])
        self.assertNotIn("store", orders_only.pages)

    def test_the_header_names_the_open_page_only_where_the_sidebar_lists_it(self) -> None:
        for path, tab, area, name in (
            ("/users", "", "customers", "کاربران"), ("/finance", "orders", "finance", "سفارش‌ها"),
            ("/emergency", "", "finance", "منتظر"), ("/plans", "packs", "store", "حجم و زمان"),
            ("/pg/users", "", "pg", ""), ("/finance", "orders", "customers", ""), ("/finance", SETTINGS_VIEW, "finance", ""),
        ):
            with self.subTest(path=path, area=area):
                self.assertEqual(nav_of(OWNER, path, tab).page_name(area), name)
        self.assertEqual(nav_of({**SHOP, "permissions": ["tickets"]}, "/tickets").page_name("customers"), "")

    def test_a_colleague_of_pasarguard_only_has_its_pages_in_the_sidebar(self) -> None:
        colleague = {"role": "reseller", "bot_user_id": 7, "shop_enabled": False, "permissions": [], "pg_permissions": OWNER["pg_permissions"]}
        nav = nav_of(colleague, "/pg/users")
        self.assertIn("کاربران", rows(nav, "pg"))
        self.assertEqual(nav.page_name("pg"), "کاربران")

    def test_the_waiting_row_leads_to_the_first_kind_with_open_work(self) -> None:
        nav = panel_nav(OWNER, {}, is_owner=True, path="/users", work=WorkCounts(cancellations=2))
        self.assertEqual(nav.pages["finance"][0].href, "/finance?tab=cancellations")

    def test_an_area_that_is_one_page_has_no_list(self) -> None:
        self.assertNotIn("customers", nav_of({**SHOP, "permissions": ["tickets"]}, "/tickets").pages)


class SidebarMarkupTests(unittest.TestCase):
    def render(self, path: str, tab: str = "") -> str:
        request = SimpleNamespace(query_params={"tab": tab}, url=SimpleNamespace(path=path), state=SimpleNamespace())
        html = templates.env.get_template("base.html").render(
            request=request, app_version="t", staff=OWNER, identity={"kind": "owner"}, is_owner=True,
            nav=nav_of(OWNER, path, tab))
        return html.split("data-side-nav>")[1].split("</nav>")[0]

    def test_only_the_open_area_starts_open_and_each_button_names_its_list(self) -> None:
        side = self.render("/finance", "orders")
        buttons = re.findall(r'<button type="button" class="area-toggle" aria-expanded="(\w+)" aria-controls="([\w-]+)"', side)
        self.assertEqual(dict((target, state) for state, target in buttons), {
            "area-pages-customers": "false", "area-pages-finance": "true",
            "area-pages-store": "false", "area-pages-settings": "false"})
        for state, target in buttons:
            box = re.search(rf'<div class="area-pages" id="{target}"[^>]*>', side).group(0)
            self.assertEqual(" hidden" in box, state == "false", target)

    def test_a_screen_reader_hears_one_current_page(self) -> None:
        side = self.render("/finance", "orders")
        self.assertEqual(re.findall(r'<a class="area-page[^"]*" href="([^"]+)" aria-current="page"', side), ["/finance?tab=orders"])
        self.assertEqual(side.count('aria-current="page"'), 1)


if __name__ == "__main__":
    unittest.main()
