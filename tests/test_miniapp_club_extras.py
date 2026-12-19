"""Mini App lucky wheel, customer cashback and published connection status."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_club_extras import register_miniapp_club_extras
from app.db.models import Base, BotUser, CashbackGrant, CashbackRule, LuckyWheelPrize, LuckyWheelSpin, RewardGrant, ShopPoints
from app.services.cashback_customer import customer_cashback
from app.services.connection_status import PublicConnectionPage, PublicConnectionStatus
from app.services.connection_status_types import ConnectionStatus
from app.services import lucky_wheel
from app.services.lucky_wheel import next_spin_key, spin
from app.services.miniapp_shop import MiniScope
from app.services.users import clear_settings_cache, reset_shop_reseller_id, set_setting, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine

CUSTOMER, OTHER, SHOP = 1, 2, 3
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


class ExtrasCase(unittest.IsolatedAsyncioTestCase):
    scope_shop: int | None = None

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        self.session.add_all([
            BotUser(id=CUSTOMER, telegram_id=101, referral_code="a", role="user", points_balance=100),
            BotUser(id=OTHER, telegram_id=102, referral_code="b", role="user", points_balance=100),
            BotUser(id=SHOP, telegram_id=103, referral_code="s", role="reseller"),
        ])
        await self.session.commit()
        clear_settings_cache()
        self.shop_token = set_shop_reseller_id(self.scope_shop)

        async def load_user(_session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=self.scope_shop)
            return await _session.get(BotUser, CUSTOMER)

        self.patches = [
            patch("app.api.miniapp_club_extras.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_pages.assert_mini_force_join", AsyncMock()),
        ]
        for p in self.patches:
            p.start()
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_miniapp_club_extras(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        clear_settings_cache()
        await self.session.close()
        await self.engine.dispose()

    async def enable_wheel(self, *, shop: int | None = None, cost: int = 10) -> None:
        for key, value in {
            "loyalty_enabled": "1", "lucky_wheel_enabled": "1", "lucky_wheel_spin_cost_points": str(cost),
            "lucky_wheel_daily_limit": "10", "lucky_wheel_cooldown_seconds": "0", "lucky_wheel_free_spins_daily": "0",
        }.items():
            await set_setting(self.session, key, value, reseller_id=shop)
        self.session.add(LuckyWheelPrize(label="۲۰ امتیاز", prize_type="points", prize_value=20, weight=1, reseller_id=shop))
        await self.session.commit()
        clear_settings_cache()

    async def spins(self) -> list[LuckyWheelSpin]:
        async with self.Session() as session:
            return list(await session.scalars(select(LuckyWheelSpin)))


class WheelRouteTests(ExtrasCase):
    async def test_a_closed_wheel_says_so_and_lists_no_prizes(self) -> None:
        body = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertEqual((body["wheel"]["enabled"], body["wheel"]["can_spin"], body["prizes"]), (False, False, []))
        self.assertEqual((await self.client.post("/api/mini/club/wheel/spin", json={})).status_code, 400)
        self.assertEqual(await self.spins(), [])

    async def test_a_spin_pays_with_points_and_reports_the_prize(self) -> None:
        await self.enable_wheel()
        info = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertEqual((info["wheel"]["can_spin"], info["prizes"]), (True, ["۲۰ امتیاز"]))
        response = await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        result = response.json()["result"]
        self.assertEqual((result["prize_label"], result["won"], result["cost_points"], result["replayed"]), ("۲۰ امتیاز", True, 10, False))
        [row] = await self.spins()
        self.assertEqual((row.user_id, row.reseller_id), (CUSTOMER, None))

    async def test_a_won_volume_gift_reports_its_own_gift_id_and_other_prizes_none(self) -> None:
        await self.enable_wheel()
        result = (await self.client.post("/api/mini/club/wheel/spin", json={})).json()["result"]
        self.assertEqual((result["gift"], result["gift_id"]), (False, None))
        async with self.Session() as session:
            prize = await session.scalar(select(LuckyWheelPrize))
            prize.prize_type, prize.prize_value, prize.label = "traffic_gb", 5, "۵ گیگ"
            await session.commit()
        result = (await self.client.post("/api/mini/club/wheel/spin", json={})).json()["result"]
        async with self.Session() as session:
            grant = await session.scalar(select(RewardGrant).where(RewardGrant.user_id == CUSTOMER))
        self.assertIsNotNone(grant)
        self.assertEqual((result["gift"], result["gift_id"]), (True, int(grant.id)))

    async def test_two_taps_at_once_spin_once(self) -> None:
        await self.enable_wheel()
        responses = await asyncio.gather(*(self.client.post("/api/mini/club/wheel/spin", json={}) for _ in range(2)))
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertEqual(len(await self.spins()), 1)
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, CUSTOMER)).points_balance, 100 - 10 + 20)

    async def test_a_spin_that_loses_the_race_for_its_key_shows_the_stored_spin_and_charges_once(self) -> None:
        await self.enable_wheel()
        key = await next_spin_key(self.session, CUSTOMER)
        real_enabled = lucky_wheel.wheel_feature_enabled
        other_tapped: list[bool] = []

        async def enabled_after_the_other_tap_saved(session, *, reseller_id):
            # The other tap passed the replay check at the same moment and saves its spin first.
            if not other_tapped:
                other_tapped.append(True)
                async with self.Session() as other:
                    await spin(other, await other.get(BotUser, CUSTOMER), idempotency_key=key)
            return await real_enabled(session, reseller_id=reseller_id)

        with patch("app.services.lucky_wheel.wheel_feature_enabled", side_effect=enabled_after_the_other_tap_saved):
            result = await spin(self.session, await self.session.get(BotUser, CUSTOMER), idempotency_key=key)
        self.assertTrue(result.replayed)
        self.assertEqual(len(await self.spins()), 1)
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, CUSTOMER)).points_balance, 100 - 10 + 20)

    async def test_without_enough_points_nothing_is_spent(self) -> None:
        await self.enable_wheel(cost=500)
        response = await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(await self.spins(), [])

    async def test_the_platform_wheel_never_draws_a_shops_prizes(self) -> None:
        await self.enable_wheel(shop=SHOP)
        body = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertEqual((body["wheel"]["enabled"], body["prizes"]), (False, []))

    async def test_the_next_key_is_shared_until_a_spin_is_stored(self) -> None:
        await self.enable_wheel()
        first = await next_spin_key(self.session, CUSTOMER)
        self.assertEqual(first, await next_spin_key(self.session, CUSTOMER))
        await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertNotEqual(first, await next_spin_key(self.session, CUSTOMER))
        self.assertNotEqual(first.split(":")[2], (await next_spin_key(self.session, OTHER)).split(":")[2])


class ShopWheelRouteTests(ExtrasCase):
    scope_shop = SHOP

    async def test_a_shops_mini_app_spins_that_shops_wheel(self) -> None:
        await self.enable_wheel(shop=SHOP)
        self.session.add(ShopPoints(user_id=CUSTOMER, reseller_id=SHOP, balance=50))
        await self.session.commit()
        body = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertEqual(body["prizes"], ["۲۰ امتیاز"])
        self.assertEqual((await self.client.post("/api/mini/club/wheel/spin", json={})).status_code, 200)
        [row] = await self.spins()
        self.assertEqual(row.reseller_id, SHOP)


class CashbackTests(ExtrasCase):
    def rule(self, **values) -> CashbackRule:
        base = {"name": "پاییز", "enabled": True, "mode": "percent", "percent_bps": 1000, "events": "new,renew"}
        return CashbackRule(**{**base, **values})

    def grant(self, **values) -> CashbackGrant:
        self.order_seq = getattr(self, "order_seq", 0) + 1
        base = {"user_id": CUSTOMER, "order_id": self.order_seq, "base_amount": 1000, "amount": 100, "status": "pending",
                "available_at": NOW + timedelta(days=3)}
        return CashbackGrant(**{**base, **values})

    async def seed(self) -> None:
        await set_setting(self.session, "cashback_enabled", "1")
        await set_setting(self.session, "cashback_enabled", "1", reseller_id=SHOP)
        self.session.add_all([
            self.rule(max_per_order=5000, min_order_amount=2000, first_purchase_only=True, ends_at=NOW + timedelta(days=5)),
            self.rule(name="تمام‌شده", ends_at=NOW - timedelta(days=1)),
            self.rule(name="آینده", starts_at=NOW + timedelta(days=1)),
            self.rule(name="خاموش", enabled=False),
            self.rule(name="ثابت", mode="fixed", fixed_amount=300, events="topup"),
            self.rule(name="فروشگاه", shop_id=SHOP),
            self.grant(),
            self.grant(amount=50, available_at=NOW + timedelta(days=1)),
            self.grant(amount=70, status="available"),
            self.grant(amount=999, user_id=OTHER),
            self.grant(amount=888, shop_id=SHOP),
        ])
        await self.session.commit()
        clear_settings_cache()

    async def test_only_running_offers_and_the_customers_own_pending_cashback_are_shown(self) -> None:
        await self.seed()
        data = await customer_cashback(self.session, CUSTOMER, shop_id=None, now=NOW)
        self.assertEqual([o.name for o in data.offers], ["پاییز", "ثابت"])
        autumn, fixed = data.offers
        self.assertEqual((autumn.percent, autumn.max_per_order, autumn.min_order_amount, autumn.first_purchase_only),
                         (10.0, 5000, 2000, True))
        self.assertEqual(autumn.events, ("خرید", "تمدید"))
        self.assertEqual((fixed.percent, fixed.fixed_amount, fixed.events), (None, 300, ("شارژ کیف پول",)))
        self.assertEqual(([p.amount for p in data.pending], data.pending_total), ([50, 100], 150))

    async def test_a_shop_sees_its_own_offers_and_cashback_only(self) -> None:
        await self.seed()
        data = await customer_cashback(self.session, CUSTOMER, shop_id=SHOP, now=NOW)
        self.assertEqual(([o.name for o in data.offers], data.pending_total), (["فروشگاه"], 888))

    async def test_switched_off_cashback_shows_nothing(self) -> None:
        await self.seed()
        await set_setting(self.session, "cashback_enabled", "0")
        clear_settings_cache()
        data = await customer_cashback(self.session, CUSTOMER, shop_id=None, now=NOW)
        self.assertEqual((data.enabled, data.offers, data.pending), (False, (), ()))
        body = (await self.client.get("/api/mini/cashback")).json()
        self.assertEqual((body["enabled"], body["offers"], body["pending"]), (False, [], []))

    async def test_the_route_returns_integer_amounts_for_the_platform(self) -> None:
        await self.seed()
        body = (await self.client.get("/api/mini/cashback")).json()
        self.assertTrue(body["enabled"])
        self.assertIsInstance(body["pending_total"], int)
        self.assertNotIn(999, [p["amount"] for p in body["pending"]])


class ConnectionStatusRouteTests(ExtrasCase):
    async def test_published_checks_are_listed_with_a_plain_label_and_a_cursor(self) -> None:
        page = PublicConnectionPage((
            PublicConnectionStatus("آلمان <b>", ConnectionStatus.HEALTHY, NOW),
            PublicConnectionStatus("هلند", ConnectionStatus.UNKNOWN, None, is_catalog_stale=True),
        ), next_id=7)
        with patch("app.api.miniapp_club_extras.public_connection_page", AsyncMock(return_value=page)) as read:
            body = (await self.client.get("/api/mini/connection-status?after=3")).json()
        self.assertEqual(read.await_args.kwargs["after_id"], 3)
        self.assertEqual(body["next_after"], 7)
        first, second = body["servers"]
        self.assertEqual((first["name"], first["status"], first["label"]), ("آلمان <b>", "healthy", "در دسترس"))
        self.assertEqual((second["checked_at"], second["stale"]), (None, True))

    async def test_a_bad_cursor_is_400_and_a_failed_read_is_a_safe_503(self) -> None:
        self.assertEqual((await self.client.get("/api/mini/connection-status?after=-1")).status_code, 422)
        with patch("app.api.miniapp_club_extras.public_connection_page", AsyncMock(side_effect=ValueError("فهرست تغییر کرده است"))):
            self.assertEqual((await self.client.get("/api/mini/connection-status?after=5")).status_code, 400)
        with patch("app.api.miniapp_club_extras.public_connection_page", AsyncMock(side_effect=RuntimeError("db secret"))):
            response = await self.client.get("/api/mini/connection-status")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret", response.text)

    async def test_nothing_published_reads_as_an_empty_list(self) -> None:
        body = (await self.client.get("/api/mini/connection-status")).json()
        self.assertEqual(body, {"servers": [], "next_after": None})


if __name__ == "__main__":
    unittest.main()
