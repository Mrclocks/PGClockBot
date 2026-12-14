"""Volume and days prizes of the lucky wheel and the points club become gifts in the wheel's or club's shop."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, LoyaltyReward, RewardGrant, RewardRedemption, Role, ShopPoints, UserService
from app.services.loyalty import points_balance, redeem_reward
from app.services.lucky_wheel import spin, upsert_prize
from app.services.prize_gifts import PrizeOutcome, issue_prize_gift, stored_gift_result
from app.services.reward_grant_apply import apply_grant
from app.services.reward_grants import SOURCE_CLUB, SOURCE_WHEEL
from app.services.service_addons import PanelWriteUnknown
from app.services.users import reset_shop_reseller_id, set_setting, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine

APPLY = "app.services.reward_grant_apply.apply_gift_to_service"
SHOP, OTHER_SHOP, CUSTOMER = 1, 2, 3
SHOP_SVC, OTHER_SHOP_SVC, PLATFORM_SVC = 11, 12, 13


class PrizeGiftCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP, telegram_id=101, referral_code="S1", role=Role.RESELLER.value),
                BotUser(id=OTHER_SHOP, telegram_id=102, referral_code="S2", role=Role.RESELLER.value),
                BotUser(id=CUSTOMER, telegram_id=103, referral_code="C3", role=Role.USER.value,
                        reseller_id=SHOP, points_balance=500),
            ])
            await session.flush()
            session.add_all([
                UserService(id=SHOP_SVC, bot_user_id=CUSTOMER, pg_user_id=1, pg_username="s", shop_id=SHOP),
                UserService(id=OTHER_SHOP_SVC, bot_user_id=CUSTOMER, pg_user_id=2, pg_username="o", shop_id=OTHER_SHOP),
                UserService(id=PLATFORM_SVC, bot_user_id=CUSTOMER, pg_user_id=3, pg_username="p", shop_id=None),
            ])
            for key, value in (("loyalty_enabled", "1"), ("lucky_wheel_enabled", "1"),
                               ("lucky_wheel_spin_cost_points", "0"), ("lucky_wheel_daily_limit", "10"),
                               ("lucky_wheel_cooldown_seconds", "0"), ("lucky_wheel_free_spins_daily", "0")):
                await set_setting(session, key, value, reseller_id=SHOP)
            await session.commit()
        self.token = set_shop_reseller_id(SHOP)

    async def asyncTearDown(self) -> None:
        reset_shop_reseller_id(self.token)
        await self.engine.dispose()

    async def gifts(self) -> list[RewardGrant]:
        async with self.Session() as session:
            return list(await session.scalars(select(RewardGrant).order_by(RewardGrant.id)))

    async def customer(self, session) -> BotUser:
        return await session.get(BotUser, CUSTOMER, populate_existing=True)


class WheelPrizeGiftTests(PrizeGiftCase):
    async def add_prize(self, prize_type: str, value: int) -> None:
        async with self.Session() as session:
            await upsert_prize(session, reseller_id=SHOP, label="هدیه", prize_type=prize_type, prize_value=value, weight=1)

    async def spin_once(self, key: str):
        async with self.Session() as session:
            return await spin(session, await self.customer(session), idempotency_key=key, random_fn=lambda n: 0)

    async def test_volume_prize_issues_a_ready_gift_in_the_wheels_shop_without_a_panel_call(self) -> None:
        await self.add_prize("traffic_gb", 3)
        with patch(APPLY, AsyncMock()) as panel:
            result = await self.spin_once("w-1")
        panel.assert_not_awaited()
        gifts = await self.gifts()
        self.assertEqual([(g.id, g.status, g.kind, g.amount, g.shop_id, g.user_id, g.source) for g in gifts],
                         [(result.gift_id, "available", "volume", 3, SHOP, CUSTOMER, SOURCE_WHEEL)])
        self.assertIsNone(gifts[0].target_service_id, "the customer picks the service later")

    async def test_replayed_spin_returns_the_same_gift(self) -> None:
        await self.add_prize("time_days", 7)
        first = await self.spin_once("w-2")
        again = await self.spin_once("w-2")
        self.assertEqual(again.gift_id, first.gift_id)
        self.assertEqual([(g.kind, g.amount) for g in await self.gifts()], [("duration", 7)])

    async def test_customer_without_a_service_still_wins_the_gift(self) -> None:
        async with self.Session() as session:
            await session.execute(UserService.__table__.delete())
            await session.commit()
        await self.add_prize("traffic_gb", 2)
        result = await self.spin_once("w-3")
        self.assertIsNotNone(result.gift_id)
        self.assertEqual(len(await self.gifts()), 1)

    async def test_points_prize_issues_no_gift(self) -> None:
        await self.add_prize("points", 5)
        result = await self.spin_once("w-4")
        self.assertIsNone(result.gift_id)
        self.assertEqual(await self.gifts(), [])


class ClubPrizeGiftTests(PrizeGiftCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(LoyaltyReward(id=1, name="۵ گیگ", reward_type="traffic_gb", reward_value=5,
                                      points_cost=200, enabled=True, reseller_id=SHOP))
            session.add(ShopPoints(user_id=CUSTOMER, reseller_id=SHOP, balance=500))
            await session.commit()

    async def redeem(self, service_id: int, key: str = "r-1") -> RewardRedemption:
        async with self.Session() as session:
            return await redeem_reward(session, await self.customer(session), 1, idempotency_key=key, service_id=service_id)

    async def points(self) -> int:
        async with self.Session() as session:
            return await points_balance(session, await self.customer(session), SHOP)

    async def test_redeem_applies_the_gift_to_the_chosen_shop_service(self) -> None:
        with patch(APPLY, AsyncMock()) as panel:
            red = await self.redeem(SHOP_SVC)
        self.assertEqual(panel.await_args.args[1].id, SHOP_SVC)
        self.assertEqual(panel.await_args.kwargs["shop_id"], SHOP, "the shop pays its PAYG cost for the gift")
        self.assertEqual(stored_gift_result(red.meta_json).outcome, PrizeOutcome.APPLIED)
        self.assertEqual([(g.status, g.source, g.target_service_id) for g in await self.gifts()],
                         [("applied", SOURCE_CLUB, SHOP_SVC)])
        self.assertEqual(await self.points(), 300)

    async def test_service_of_another_shop_or_the_platform_is_refused_before_spending(self) -> None:
        for service_id in (OTHER_SHOP_SVC, PLATFORM_SVC):
            with self.subTest(service_id=service_id), patch(APPLY, AsyncMock()) as panel:
                with self.assertRaises(ValueError):
                    await self.redeem(service_id, key=f"r-{service_id}")
                panel.assert_not_awaited()
        self.assertEqual(await self.points(), 500)
        self.assertEqual(await self.gifts(), [])

    async def test_unknown_panel_outcome_keeps_points_spent_and_sends_the_gift_to_review(self) -> None:
        with patch(APPLY, AsyncMock(side_effect=PanelWriteUnknown("timeout"))):
            red = await self.redeem(SHOP_SVC)
        self.assertEqual(stored_gift_result(red.meta_json).outcome, PrizeOutcome.REVIEW)
        self.assertEqual([g.status for g in await self.gifts()], ["review"])
        self.assertEqual(await self.points(), 300)

    async def test_repeated_redeem_with_the_same_key_never_applies_twice(self) -> None:
        with patch(APPLY, AsyncMock()) as panel:
            first = await self.redeem(SHOP_SVC)
            again = await self.redeem(SHOP_SVC)
        self.assertEqual(again.id, first.id)
        panel.assert_awaited_once()
        self.assertEqual(len(await self.gifts()), 1)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(RewardRedemption)), 1)
        self.assertEqual(await self.points(), 300)


class PrizeGiftPanelTests(PrizeGiftCase):
    async def shop_gift(self, shop_id: int | None) -> int:
        async with self.Session() as session:
            gift = await issue_prize_gift(session, shop_id=shop_id, user_id=CUSTOMER, source=SOURCE_CLUB,
                                          key=f"p-{shop_id}", prize_type="traffic_gb", amount=1)
            await session.commit()
            return int(gift.id)

    async def test_shop_gift_never_falls_back_to_the_owner_panel_client(self) -> None:
        gift_id = await self.shop_gift(SHOP)
        with (
            patch("app.services.pasarguard.get_pg_for_reseller", AsyncMock(side_effect=ValueError("no panel login"))),
            patch("app.services.pasarguard.get_pg", side_effect=AssertionError("owner client used")),
        ):
            async with self.Session() as session:
                with self.assertRaisesRegex(ValueError, "no panel login"):
                    await apply_grant(session, user_id=CUSTOMER, shop_id=SHOP, grant_id=gift_id, service_id=SHOP_SVC)
        self.assertEqual([(g.status, g.target_service_id) for g in await self.gifts()], [("available", None)])

    async def test_gift_never_crosses_shops(self) -> None:
        cases = ((SHOP, OTHER_SHOP_SVC), (SHOP, PLATFORM_SVC), (None, SHOP_SVC))
        with patch(APPLY, AsyncMock()) as panel:
            for shop_id, service_id in cases:
                gift_id = await self.shop_gift(shop_id)
                with self.subTest(shop_id=shop_id, service_id=service_id):
                    async with self.Session() as session:
                        with self.assertRaisesRegex(ValueError, "فروشگاه"):
                            await apply_grant(session, user_id=CUSTOMER, shop_id=shop_id, grant_id=gift_id,
                                              service_id=service_id)
        panel.assert_not_awaited()


class IssuePrizeGiftTests(PrizeGiftCase):
    async def test_bad_prize_is_refused(self) -> None:
        async with self.Session() as session:
            for prize_type, amount in (("wallet_credit", 5), ("traffic_gb", 0), ("time_days", -1)):
                with self.subTest(prize_type=prize_type, amount=amount), self.assertRaises(ValueError):
                    await issue_prize_gift(session, shop_id=SHOP, user_id=CUSTOMER, source=SOURCE_WHEEL,
                                           key="k", prize_type=prize_type, amount=amount)

    async def test_same_key_returns_the_same_gift(self) -> None:
        async with self.Session() as session:
            first = await issue_prize_gift(session, shop_id=SHOP, user_id=CUSTOMER, source=SOURCE_WHEEL,
                                           key="k", prize_type="traffic_gb", amount=2)
            await session.commit()
            again = await issue_prize_gift(session, shop_id=SHOP, user_id=CUSTOMER, source=SOURCE_WHEEL,
                                           key="k", prize_type="traffic_gb", amount=2)
        self.assertEqual(again.id, first.id)
        self.assertEqual(len(await self.gifts()), 1)

    def test_stored_result_ignores_unknown_values(self) -> None:
        for raw in (None, "", "not json", "[]", '{"gift_outcome": "nope"}'):
            with self.subTest(raw=raw):
                self.assertIsNone(stored_gift_result(raw))


class BotRedeemAlertTests(unittest.TestCase):
    def test_each_gift_outcome_has_its_own_alert(self) -> None:
        from app.bot.handlers.loyalty import REDEEM_ALERTS  # the bot package is heavy; only this test needs it

        self.assertEqual(len({REDEEM_ALERTS[o] for o in PrizeOutcome}), len(PrizeOutcome))
        self.assertIn("هدیه‌های من", REDEEM_ALERTS[PrizeOutcome.KEPT])
        self.assertNotIn("موفقیت", REDEEM_ALERTS[PrizeOutcome.REVIEW])
