"""The home page's PasarGuard probe: shop staff reach only their own shop's panel login."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api import ux20_pages
from app.services.pg_panel_access import PANEL_BLOCKED_FLAG

SHOP_ID = 7
PROBE_OK = {"ok": True, "error": None, "version": "1", "base_url": None}


class HomePgHealthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.staff: dict = {}

        async def get_db():
            yield None

        app = FastAPI()
        ux20_pages.register_ux20_pages(
            app, render=lambda *a, **k: None, require_staff=lambda: self.staff,
            require_admin=lambda: self.staff, get_db=get_db,
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        patcher = patch.object(ux20_pages, "check_pg_connection", new=AsyncMock(return_value=PROBE_OK))
        self.probe = patcher.start()
        self.addAsyncCleanup(self.client.aclose)
        self.addCleanup(patcher.stop)

    async def test_shop_staff_probe_their_own_shop_without_the_owner_login(self) -> None:
        self.staff = {"role": "reseller", "bot_user_id": SHOP_ID}
        response = await self.client.get("/home/pg-health")
        self.assertEqual(response.status_code, 200)
        self.probe.assert_awaited_once()
        kwargs = self.probe.await_args.kwargs
        self.assertEqual((kwargs["reseller_user_id"], kwargs["allow_owner_fallback"]), (SHOP_ID, False))

    async def test_staff_without_a_shop_are_refused(self) -> None:
        self.staff = {"role": "pg_staff"}
        response = await self.client.get("/home/pg-health")
        self.assertEqual(response.status_code, 403)
        self.probe.assert_not_awaited()

    async def test_shop_with_panel_access_switched_off_is_refused(self) -> None:
        self.staff = {"role": "reseller", "bot_user_id": SHOP_ID, PANEL_BLOCKED_FLAG: True}
        response = await self.client.get("/home/pg-health")
        self.assertEqual(response.status_code, 403)
        self.probe.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
