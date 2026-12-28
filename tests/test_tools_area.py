"""The «ابزار و پاکسازی» area: its list shows only the tools the viewer's own routes admit, every row opens,
the sidebar and the panel search follow the same rule, and an older phone-bar choice still finds the entry."""

from __future__ import annotations

import re

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ResellerProfile
from app.services.mobile_bar import parse_bar_order
from tests.nav_marks import assert_area_page_open
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

ROW_HREF = re.compile(r'<a class="hub-row" href="([^"]+)"')
OWNER_TOOLS = ["/service-cleanup", "/finance?tab=orders&amp;settings=cleanup", "/tools/health", "/tools/maintenance", "/settings?tab=backup",
               "/connection-status"]


class ToolsAreaHarness(RoutesHarness):
    async def get(self, session_payload: dict, path: str):
        cookie = f"session={self.signer.dumps(session_payload)}"
        return await self.client.get(path, headers={"cookie": cookie})

    async def grant_shop(self, *permissions: str) -> None:
        async with async_sessionmaker(self.engine)() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.user_id == 5)
                .values(web_permissions=",".join(permissions), bot_permissions=",".join(permissions))
            )
            await session.commit()

    async def rows(self, session_payload: dict) -> list[str]:
        response = await self.get(session_payload, "/tools")
        self.assertEqual(response.status_code, 200)
        return ROW_HREF.findall(response.text)


class ToolsListTests(ToolsAreaHarness):
    async def test_the_owner_sees_every_tool_grouped_and_each_row_opens(self) -> None:
        rows = await self.rows(OWNER_SESSION)
        self.assertEqual(rows, OWNER_TOOLS)
        for href in rows:
            with self.subTest(href=href):
                response = await self.get(OWNER_SESSION, href.replace("&amp;", "&"))
                self.assertEqual(response.status_code, 200)

    async def test_a_shop_sees_only_the_tools_its_permissions_open(self) -> None:
        await self.grant_shop("dashboard", "service_cleanup")
        self.assertEqual(await self.rows(SHOP_SESSION), ["/service-cleanup"])
        response = await self.get(SHOP_SESSION, "/service-cleanup")
        self.assertEqual(response.status_code, 200)

    async def test_a_shop_with_no_tool_is_refused_and_has_no_menu_entry(self) -> None:
        await self.grant_shop("dashboard", "orders")
        self.assertEqual((await self.get(SHOP_SESSION, "/tools")).status_code, 403)
        home = await self.get(SHOP_SESSION, "/dashboard")
        self.assertNotIn('href="/tools"', home.text)

    async def test_backup_and_order_cleanup_stay_hidden_from_a_shop_without_their_rights(self) -> None:
        await self.grant_shop("dashboard", "orders", "payments", "shop_settings", "service_cleanup")
        rows = await self.rows(SHOP_SESSION)
        self.assertNotIn("/settings?tab=backup", rows)
        self.assertNotIn("/finance?tab=orders&amp;settings=cleanup", rows)
        await self.grant_shop("dashboard", "orders", "payments", "shop_settings", "orders_purge")
        self.assertEqual(await self.rows(SHOP_SESSION), ["/finance?tab=orders&amp;settings=cleanup"])


class ToolsNavigationTests(ToolsAreaHarness):
    async def test_the_list_is_a_settings_row_and_settings_stays_lit_on_its_pages(self) -> None:
        self.assertIn('<a class="hub-row" href="/tools">', (await self.get(OWNER_SESSION, "/panel-settings")).text)
        for path in ("/tools", "/service-cleanup", "/tools/health", "/connection-status"):
            with self.subTest(path=path):
                page = (await self.get(OWNER_SESSION, path)).text
                assert_area_page_open(self, page, "/panel-settings", "/tools")

    async def test_a_tool_page_leads_back_to_the_list(self) -> None:
        page = await self.get(OWNER_SESSION, "/service-cleanup")
        self.assertIn('<a class="page-back" href="/tools" aria-label="بازگشت به ابزار و پاکسازی">', page.text)

    async def test_the_panel_search_finds_a_tool_under_its_area_only_for_viewers_who_may_open_it(self) -> None:
        found = (await self.get(OWNER_SESSION, "/panel-search?q=پاکسازی سرویس")).json()["results"]
        self.assertIn(("پاکسازی سرویس‌ها", "ابزار و پاکسازی", "/service-cleanup"), [(hit["label"], hit["where"], hit["href"]) for hit in found])
        await self.grant_shop("dashboard", "orders")
        found = (await self.get(SHOP_SESSION, "/panel-search?q=پاکسازی سرویس")).json()["results"]
        self.assertFalse([hit for hit in found if hit["href"] in ("/service-cleanup", "/tools")])

    async def test_the_trial_reset_belongs_to_the_trial_users(self) -> None:
        self.assertIn('<a class="hub-row" href="/tools/retrial">', (await self.get(OWNER_SESSION, "/trial-users")).text)
        page = (await self.get(OWNER_SESSION, "/tools/retrial")).text
        assert_area_page_open(self, page, "/store", "/trial-users")
        self.assertIn('<a class="page-back" href="/trial-users"', page)
        found = (await self.get(OWNER_SESSION, "/panel-search?q=ریست کاربران تست")).json()["results"]
        self.assertIn("/tools/retrial", [hit["href"] for hit in found])

    async def test_the_password_page_has_one_name_and_one_place(self) -> None:
        self.assertNotIn('<a class="hub-row" href="/security">', (await self.get(OWNER_SESSION, "/settings?tab=system")).text)
        page = (await self.get(OWNER_SESSION, "/security")).text
        assert_area_page_open(self, page, "/panel-settings", "/security")
        self.assertIn('<a class="page-back" href="/panel-settings"', page)
        found = (await self.get(OWNER_SESSION, "/panel-search?q=رمز و امنیت")).json()["results"]
        self.assertIn(("رمز و امنیت", "/security"), [(hit["label"], hit["href"]) for hit in found])

    async def test_representative_plan_pages_lead_to_the_representative_settings(self) -> None:
        for path, gear in (("/plans?tab=resellers", "/resellers/settings"), ("/plans", "/settings?tab=delivery"),
                           ("/finance/payg", "/resellers/settings?section=payg")):
            with self.subTest(path=path):
                page = (await self.get(OWNER_SESSION, path)).text
                self.assertRegex(page, rf'<a class="[^"]*page-settings[^"]*" href="{re.escape(gear)}"')

    def test_a_bar_saved_with_the_old_cleanup_entry_keeps_its_place(self) -> None:
        self.assertEqual(parse_bar_order("service_cleanup,home"), ("tools", "home"))
