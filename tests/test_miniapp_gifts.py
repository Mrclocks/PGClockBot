"""Mini App invite gifts: only this customer's gifts in this shop, one apply, review on an unknown outcome."""

from __future__ import annotations

import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import func, update

from app.api.miniapp_gifts import register_miniapp_gifts
from app.db.models import BotUser, RewardGrant
from app.services.miniapp_shop import MiniScope
from app.services.service_addons import PanelWriteUnknown
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.test_reward_grants import (
    APPLY,
    BUYER,
    OTHER_SHOP_SERVICE,
    REFERRER,
    REFERRER_SERVICE,
    SHOP_A,
    SHOP_B,
    UNLIMITED_SERVICE,
    GiftCase,
)


class MiniGiftCase(GiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.customer = REFERRER
        self.shop = SHOP_A
        self.ids = await self.ready()
        async with self.Session() as session:
            # The routes use the real clock; keep the gifts within their deadline whenever the test runs.
            await session.execute(update(RewardGrant).values(expires_at=func.now() + timedelta(days=30)))
            await session.commit()
        shop_token = set_shop_reseller_id(SHOP_A)
        self.addCleanup(reset_shop_reseller_id, shop_token)

        async def load_user(session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=self.shop)
            return await session.get(BotUser, self.customer)

        loader = patch("app.api.miniapp_gifts.load_mini_user", AsyncMock(side_effect=load_user))
        loader.start()
        self.addCleanup(loader.stop)
        app = FastAPI()

        async def get_db():  # noqa: ANN202 - FastAPI dependency generator
            async with self.Session() as session:
                yield session

        register_miniapp_gifts(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mini")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await super().asyncTearDown()


class ListTests(MiniGiftCase):
    async def test_lists_only_this_customers_gifts(self) -> None:
        body = (await self.client.get("/api/mini/gifts")).json()
        self.assertEqual([g["id"] for g in body["gifts"]], [self.ids[REFERRER]])
        self.assertEqual(body["gifts"][0]["status"], "available")

    async def test_another_shops_mini_app_sees_nothing(self) -> None:
        self.shop = SHOP_B
        self.assertEqual((await self.client.get("/api/mini/gifts")).json()["gifts"], [])

    async def test_services_offered_exclude_unlimited_and_other_shop_services(self) -> None:
        response = await self.client.get(f"/api/mini/gifts/{self.ids[REFERRER]}/services")
        self.assertEqual(response.status_code, 200)
        offered = [s["id"] for s in response.json()["services"]]
        self.assertIn(REFERRER_SERVICE, offered)
        self.assertNotIn(UNLIMITED_SERVICE, offered)
        self.assertNotIn(OTHER_SHOP_SERVICE, offered)

    async def test_someone_elses_gift_is_not_found(self) -> None:
        response = await self.client.get(f"/api/mini/gifts/{self.ids[BUYER]}/services")
        self.assertEqual(response.status_code, 404)


class ApplyTests(MiniGiftCase):
    async def post(self, grant_id: int, body: object) -> httpx.Response:
        return await self.client.post(f"/api/mini/gifts/{grant_id}/apply", json=body)

    async def test_apply_puts_the_gift_on_the_chosen_service_once(self) -> None:
        engine = AsyncMock()
        with patch(APPLY, engine):
            first = await self.post(self.ids[REFERRER], {"service_id": REFERRER_SERVICE})
            second = await self.post(self.ids[REFERRER], {"service_id": REFERRER_SERVICE})
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json()["review"])
        self.assertEqual(second.status_code, 200, "a repeated tap reports the applied gift")
        self.assertEqual(engine.await_count, 1)
        self.assertEqual((await self.grant_of(REFERRER)).target_service_id, REFERRER_SERVICE)

    async def test_unknown_panel_outcome_is_held_for_review(self) -> None:
        with patch(APPLY, AsyncMock(side_effect=PanelWriteUnknown("timeout"))):
            response = await self.post(self.ids[REFERRER], {"service_id": REFERRER_SERVICE})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["review"])
        self.assertEqual((await self.grant_of(REFERRER)).status, "review")

    async def test_foreign_service_and_foreign_gift_are_refused(self) -> None:
        engine = AsyncMock()
        with patch(APPLY, engine):
            foreign_service = await self.post(self.ids[REFERRER], {"service_id": OTHER_SHOP_SERVICE})
            foreign_gift = await self.post(self.ids[BUYER], {"service_id": REFERRER_SERVICE})
        self.assertEqual((foreign_service.status_code, foreign_gift.status_code), (400, 400))
        engine.assert_not_awaited()
        self.assertEqual((await self.grant_of(REFERRER)).status, "available")

    async def test_malformed_bodies_are_refused(self) -> None:
        engine = AsyncMock()
        with patch(APPLY, engine):
            for body in ({}, {"service_id": "40"}, {"service_id": True}, {"service_id": -1}, [REFERRER_SERVICE],
                         {"service_id": 2**40}):
                with self.subTest(body=body):
                    self.assertEqual((await self.post(self.ids[REFERRER], body)).status_code, 400)
        engine.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
