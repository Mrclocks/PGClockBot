"""Editing the loyalty club from the bots: rules, rewards, tiers and wheel prizes.

Every change stays inside the manager's scope (a shop never reaches another shop's or the
platform's rows), numbers are range-checked, switches set an explicit value, and tiers stay
platform-only.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import loyalty_edit_bot as bot
from app.db.models import Base, BotUser, LoyaltyReward, LoyaltyTier, LuckyWheelPrize, PointsRule
from app.services import bot_feedback_texts as feedback
from app.services import loyalty_edits as edits
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 2, 3
HOSTILE = "<b>x</b>"


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class LoyaltyEditServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9702, referral_code="lea", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9703, referral_code="leb", role="reseller"),
            ])
            await session.flush()
            session.add_all([
                PointsRule(id=1, name="buy", event_key="purchase", amount=5, reseller_id=SHOP_A),
                PointsRule(id=2, name="platform", event_key="purchase", amount=5, reseller_id=None),
                LoyaltyReward(id=1, name="gb", reward_type="traffic_gb", reward_value=1, points_cost=10, reseller_id=SHOP_A),
                LoyaltyTier(id=1, name="silver", min_points=100, max_points=500),
                LuckyWheelPrize(id=1, label="pts", prize_type="points", prize_value=5, weight=3, reseller_id=SHOP_A,
                                max_wins_per_user=2),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_rule_changes_stay_in_scope_and_in_range(self) -> None:
        async with self.sessions() as session:
            await edits.set_rule_number(session, SHOP_A, 1, "amount", 40)
            await edits.set_rule_number(session, SHOP_A, 1, "max_reward", 0)
            for _ in range(2):
                await edits.set_rule_flag(session, SHOP_A, 1, "enabled", False)
            await edits.set_rule_mode(session, SHOP_A, 1, "per_gb")
            for call in (
                edits.set_rule_number(session, SHOP_B, 1, "amount", 1),
                edits.set_rule_number(session, SHOP_A, 2, "amount", 1),
                edits.set_rule_number(session, SHOP_A, 1, "amount", -1),
                edits.set_rule_number(session, SHOP_A, 1, "event_key", 1),
                edits.set_rule_mode(session, SHOP_A, 1, "weird"),
            ):
                with self.subTest(call=call), self.assertRaises(ValueError):
                    await call
            rule = await session.get(PointsRule, 1)
            await session.refresh(rule)
        self.assertEqual((rule.amount, rule.max_reward, rule.enabled, rule.amount_mode), (40, None, False, "per_gb"))

    async def test_rewards_create_edit_and_archive_in_the_shop_only(self) -> None:
        async with self.sessions() as session:
            with self.assertRaises(ValueError):
                await edits.create_reward(session, SHOP_A, edits.RewardInput("d", "discount_percent", 150, 5))
            created = await edits.create_reward(session, SHOP_A, edits.RewardInput("days", "time_days", 7, 20))
            self.assertEqual(created.reseller_id, SHOP_A)
            await edits.set_reward_number(session, SHOP_A, 1, "points_cost", 30)
            with self.assertRaises(ValueError):
                await edits.set_reward_number(session, SHOP_B, 1, "points_cost", 1)
            with self.assertRaises(ValueError):
                await edits.set_reward_name(session, SHOP_A, 1, "   ")
            await edits.archive_reward(session, SHOP_A, 1)
            with self.assertRaises(ValueError):
                await edits.set_reward_enabled(session, SHOP_A, 1, True)
            reward = await session.get(LoyaltyReward, 1)
            await session.refresh(reward)
        self.assertEqual((reward.points_cost, reward.archived, reward.enabled), (30, True, False))

    async def test_tier_range_must_stay_ordered(self) -> None:
        async with self.sessions() as session:
            await edits.set_tier_number(session, 1, "multiplier_percent", 150)
            await edits.set_tier_number(session, 1, "max_points", 0)
            await edits.set_tier_number(session, 1, "max_points", 200)
            with self.assertRaises(ValueError):
                await edits.set_tier_number(session, 1, "max_points", 50)
            tier = await session.get(LoyaltyTier, 1)
            await session.refresh(tier)
        self.assertEqual((tier.multiplier_bps, tier.max_points, tier.min_points), (15000, 200, 100))

    async def test_prize_edits_keep_the_other_fields_and_the_scope(self) -> None:
        async with self.sessions() as session:
            await edits.set_prize_number(session, SHOP_A, 1, "weight", 9)
            await edits.set_prize_enabled(session, SHOP_A, 1, False)
            with self.assertRaises(ValueError):
                await edits.set_prize_label(session, SHOP_B, 1, "stolen")
            created = await edits.create_prize(session, SHOP_A, edits.PrizeInput("nothing", "none", 0, 5))
            prize = await session.get(LuckyWheelPrize, 1)
            await session.refresh(prize)
        self.assertEqual((prize.weight, prize.enabled, prize.prize_value, prize.max_wins_per_user), (9, False, 5, 2))
        self.assertEqual((created.reseller_id, created.prize_value), (SHOP_A, 0))


class LoyaltyEditHandlerTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def run_callback(self, data: str, scope: tuple[int | None, bool] | None) -> MagicMock:
        callback = self.callback(data)
        with (
            patch.object(bot, "resolve_loyalty_manage_scope", AsyncMock(return_value=scope)),
            patch.object(bot, "safe_edit_text", AsyncMock()),
            patch.object(bot, "start_wizard", AsyncMock()) as self.started,
        ):
            await bot.loyalty_edit_callback(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        return callback

    async def test_a_shop_cannot_open_the_tiers(self) -> None:
        callback = await self.run_callback("lye:tt:1:0", (SHOP_A, False))
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)

    async def test_staff_without_club_access_is_refused(self) -> None:
        callback = await self.run_callback("lye:r", None)
        callback.answer.assert_awaited_once_with(feedback.NO_ACCESS, show_alert=True)

    async def test_a_field_button_starts_its_form_for_that_row(self) -> None:
        await self.run_callback("lye:re:5:a", (SHOP_A, False))
        kwargs = self.started.await_args.kwargs
        self.assertIs(kwargs["wizard"], bot.RULE_FORMS["a"])
        self.assertEqual(kwargs["initial"], {"id": 5})
        self.assertEqual(kwargs["actor"], bot.LoyaltyActor(scope=SHOP_A, can_tiers=False))

    async def test_unknown_view_is_refused(self) -> None:
        callback = await self.run_callback("lye:zz:1", (None, True))
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    def test_views_escape_names_and_fit_callback_limits(self) -> None:
        rule = PointsRule(id=999999999, name=HOSTILE, event_key="purchase", amount=1, enabled=True,
                          first_time_only=False, amount_mode="fixed", min_purchase_toman=0, min_purchase_gb=0,
                          cooldown_hours=0)
        reward = LoyaltyReward(id=999999999, name=HOSTILE, reward_type="traffic_gb", reward_value=1, points_cost=1, enabled=True)
        tier = LoyaltyTier(id=999999999, name=HOSTILE, min_points=0, multiplier_bps=10000, enabled=True)
        prize = LuckyWheelPrize(id=999999999, label=HOSTILE, prize_type="points", prize_value=1, weight=1, enabled=True)
        for text, markup in (
            bot.rule_view(rule), bot.reward_view(reward), bot.tier_view(tier), bot.prize_view(prize),
            bot.archive_confirm(HOSTILE, "lye:wX:999999999", "lye:w"),
        ):
            self.assertNotIn(HOSTILE, text)
            for data in _callbacks(markup):
                self.assertLessEqual(len(data.encode()), 64, data)

    def test_switches_carry_the_value_they_set(self) -> None:
        rule = PointsRule(id=7, name="r", event_key="purchase", amount=1, enabled=True, first_time_only=False,
                          amount_mode="fixed", min_purchase_toman=0, min_purchase_gb=0, cooldown_hours=0)
        callbacks = _callbacks(bot.rule_view(rule)[1])
        self.assertIn("lye:rf:7:e:0", callbacks)
        self.assertIn("lye:rf:7:f:1", callbacks)
        self.assertIn("lye:rm:7:g", callbacks)


if __name__ == "__main__":
    unittest.main()
