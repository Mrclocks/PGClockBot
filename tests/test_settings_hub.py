"""Settings areas open on a list of their pages and show their place on each page (DESIGN_SYSTEM.md §6-2)."""

from __future__ import annotations

import re
import unittest


from app.services.nav_areas import settings_sections
from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_hub import (
    SYSTEM_DESCRIPTIONS,
    SYSTEM_ICONS,
    TAB_DESCRIPTIONS,
    TAB_ICONS,
    UPDATE_TAB,
    hub_sections,
    settings_place,
    system_hub_sections,
    system_settings_groups,
    with_version,
)
from app.services.settings_tab_groups import group_settings_tabs, tabs_with_message_variables
from app.services.users import PANEL_SETTINGS_TABS, SETTINGS_TABS
from tests.test_message_variables_entry import OWNER, SHOP_STAFF, _page
from tests.test_sidebar_pages import OWNER as NAV_OWNER, SHOP as NAV_SHOP, lit, nav_of

SHOP_WITHOUT_SETTINGS = {"role": "reseller", "permissions": [], "bot_user_id": 5}


def rows(sections) -> list[tuple[str, str]]:
    return [(row.label, row.href) for section in sections for row in section.rows]


class HubSectionTests(unittest.TestCase):
    def test_every_bot_settings_page_has_a_row_description_and_icon(self) -> None:
        groups = group_settings_tabs(tabs_with_message_variables(SETTINGS_TABS, OWNER), "welcome")
        sections = hub_sections(groups, "/settings", area_icon="bot")
        self.assertEqual([s.label for s in sections], [g.label for g in groups])
        for section in sections:
            for row in section.rows:
                with self.subTest(row=row.label):
                    self.assertTrue(row.description)
                    self.assertTrue(row.icon)
        hrefs = [href for _label, href in rows(sections)]
        self.assertIn("/settings?tab=identity", hrefs)
        self.assertIn("/message-variables", hrefs)

    def test_rows_follow_the_base_of_the_area(self) -> None:
        groups = group_settings_tabs(RESELLER_SETTINGS_TABS, "welcome")
        hrefs = [href for _label, href in rows(hub_sections(groups, "/shop-settings", area_icon="bot"))]
        self.assertTrue(all(h.startswith("/shop-settings?tab=") for h in hrefs))
        self.assertIn("/shop-settings?tab=bot", hrefs)

    def test_a_shop_without_the_variables_permission_gets_no_variables_row(self) -> None:
        groups = group_settings_tabs(tabs_with_message_variables(RESELLER_SETTINGS_TABS, SHOP_WITHOUT_SETTINGS), "welcome")
        self.assertNotIn("/message-variables", [h for _l, h in rows(hub_sections(groups, "/shop-settings", area_icon="bot"))])

    def test_the_owner_bot_settings_list_has_no_shop_only_page(self) -> None:
        groups = group_settings_tabs(SETTINGS_TABS, "welcome")
        self.assertNotIn("/settings?tab=bot", [h for _l, h in rows(hub_sections(groups, "/settings", area_icon="bot"))])

    def test_every_described_or_iconed_key_is_a_real_tab(self) -> None:
        keys = {k for k, _ in SETTINGS_TABS} | {k for k, _ in RESELLER_SETTINGS_TABS} | {"identity", "buttons", "delivery", "customer_services", "variables", "faq"}
        self.assertLessEqual(set(TAB_DESCRIPTIONS), keys)
        self.assertLessEqual(set(TAB_ICONS), keys)


class SettingsPlaceTests(unittest.TestCase):
    def test_a_section_of_a_merged_tab_is_placed_under_that_tab(self) -> None:
        place = settings_place(group_settings_tabs(SETTINGS_TABS, "appearance"), "appearance")
        self.assertEqual((place.group.label, place.tab.key), ("ظاهر ربات", "identity"))

    def test_an_unknown_tab_has_no_place(self) -> None:
        self.assertIsNone(settings_place(group_settings_tabs(SETTINGS_TABS, "welcome"), "nope"))


