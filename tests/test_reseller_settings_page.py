"""«تنظیمات نمایندگی» is the owner's one place for what is set for representatives, and old addresses lead to it."""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import select

from app.db.models import Setting
from app.services.representative_settings import SECTIONS
from app.services.users import TAB_SETTING_GROUPS, keys_for_tab
from tests.test_panel_search import OWNER, RESELLER, hrefs
from tests.test_reseller_apply_switch import SettingsHarness
from tests.test_update_owner_only import OWNER_SESSION

PATH = "/resellers/settings"
FIELDS = {
    "request": ("show_reseller_apply", "s_terms_buy_reseller_text", "s_shop_username_prefix"),
    "plans": ("s_reseller_plan_change", "s_reseller_next_plan", "s_reseller_end_warn_days", "s_capacity_warn_pct"),
    "payg": ("s_billing_enabled", "s_billing_warn_hours", "s_credit_due_days"),
    "shops": ("miniapp_shops_enabled", "reseller_panel_base_url", "reseller_pg_panel_base_url"),
}


class ResellerSettingsPageTests(SettingsHarness):
    async def test_the_list_opens_every_section_and_each_holds_its_fields(self) -> None:
        listing = (await self.request(OWNER_SESSION, "GET", PATH)).text
        self.assertEqual({section.key for section in SECTIONS}, set(FIELDS))
        for section in SECTIONS:
            with self.subTest(section=section.key):
                self.assertIn(f'href="{section.href}"', listing)
                page = await self.request(OWNER_SESSION, "GET", section.href)
                self.assertEqual(page.status_code, 200)
                for name in FIELDS[section.key]:
                    self.assertIn(f'name="{name}"', page.text)

    async def test_a_representative_cannot_open_it(self) -> None:
        for who in ({"role": "reseller", "bot_user_id": 7, "username": "shop7"}, {"role": "admin", "username": "x"}):
            for path in (PATH, *(section.href for section in SECTIONS)):
                with self.subTest(who=who, path=path):
                    self.assertNotEqual((await self.request(who, "GET", path)).status_code, 200)

    async def test_the_old_addresses_lead_to_the_new_place(self) -> None:
        for old in ("/settings?tab=billing", "/finance?tab=orders&settings=billing"):
            with self.subTest(old=old):
                reply = await self.request(OWNER_SESSION, "GET", old)
                self.assertEqual(reply.headers["location"], f"{PATH}?section=payg")

    async def test_a_save_changes_its_own_section_only_and_returns_to_it(self) -> None:
        async with self.Session() as session:
            session.add_all([Setting(key="capacity_warn_pct", value="70"), Setting(key="billing_warn_hours", value="48")])
            await session.commit()
        reply = await self.request(
            OWNER_SESSION, "POST", f"/settings?tab=reseller_plans&next={PATH}%3Fsection%3Dplans", {"s_capacity_warn_pct": "90"},
        )
        self.assertEqual(reply.headers["location"], f"{PATH}?section=plans&saved=1")
        async with self.Session() as session:
            rows = dict((await session.execute(select(Setting.key, Setting.value))).tuples().all())
        self.assertEqual((rows["capacity_warn_pct"], rows["billing_warn_hours"]), ("90", "48"))

    def test_nothing_of_it_is_left_on_another_page(self) -> None:
        own = {section.tab for section in SECTIONS if section.tab}
        moved = set().union(*(keys_for_tab(tab) for tab in own))
        for tab in TAB_SETTING_GROUPS:
            if tab not in own:
                self.assertFalse(moved & keys_for_tab(tab), tab)

    def test_the_search_finds_a_moved_setting_for_the_owner_only(self) -> None:
        for query, section in (("پیشوند نام نماینده", "request"), ("پر شدن ظرفیت", "plans"), ("مهلت", "payg")):
            with self.subTest(query=query):
                self.assertTrue(any(href.startswith(f"{PATH}?section={section}") for href in hrefs(OWNER, query)))
                self.assertFalse(any(href.startswith(PATH) for href in hrefs(RESELLER, query)))

    async def test_the_shops_switch_refreshes_shop_bots_only_on_change(self) -> None:
        with patch("app.api.reseller_settings_pages.schedule_shop_menu_sync") as sync:
            for data, calls, value in (({"miniapp_shops_enabled": "1"}, 1, "1"), ({"miniapp_shops_enabled": "1"}, 1, "1"), ({}, 2, "0")):
                await self.request(OWNER_SESSION, "POST", f"{PATH}/miniapps", data)
                self.assertEqual(sync.call_count, calls)
                self.assertEqual(await self.stored("miniapp_shops_enabled"), value)
