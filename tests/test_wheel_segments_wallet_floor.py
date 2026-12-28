"""The drawn Mini App wheel and the wallet balance a spin may require.

The wheel shows the shop's prizes as segments and the spin names the prize the server drew, so
the drawing stops on it. A shop may ask for a minimum wallet balance in its own purse; nothing is
debited, and a customer below it cannot spin in the Mini App or anywhere else.
"""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import BotUser, LuckyWheelPrize, ShopPoints, ShopWallet
from app.services.lucky_wheel import spin
from app.services.lucky_wheel_config import WHEEL_SEGMENT_LIMIT
from app.services.lucky_wheel_settings import SETTING_MIN_WALLET
from app.services.users import clear_settings_cache, set_setting
from tests.test_miniapp_club_extras import CUSTOMER, SHOP, ExtrasCase


class WheelSegmentTests(ExtrasCase):
    async def test_segments_follow_the_prizes_and_the_spin_names_the_drawn_prize(self) -> None:
        await self.enable_wheel()
        self.session.add(LuckyWheelPrize(label="پوچ", prize_type="none", prize_value=0, weight=1, sort_order=5))
        await self.session.commit()

        body = (await self.client.get("/api/mini/club/wheel")).json()
        prize_ids = list(await self.session.scalars(select(LuckyWheelPrize.id).order_by(LuckyWheelPrize.sort_order, LuckyWheelPrize.id)))
        self.assertEqual([s["id"] for s in body["segments"]], prize_ids)
        self.assertEqual([s["empty"] for s in body["segments"]], [False, True])

        result = (await self.client.post("/api/mini/club/wheel/spin", json={})).json()["result"]
        self.assertIn(result["prize_id"], prize_ids)
        [row] = await self.spins()
        self.assertEqual(result["prize_id"], row.prize_id)

    async def test_a_pool_too_large_to_draw_falls_back_to_the_prize_list(self) -> None:
        await self.enable_wheel()
        self.session.add_all(
            LuckyWheelPrize(label=f"جایزه {n}", prize_type="points", prize_value=1, weight=1)
            for n in range(WHEEL_SEGMENT_LIMIT)
        )
        await self.session.commit()

        body = (await self.client.get("/api/mini/club/wheel")).json()

        self.assertEqual(body["segments"], [])
        self.assertTrue(body["prizes"])

    async def test_a_closed_wheel_has_no_segments(self) -> None:
        body = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertEqual(body["segments"], [])


class PlatformWalletFloorTests(ExtrasCase):
    async def _floor(self, amount: int) -> None:
        await set_setting(self.session, SETTING_MIN_WALLET, str(amount), reseller_id=None)
        await self.session.commit()
        clear_settings_cache()

    async def test_below_the_floor_the_wheel_says_why_and_a_spin_is_refused(self) -> None:
        await self.enable_wheel()
        await self._floor(40_000)

        body = (await self.client.get("/api/mini/club/wheel")).json()
        self.assertFalse(body["wheel"]["can_spin"])
        self.assertEqual((body["wheel"]["min_wallet"], body["wheel"]["wallet"]), (40_000, 0))
        self.assertIn("موجودی کیف پول", body["wheel"]["block_reason"])

        response = await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(await self.spins(), [])
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, CUSTOMER)).points_balance, 100, "no points are spent")

    async def test_at_the_floor_the_spin_goes_ahead_and_the_wallet_is_not_debited(self) -> None:
        await self.enable_wheel()
        await self._floor(40_000)
        customer = await self.session.get(BotUser, CUSTOMER)
        customer.wallet_balance = 40_000
        await self.session.commit()

        response = await self.client.post("/api/mini/club/wheel/spin", json={})

        self.assertEqual(response.status_code, 200)
        async with self.Session() as session:
            self.assertEqual((await session.get(BotUser, CUSTOMER)).wallet_balance, 40_000)

    async def test_the_floor_holds_for_a_spin_outside_the_mini_app(self) -> None:
        await self.enable_wheel()
        await self._floor(1_000)

        with self.assertRaisesRegex(ValueError, "موجودی کیف پول"):
            await spin(self.session, await self.session.get(BotUser, CUSTOMER), idempotency_key="bot-key")
        self.assertEqual(await self.spins(), [])


class ShopWalletFloorTests(ExtrasCase):
    scope_shop = SHOP

    async def test_a_shop_floor_reads_the_shop_purse_not_the_platform_wallet(self) -> None:
        await self.enable_wheel(shop=SHOP)
        await set_setting(self.session, SETTING_MIN_WALLET, "5000", reseller_id=SHOP)
        customer = await self.session.get(BotUser, CUSTOMER)
        customer.wallet_balance = 1_000_000  # the platform wallet must not count in the shop
        self.session.add(ShopPoints(user_id=CUSTOMER, reseller_id=SHOP, balance=50))
        await self.session.commit()
        clear_settings_cache()

        refused = await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertEqual(refused.status_code, 400)

        self.session.add(ShopWallet(user_id=CUSTOMER, reseller_id=SHOP, balance=5000))
        await self.session.commit()
        allowed = await self.client.post("/api/mini/club/wheel/spin", json={})
        self.assertEqual(allowed.status_code, 200)
