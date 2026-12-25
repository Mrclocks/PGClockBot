"""The payment settings modal on the finance page shows each shop its own BluPal webhook address."""

from __future__ import annotations

import html
import re
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from app.services import blupal_webhook
from tests.postgres_support import PostgresTestCase, add_shop_users

BASE = "https://panel.test"
SECRET = "f" * 64
SHOP = 9201
OTHER_SHOP = 9202
OWNER = {
    "role": "admin",
    "telegram_id": 1001,
    "bot_user_id": 1,
    "org_principal_id": 1,
    "org_depth": 0,
    "org_parent_id": None,
    "org_status": "active",
}
RESELLER = {"role": "reseller", "permissions": ["orders", "payments", "shop_settings"], "bot_user_id": SHOP}
DATA_URL = re.compile(r'data-blupal-url="([^"]*)"')
DATA_HINT = re.compile(r'data-blupal-hint="([^"]*)"')


class FinancePaymentSettingsWebhookTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)

    def _app(self, staff: dict) -> FastAPI:
        from app.api.app import render
        from app.api.finance_pages import register_finance_pages

        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_finance_pages(app, render=render, require_staff=lambda: staff, get_db=get_db)
        return app

    async def _modal(self, staff: dict, *, base: str = BASE, secret: str = SECRET) -> tuple[str, str]:
        with (
            patch.object(blupal_webhook, "https_public_base", return_value=base),
            patch.object(blupal_webhook, "get_settings", return_value=SimpleNamespace(web_secret=secret)),
        ):
            transport = httpx.ASGITransport(app=self._app(staff))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/finance?tab=orders&settings=payment")
        self.assertEqual(response.status_code, 200, response.text[:300])
        url, hint = DATA_URL.search(response.text), DATA_HINT.search(response.text)
        self.assertIsNotNone(url, "the payment settings modal renders the API gateway list")
        return html.unescape(url.group(1)), html.unescape(hint.group(1))

    def _expected(self, tenant_key: int) -> str:
        with (
            patch.object(blupal_webhook, "https_public_base", return_value=BASE),
            patch.object(blupal_webhook, "get_settings", return_value=SimpleNamespace(web_secret=SECRET)),
        ):
            return blupal_webhook.webhook_url(tenant_key)

    async def test_each_shop_sees_its_own_card_confirmation_address(self) -> None:
        for staff, owner in ((OWNER, "platform"), (RESELLER, f"shop/{SHOP}")):
            transport = httpx.ASGITransport(app=self._app(staff))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                page = (await client.get("/finance?tab=orders&settings=payment")).text
            with self.subTest(owner=owner):
                found = re.search(r'/payments/settlement/card-auto/([^"]*)/webhook" id="card-auto-url"', page)
                self.assertIsNotNone(found)
                self.assertEqual(found.group(1), owner)

    async def test_owner_sees_the_main_shop_address_on_the_finance_page(self) -> None:
        url, hint = await self._modal(OWNER)
        self.assertEqual(url, self._expected(0))
        self.assertTrue(url.startswith(f"{BASE}/payments/settlement/blupal/0/webhook/"))
        self.assertEqual(hint, "")

    async def test_reseller_sees_only_its_own_shop_address(self) -> None:
        url, _ = await self._modal(RESELLER)
        self.assertEqual(url, self._expected(SHOP))
        self.assertNotEqual(url, self._expected(0))
        self.assertNotEqual(url, self._expected(OTHER_SHOP))

    async def test_missing_https_tells_the_owner_where_to_set_it(self) -> None:
        url, hint = await self._modal(OWNER, base="")
        self.assertEqual((url, hint), ("", blupal_webhook.MISSING_HTTPS_HINT))

    async def test_placeholder_secret_is_named_instead_of_blaming_https(self) -> None:
        url, hint = await self._modal(OWNER, secret="change-me")
        self.assertEqual((url, hint), ("", blupal_webhook.MISSING_SECRET_HINT))

    async def test_reseller_is_sent_to_the_admin_for_either_cause(self) -> None:
        for kwargs in ({"base": ""}, {"secret": "change-me"}):
            with self.subTest(**kwargs):
                url, hint = await self._modal(RESELLER, **kwargs)
                self.assertEqual((url, hint), ("", blupal_webhook.SHOP_MISSING_HINT))
