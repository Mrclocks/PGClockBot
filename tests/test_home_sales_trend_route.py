"""The dashboard sales chart: a shop's own numbers, and only for staff who may see sales."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api import dashboard_trend_pages

SHOP_ID = 7
TREND = {"days": 7, "points": []}


class HomeSalesTrendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.staff: dict = {}

        async def get_db():
            yield None

        app = FastAPI()
        dashboard_trend_pages.register_dashboard_trend_pages(app, require_staff=lambda: self.staff, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        patcher = patch.object(dashboard_trend_pages, "sales_trend", new=AsyncMock(return_value=TREND))
        self.trend = patcher.start()
        self.addAsyncCleanup(self.client.aclose)
        self.addCleanup(patcher.stop)

    async def _status(self, staff: dict) -> int:
        self.staff = staff
        return (await self.client.get("/home/sales-trend?days=7")).status_code

    async def test_shop_owner_sees_their_own_shop(self) -> None:
        self.assertEqual(await self._status({"role": "reseller", "bot_user_id": SHOP_ID}), 200)
        self.assertEqual(self.trend.await_args.kwargs["reseller_id"], SHOP_ID)

    async def test_staff_with_orders_or_finance_see_the_chart(self) -> None:
        for perm in ("orders", "finance"):
            with self.subTest(perm=perm):
                staff = {"role": "reseller", "bot_user_id": SHOP_ID, "permissions": [perm]}
                self.assertEqual(await self._status(staff), 200)

    async def test_staff_without_a_sales_permission_are_refused(self) -> None:
        staff = {"role": "reseller", "bot_user_id": SHOP_ID, "permissions": ["tickets"]}
        self.assertEqual(await self._status(staff), 403)
        self.trend.assert_not_awaited()

    async def test_staff_without_a_shop_are_refused(self) -> None:
        self.assertEqual(await self._status({"role": "pg_staff"}), 403)
        self.trend.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
