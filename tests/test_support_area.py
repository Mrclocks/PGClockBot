"""The «پشتیبانی» area of the web panel: the tickets and outage tabs, for the owner and for a shop's staff."""

from __future__ import annotations

import re

from tests.test_tools_area import ToolsAreaHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION

TAB = re.compile(r'<nav class="section-tabs" role="tablist" aria-label="پشتیبانی">(.*?)</nav>', re.S)
TAB_HREF = re.compile(r'href="([^"]+)"')


def strip_hrefs(page: str) -> list[str]:
    found = TAB.search(page)
    return TAB_HREF.findall(found.group(1)) if found else []


class SupportTabsTests(ToolsAreaHarness):
    async def test_the_owner_moves_between_tickets_and_outage_reports(self) -> None:
        for path in ("/tickets", "/outage-reports"):
            with self.subTest(path=path):
                page = await self.get(OWNER_SESSION, path)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(strip_hrefs(page.text), ["/tickets", "/outage-reports"])
                self.assertIn(f'href="{path}" aria-current="page"', page.text)

    async def test_a_shop_without_the_outage_permission_gets_tickets_without_a_strip(self) -> None:
        await self.grant_shop("dashboard", "tickets")
        page = await self.get(SHOP_SESSION, "/tickets")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(strip_hrefs(page.text), [])
        self.assertNotEqual((await self.get(SHOP_SESSION, "/outage-reports")).status_code, 200)

    async def test_a_shop_with_both_permissions_gets_both_tabs(self) -> None:
        await self.grant_shop("dashboard", "tickets", "outage_reports")
        page = await self.get(SHOP_SESSION, "/outage-reports")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(strip_hrefs(page.text), ["/tickets", "/outage-reports"])

    async def test_a_shop_with_only_the_outage_permission_gets_no_ticket_tab(self) -> None:
        await self.grant_shop("dashboard", "outage_reports")
        page = await self.get(SHOP_SESSION, "/outage-reports")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(strip_hrefs(page.text), [])
        self.assertIn('href="/outage-reports"', page.text)
