"""The connection page shows the address customers' links have on the panel and opens without the panel too."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, UserService
from app.services import subscription_address
from app.services.pasarguard import PasarGuardError
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness


class SubscriptionAddressTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def add_services(self) -> None:
        async with self.Session() as session:
            session.add_all([BotUser(id=i, telegram_id=100 + i, referral_code=f"u{i}") for i in (1, 2)])
            await session.flush()
            session.add_all([
                UserService(id=1, bot_user_id=1, pg_user_id=11, pg_username="mine"),
                UserService(id=2, bot_user_id=1, pg_user_id=12, pg_username="shops", shop_id=2),
            ])
            await session.commit()

    async def page(self, answer: object) -> tuple[str, AsyncMock]:
        read = AsyncMock(side_effect=answer) if isinstance(answer, BaseException) else AsyncMock(return_value=answer)
        panel = type("Panel", (), {"get_user_by_id": read})()
        headers = {"cookie": f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"}
        with (
            patch.object(subscription_address, "get_pg", return_value=panel),
            patch.object(httpx.AsyncClient, "get", AsyncMock(side_effect=httpx.ConnectError("offline"))),
            patch("app.services.pasarguard.public_pg_sub_origin", return_value="https://panel.example:8443"),
        ):
            response = await self.client.request("GET", "/settings?tab=bot", headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.text, read

    async def test_the_panels_own_address_is_shown_without_the_customers_token(self) -> None:
        await self.add_services()
        text, read = await self.page({"id": 11, "username": "mine", "subscription_url": "https://sub.example:2096/x/SECRET"})
        self.assertIn("https://sub.example:2096/x", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("پاسارگارد دامنهٔ اشتراک ندارد", text)
        read.assert_awaited_once_with(11)

    async def test_a_panel_without_a_subscription_domain_is_explained(self) -> None:
        await self.add_services()
        text, _read = await self.page({"id": 11, "username": "mine", "subscription_url": "/sub/SECRET"})
        self.assertIn("https://panel.example:8443/sub", text)
        self.assertIn("پاسارگارد دامنهٔ اشتراک ندارد", text)

    async def test_the_page_opens_when_the_panel_fails_or_nothing_was_sold(self) -> None:
        text, read = await self.page({})
        read.assert_not_awaited()
        self.assertNotIn("لینک مشتری‌ها:", text)
        await self.add_services()
        for failure in (PasarGuardError("down secret-token", 502), asyncio.TimeoutError(), {"id": 11, "username": "other-user"}):
            text, _read = await self.page(failure)
            self.assertNotIn("لینک مشتری‌ها:", text)
            self.assertNotIn("secret-token", text)