class SettingsPageTests(unittest.TestCase):
    def bot_page(self, query: bytes = b"", tab: str = "welcome") -> str:
        tabs = tabs_with_message_variables(SETTINGS_TABS, OWNER)
        return _page("settings.html", "/settings", OWNER, query=query, tabs=SETTINGS_TABS, tab=tab,
                     tab_nav=group_settings_tabs(tabs, tab), is_panel_settings=False)

    def test_bot_settings_without_a_tab_is_the_list(self) -> None:
        html = self.bot_page()
        self.assertIn('class="settings-hub', html)
        self.assertIn('href="/settings?tab=identity"', html)
        self.assertNotIn('class="settings-layout"', html)

    def test_a_bot_settings_page_shows_its_way_back_and_no_tab_rows(self) -> None:
        html = self.bot_page(b"tab=welcome")
        self.assertNotIn('class="settings-hub', html)
        self.assertIn('href="/settings" aria-label="بازگشت به تنظیمات ربات"', html)
        self.assertNotIn("تنظیمات ربات · ظاهر ربات", html)
        self.assertNotIn("settings-tabs-groups", html)
        self.assertNotIn("settings-subtabs", html)
        self.assertIn('class="section-tabs settings-tabs settings-sections"', html)

    def test_bot_settings_pages_have_no_telegram_preview(self) -> None:
        for tab in ("menu", "welcome", "messages", "buttons", "qr", "daily_report", "appearance"):
            html = self.bot_page(f"tab={tab}".encode(), tab=tab)
            self.assertIn('class="settings-layout"', html, tab)
            self.assertNotIn("پیش‌نمایش تلگرام", html, tab)
            self.assertNotIn("data-tg-preview", html, tab)
            self.assertNotIn("tg-preview", html, tab)

    def test_shop_settings_list_offers_only_the_shop_pages(self) -> None:
        tabs = tabs_with_message_variables(RESELLER_SETTINGS_TABS, SHOP_STAFF)
        html = _page("shop_settings.html", "/shop-settings", SHOP_STAFF, tabs=RESELLER_SETTINGS_TABS, tab="welcome",
                     tab_nav=group_settings_tabs(tabs, "welcome"), shop_mode=True, settings_base="/shop-settings")
        hub = html.split('class="settings-hub', 1)[1].split("</main>", 1)[0]
        self.assertIn('href="/shop-settings?tab=bot"', hub)
        self.assertNotIn('href="/settings?tab=', hub)

    def system_page(self, query: bytes, tab: str) -> str:
        return _page("settings.html", "/settings", OWNER, query=query, tabs=[], tab=tab, is_panel_settings=True, env_values={})

    def test_system_settings_list_offers_every_system_page_and_security(self) -> None:
        html = self.system_page(b"tab=system", "general")
        hub = html.split('class="settings-hub', 1)[1].split("</main>", 1)[0]
        for key, _label in PANEL_SETTINGS_TABS:
            check = self.assertNotIn if key == "update" else self.assertIn
            check(f'href="/settings?tab={key}"', hub)
        self.assertIn('href="/security"', hub)
        self.assertNotIn('class="settings-layout"', html)

    def test_a_system_page_leads_back_to_the_system_list(self) -> None:
        html = self.system_page(b"tab=backup", "backup")
        self.assertNotIn('class="settings-hub', html)
        self.assertIn('href="/settings?tab=system" aria-label="بازگشت به تنظیمات سیستم"', html)
        # Other system pages are reached from the desktop menu, never from the header above the page.
        head = re.sub(r'<nav class="settings-nav.*?</nav>', "", html, flags=re.S).split("settings-layout", 1)[0]
        self.assertNotIn('href="/settings?tab=general"', head)


class OwnRowsTests(unittest.TestCase):
    def sections(self, staff: dict) -> tuple:
        return settings_sections(nav_of(staff, "/panel-settings").areas, is_owner=staff is NAV_OWNER)

    def test_update_and_the_assistant_stand_on_the_settings_list_of_the_owner_only(self) -> None:
        groups = {section.label: [row.label for row in section.rows] for section in self.sections(NAV_OWNER)}
        self.assertEqual(groups["سرور و نگهداری"][:3], ["پاسارگارد", "آپدیت", "تنظیمات سیستم"])
        self.assertEqual((groups["پنل من"][0], groups["پنل من"][-1]), ("دستیار هوشمند", "رمز و امنیت"))
        links = [href for _label, href in rows(self.sections(NAV_SHOP))]
        self.assertFalse({"/settings?tab=update", "/settings/assistant"} & set(links))

    def test_the_open_page_is_the_lit_row(self) -> None:
        for path, tab, label in (("/settings", "update", "آپدیت"), ("/settings/assistant", "", "دستیار هوشمند"),
                                 ("/settings", "backup", "تنظیمات سیستم"), ("/security", "", "رمز و امنیت")):
            with self.subTest(path=path, tab=tab):
                self.assertEqual(lit(nav_of(NAV_OWNER, path, tab)), [label])

    def test_the_update_row_says_the_version_or_that_a_newer_one_is_out(self) -> None:
        def update_row(*, is_new: bool) -> tuple[str, bool]:
            dressed = with_version(self.sections(NAV_OWNER), "1.2.3", is_new=is_new)
            return next((row.value, row.is_new) for section in dressed for row in section.rows if row.href == UPDATE_TAB.href)

        self.assertEqual(update_row(is_new=False), ("1.2.3", False))
        self.assertEqual(update_row(is_new=True), ("نسخهٔ تازه", True))


class SystemSettingsListTests(unittest.TestCase):
    def test_rows_follow_the_system_tabs_then_proxy_and_security(self) -> None:
        hrefs = [href for _label, href in rows(system_hub_sections())]
        self.assertEqual(
            hrefs, [f"/settings?tab={key}" for key, _ in PANEL_SETTINGS_TABS if key != "update"] + ["/settings/proxy", "/security"]
        )
        for section in system_hub_sections():
            for row in section.rows:
                self.assertTrue(row.description and row.icon, row.label)

    def test_every_system_description_belongs_to_a_system_page(self) -> None:
        keys = {k for k, _ in PANEL_SETTINGS_TABS} | {"assistant", "proxy", "security"}
        self.assertLessEqual(set(SYSTEM_DESCRIPTIONS) | set(SYSTEM_ICONS), keys)

    def test_security_is_placed_in_the_system_area(self) -> None:
        place = settings_place(system_settings_groups("security"), "security")
        self.assertEqual(place.tab.href, "/security")

    def test_the_proxy_page_is_placed_in_the_system_area(self) -> None:
        self.assertIn("/settings/proxy", [row.href for section in system_hub_sections() for row in section.rows])

if __name__ == "__main__":
    unittest.main()
