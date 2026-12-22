"""The marketing area opens on a list of exactly the sections a role may open (DESIGN_SYSTEM.md §6-2)."""

from __future__ import annotations

import re
import unittest


import httpx
from fastapi import FastAPI, HTTPException

from app.api.marketing_pages import register_marketing_pages
from app.services.marketing_nav import (
    SECTION_DESCRIPTIONS,
    SECTION_ICONS,
    marketing_area_nav,
    marketing_hub_sections,
    marketing_sections,
)
from app.services.panel_nav import MARKETING_LIST_HREF, build_sidebar, viewer_from_context
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None}
SHOP_DISCOUNTS_ONLY = {"role": "reseller", "permissions": ["catalog_discounts"], "bot_user_id": 5}
SHOP_NOTHING = {"role": "reseller", "permissions": [], "bot_user_id": 6}
# A page that is a tab of another page -> the list row it is reached from.
TABBED_PAGES = {
    "/discount-rules": "/catalog-discounts", "/random-discounts": "/catalog-discounts",
    "/gift-codes": "/catalog-discounts", "/referral-gifts": "/loyalty?tab=referral",
}


def hrefs(sections) -> list[str]:
    return [row.href for section in sections for row in section.rows]


class MarketingListServiceTests(unittest.TestCase):
    def test_owner_rows_are_the_owner_sections_with_description_and_icon(self) -> None:
        sections = marketing_sections(OWNER)
        hub = marketing_hub_sections(sections)
        # Group messages (with the campaigns merged into them) are a sidebar entry of their own, not a list row.
        # The invite gift and the other discount pages are tabs of «دعوت دوستان» and «تخفیف‌ها», one row each.
        elsewhere = {"/broadcast", "/shop-broadcast", "/campaigns", *TABBED_PAGES}
        listed = [s.href for s in sections if s.href not in elsewhere]
        self.assertEqual(sorted(hrefs(hub)), sorted(listed))
        for section in hub:
            for row in section.rows:
                self.assertTrue(row.description and row.icon, row.label)

    def test_a_shop_sees_only_what_its_permissions_open(self) -> None:
        self.assertEqual(hrefs(marketing_hub_sections(marketing_sections(SHOP_DISCOUNTS_ONLY))), ["/catalog-discounts"])
        self.assertEqual(marketing_hub_sections(marketing_sections(SHOP_NOTHING)), ())

    def test_every_description_and_icon_belongs_to_a_section(self) -> None:
        import app.services.marketing_nav as nav

        keys = {value.key for value in vars(nav).values() if isinstance(value, nav.MarketingSection)}
        keys |= {section.key for section in nav._CLUB_SECTIONS + nav._CLUB_REFERRAL_SECTION}
        self.assertEqual(set(SECTION_DESCRIPTIONS), keys)
        self.assertEqual(set(SECTION_ICONS), keys)

    def test_the_sidebar_entry_opens_the_list_and_stays_active_on_a_section(self) -> None:
        viewer = viewer_from_context(OWNER, {}, is_owner=True, marketing_sections=marketing_sections(OWNER))
        for path in (MARKETING_LIST_HREF, "/catalog-discounts"):
            items = {i.key: i for s in build_sidebar(viewer, path=path) for i in s.items}
            self.assertEqual(items["marketing"].href, MARKETING_LIST_HREF)
            self.assertTrue(items["marketing"].active, path)


class MarketingMenuServiceTests(unittest.TestCase):
    """On a desktop the marketing list is a menu beside every marketing page (DESIGN_SYSTEM.md §6-2)."""

    def test_the_menu_holds_the_list_rows_and_marks_the_open_page(self) -> None:
        sections = marketing_sections(OWNER)
        nav = marketing_area_nav(sections, "/cashback")
        self.assertEqual(hrefs(nav.sections), hrefs(marketing_hub_sections(sections)))
        self.assertEqual(nav.active_href, "/cashback")
        for page, row in TABBED_PAGES.items():
            self.assertEqual(marketing_area_nav(sections, page).active_href, row, page)

    def test_a_page_that_is_not_a_row_marks_nothing(self) -> None:
        # Campaigns open from the group-message page for the owner, so they are not a row of the list.
        self.assertEqual(marketing_area_nav(marketing_sections(OWNER), "/campaigns").active_href, "")

    def test_a_shop_menu_holds_only_its_own_sections(self) -> None:
        nav = marketing_area_nav(marketing_sections(SHOP_DISCOUNTS_ONLY), "/catalog-discounts")
        self.assertEqual(hrefs(nav.sections), ["/catalog-discounts"])


class MarketingListRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.api.app import render

        self.staff: dict | None = None

        async def require_staff() -> dict:
            if self.staff is None:
                raise HTTPException(status_code=401)
            return self.staff

        app = FastAPI()
        register_marketing_pages(app, render=render, require_staff=require_staff)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_owner_gets_the_grouped_list(self) -> None:
        self.staff = OWNER
        response = await self.client.get(MARKETING_LIST_HREF)
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="settings-hub', response.text)
        self.assertIn('href="/catalog-discounts"', response.text)
        self.assertIn('href="/broadcast"', response.text)

    async def test_the_list_opens_its_first_section_on_a_desktop(self) -> None:
        self.staff = OWNER
        html = (await self.client.get(MARKETING_LIST_HREF)).text
        first = hrefs(marketing_hub_sections(marketing_sections(OWNER)))[0]
        self.assertIn(f'data-settings-first="{first}"', html)
        self.assertNotIn('<nav class="settings-nav', html)

    async def test_a_shop_gets_only_its_own_sections(self) -> None:
        self.staff = SHOP_DISCOUNTS_ONLY
        hub = (await self.client.get(MARKETING_LIST_HREF)).text.split('class="settings-hub', 1)[1].split("</main>", 1)[0]
        self.assertIn('href="/catalog-discounts"', hub)
        for other in ("/broadcast", "/loyalty", "/gift-codes", "/cashback", "/funnel"):
            self.assertNotIn(f'href="{other}', hub)

    async def test_staff_without_any_section_is_refused(self) -> None:
        self.staff = SHOP_NOTHING
        self.assertEqual((await self.client.get(MARKETING_LIST_HREF)).status_code, 403)

    async def test_a_visitor_without_a_session_is_refused(self) -> None:
        self.staff = None
        self.assertEqual((await self.client.get(MARKETING_LIST_HREF)).status_code, 401)


class MarketingMenuPageTests(RoutesHarness):
    """Every marketing page carries the area's menu after its header, with its own row marked."""

    PAGES = (
        "/loyalty?tab=overview", "/loyalty?tab=settings", "/loyalty?tab=rules", "/loyalty?tab=rewards",
        "/loyalty?tab=wheel", "/loyalty?tab=tiers", "/loyalty?tab=referral", "/loyalty?tab=transactions",
        "/catalog-discounts", "/discount-rules",
        "/random-discounts", "/gift-codes", "/cashback", "/referral-gifts", "/funnel", "/channels",
    )

    async def page(self, path: str) -> str:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}"
        response = await self.client.get(path, headers={"cookie": cookie})
        self.assertEqual(response.status_code, 200, path)
        return response.text

    async def test_each_marketing_page_marks_itself_in_the_menu(self) -> None:
        for path in self.PAGES:
            with self.subTest(path=path):
                html = await self.page(path)
                self.assertLess(html.index('class="page-head'), html.index('<nav class="settings-nav'))
                menu = html.split('<nav class="settings-nav', 1)[1].split("</nav>", 1)[0]
                marked = re.findall(r'href="([^"]+)" aria-current="page"', menu)
                self.assertEqual(marked, [TABBED_PAGES.get(path, path)])

    async def test_campaigns_opened_from_group_messages_have_no_marketing_menu(self) -> None:
        self.assertNotIn('<nav class="settings-nav', await self.page("/campaigns"))


if __name__ == "__main__":
    unittest.main()
