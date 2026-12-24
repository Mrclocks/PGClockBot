"""The «پشتیبانی» area of the web panel: tickets and outage reports lead to each other, for the owner and for a
shop's staff, and only to a page the viewer may open."""

from __future__ import annotations

from tests.test_tools_area import ROW_HREF, ToolsAreaHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION

OUTAGE_BACK = '<a class="page-back" href="/tickets" aria-label="بازگشت به پشتیبانی">'


class SupportAreaTests(ToolsAreaHarness):
    async def test_the_owner_moves_between_tickets_and_outage_reports(self) -> None:
        self.assertIn("/outage-reports", ROW_HREF.findall((await self.get(OWNER_SESSION, "/tickets")).text))
        self.assertIn(OUTAGE_BACK, (await self.get(OWNER_SESSION, "/outage-reports")).text)

    async def test_a_shop_without_the_outage_permission_gets_tickets_without_the_row(self) -> None:
        await self.grant_shop("dashboard", "tickets")
        page = await self.get(SHOP_SESSION, "/tickets")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("/outage-reports", ROW_HREF.findall(page.text))
        self.assertNotEqual((await self.get(SHOP_SESSION, "/outage-reports")).status_code, 200)

    async def test_a_shop_with_both_permissions_gets_both_pages(self) -> None:
        await self.grant_shop("dashboard", "tickets", "outage_reports")
        self.assertIn("/outage-reports", ROW_HREF.findall((await self.get(SHOP_SESSION, "/tickets")).text))
        self.assertIn(OUTAGE_BACK, (await self.get(SHOP_SESSION, "/outage-reports")).text)

    async def test_a_shop_with_only_the_outage_permission_is_not_led_to_tickets(self) -> None:
        await self.grant_shop("dashboard", "outage_reports")
        page = await self.get(SHOP_SESSION, "/outage-reports")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(OUTAGE_BACK, page.text)
