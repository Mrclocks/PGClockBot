"""Percentage referral reward: one per delivered order, paid after the wait, cancelled inside it."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, Order, OrderStatus, Plan, ReferralReward, ShopWallet, UserService
from app.services.bot_setting_values import parse_number_setting
from app.services.formatting import format_toman
from app.services.referral_rewards import (
    credited_text,
    mature_rewards,
    reverse_after_void,
    reverse_order_reward,
    reverse_service_rewards,
    reward_amount,
    reward_for_order,
)
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
SHOP_A, SHOP_B, REFERRER, BUYER, STRANGER = 5, 6, 8, 9, 10
TRIAL_PLAN = 4


class AmountTests(unittest.TestCase):
    def test_amount_is_a_whole_percent_rounded_down(self) -> None:
        self.assertEqual(reward_amount(100_000, 10), 10_000)
        self.assertEqual(reward_amount(99_999, 3), 2_999)
        self.assertEqual(reward_amount(0, 10), 0)
        self.assertEqual(reward_amount(100_000, 0), 0)

    def test_percent_setting_rejects_values_outside_zero_to_fifty(self) -> None:
        self.assertEqual(parse_number_setting("referral_percent", "۱۰"), "10")
        for raw in ("51", "-1", "nan"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_number_setting("referral_percent", raw)


class RewardCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=5, referral_code="a", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=6, referral_code="b", role="reseller"),
                BotUser(id=REFERRER, telegram_id=8, referral_code="r"),
                BotUser(id=STRANGER, telegram_id=10, referral_code="s"),
            ])
            await session.flush()
            session.add(BotUser(id=BUYER, telegram_id=9, referral_code="c", referred_by_id=REFERRER,
                                referral_shop_id=SHOP_A, created_at=NOW - timedelta(days=1)))
            session.add_all([
                Plan(id=3, name="plan", price=100_000, owner_reseller_id=SHOP_A),
                Plan(id=TRIAL_PLAN, name="trial", price=0, owner_reseller_id=SHOP_A, is_trial=True),
            ])
            await session.flush()
            for n in range(1, 6):
                session.add(Order(id=n, user_id=BUYER, plan_id=3, amount=100_000, reseller_id=SHOP_A,
                                  status=OrderStatus.DELIVERED.value, payment_method="card"))
            await session.commit()
            await set_setting(session, "referral_percent", "10", reseller_id=SHOP_A)
            await set_setting(session, "referral_hold_days", "3", reseller_id=SHOP_A)
            await session.commit()
        notices = patch("app.services.referral_rewards.send_wallet_notices", AsyncMock())
        self.notices = notices.start()
        self.addCleanup(notices.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def setting(self, key: str, value: str, shop: int = SHOP_A) -> None:
        async with self.Session() as session:
            await set_setting(session, key, value, reseller_id=shop)
            await session.commit()

    async def update_order(self, order_id: int, **values) -> None:
        async with self.Session() as session:
            order = await session.get(Order, order_id)
            for key, value in values.items():
                setattr(order, key, value)
            await session.commit()

    async def reward(self, order_id: int, at: datetime = NOW) -> ReferralReward | None:
        async with self.Session() as session:
            return await reward_for_order(session, await session.get(Order, order_id), now=at)

    async def mature(self, at: datetime) -> int:
        async with self.Session() as session:
            return await mature_rewards(session, now=at)

    async def wallet(self, user_id: int = REFERRER, shop: int = SHOP_A) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.coalesce(func.sum(ShopWallet.balance), 0)).where(
                ShopWallet.user_id == user_id, ShopWallet.reseller_id == shop)) or 0)

    async def rewards(self) -> list[ReferralReward]:
        async with self.Session() as session:
            return list((await session.scalars(select(ReferralReward).order_by(ReferralReward.id))).all())


class CreateTests(RewardCase):
    async def test_one_pending_reward_per_order_for_the_referrer(self) -> None:
        first = await self.reward(1)
        again = await self.reward(1)
        self.assertEqual((first.id, first.referrer_id, first.percent, first.amount, first.status),
                         (again.id, REFERRER, 10, 10_000, "pending"))
        self.assertEqual(first.available_at, NOW + timedelta(days=3))
        self.assertEqual(await self.wallet(), 0)

    async def test_concurrent_runs_for_one_order_store_one_reward(self) -> None:
        await asyncio.gather(*(self.reward(2) for _ in range(3)), return_exceptions=True)
        self.assertEqual(len(await self.rewards()), 1)

    async def test_wait_is_never_shorter_than_the_cancellation_window(self) -> None:
        await self.setting("service_cancel_window_days", "10")
        self.assertEqual((await self.reward(1)).available_at, NOW + timedelta(days=10))

    async def test_percent_is_stored_so_a_later_change_keeps_the_reward(self) -> None:
        await self.reward(1)
        await self.setting("referral_percent", "40")
        [reward] = await self.rewards()
        self.assertEqual((reward.percent, reward.amount), (10, 10_000))

    async def test_switched_off_shop_earns_nothing(self) -> None:
        await self.setting("referral_percent", "0")
        self.assertIsNone(await self.reward(1))

    async def test_purchase_in_another_shop_earns_nothing(self) -> None:
        await self.setting("referral_percent", "10", shop=SHOP_B)
        await self.update_order(1, reseller_id=SHOP_B)
        self.assertIsNone(await self.reward(1))

    async def test_customer_without_a_referrer_earns_nothing(self) -> None:
        await self.update_order(1, user_id=STRANGER)
        self.assertIsNone(await self.reward(1))

    async def test_trial_reseller_unpaid_and_undelivered_orders_earn_nothing(self) -> None:
        await self.update_order(1, plan_id=TRIAL_PLAN)
        await self.update_order(2, note="res_cap:5")
        await self.update_order(3, amount=0)
        await self.update_order(4, status=OrderStatus.PAID.value)
        for order_id in (1, 2, 3, 4):
            with self.subTest(order_id=order_id):
                self.assertIsNone(await self.reward(order_id))

    async def test_renewals_follow_the_shop_switch(self) -> None:
        await self.update_order(1, note="renew:40")
        await self.update_order(2, note="svc_addon:40:1:volume:10")
        await self.setting("referral_percent_renewals", "0")
        self.assertIsNone(await self.reward(1))
        self.assertIsNone(await self.reward(2))
        await self.setting("referral_percent_renewals", "1")
        self.assertIsNotNone(await self.reward(1))

    async def test_purchases_after_the_reward_period_earn_nothing(self) -> None:
        await self.setting("referral_percent_days", "30")
        self.assertIsNotNone(await self.reward(1, at=NOW + timedelta(days=20)))
        self.assertIsNone(await self.reward(2, at=NOW + timedelta(days=40)))


class MatureTests(RewardCase):
    async def test_credited_once_after_the_wait_into_the_inviting_shops_purse_only(self) -> None:
        await self.reward(1)
        self.assertEqual(await self.mature(NOW + timedelta(days=2)), 0)
        self.assertEqual(await self.mature(NOW + timedelta(days=3, minutes=1)), 1)
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 0)
        self.assertEqual(await self.wallet(), 10_000)
        self.assertEqual(await self.wallet(shop=SHOP_B), 0)
        self.assertEqual(await self.wallet(user_id=BUYER), 0)
        self.assertEqual(self.notices.await_count, 1)

    async def test_credited_notice_names_the_amount_and_the_order(self) -> None:
        reward = ReferralReward(amount=12_500, order_id=7)
        text = credited_text(reward)
        self.assertIn("#7", text)
        self.assertIn(format_toman(12_500), text)


class ReverseTests(RewardCase):
    async def test_void_inside_the_wait_cancels_the_reward_without_money(self) -> None:
        await self.reward(1)
        async with self.Session() as session:
            await reverse_order_reward(session, 1, reason="void", refunded=True, now=NOW)
        self.assertEqual(await self.mature(NOW + timedelta(days=5)), 0)
        self.assertEqual([r.status for r in await self.rewards()], ["cancelled"])
        self.assertEqual(await self.wallet(), 0)

    async def test_cancellation_without_refund_inside_the_wait_also_cancels(self) -> None:
        await self.reward(1)
        async with self.Session() as session:
            await reverse_order_reward(session, 1, reason="cancel", refunded=False, now=NOW)
        self.assertEqual([r.status for r in await self.rewards()], ["cancelled"])

    async def test_refund_after_credit_takes_it_back_once_and_records_the_shortfall(self) -> None:
        await self.reward(1)
        await self.mature(NOW + timedelta(days=4))
        async with self.Session() as session:
            wallet = await session.scalar(select(ShopWallet).where(ShopWallet.user_id == REFERRER))
            wallet.balance = 4_000  # the referrer spent part of it
            await session.commit()
            await reverse_order_reward(session, 1, reason="void", refunded=True, now=NOW)
            await reverse_order_reward(session, 1, reason="void", refunded=True, now=NOW)
        [reward] = await self.rewards()
        self.assertEqual((reward.status, reward.reversed_amount, reward.unrecoverable_amount), ("reversed", 4_000, 6_000))
        self.assertEqual(await self.wallet(), 0)

    async def test_cancellation_without_refund_after_credit_keeps_the_reward(self) -> None:
        await self.reward(1)
        await self.mature(NOW + timedelta(days=4))
        async with self.Session() as session:
            await reverse_order_reward(session, 1, reason="cancel", refunded=False, now=NOW)
        self.assertEqual([r.status for r in await self.rewards()], ["available"])
        self.assertEqual(await self.wallet(), 10_000)

    async def test_cancelling_a_service_touches_only_the_current_periods_rewards(self) -> None:
        # Order 1 bought the service, 2 and 3 renewed it; the cancellation pays back the period 3 opened.
        async with self.Session() as session:
            session.add(UserService(id=40, bot_user_id=BUYER, plan_id=3, pg_user_id=700, pg_username="svc",
                                    remark="order:1", shop_id=SHOP_A))
            await session.flush()
            for order_id in (2, 3):
                (await session.get(Order, order_id)).service_id = 40
            await session.commit()
        for order_id in (1, 2, 3):
            await self.reward(order_id)
        async with self.Session() as session:
            self.assertEqual(await reverse_service_rewards(session, 40, reason="cancel", refunded=True), 1)
        statuses = {int(r.order_id): r.status for r in await self.rewards()}
        self.assertEqual(statuses, {1: "pending", 2: "pending", 3: "cancelled"})


class PayoutRecheckTests(RewardCase):
    """The payout checks the purchase again, so a failed cancellation step never pays out."""

    async def add_service(self, *, renewals: tuple[int, ...] = (), **values) -> None:
        async with self.Session() as session:
            session.add(UserService(id=40, bot_user_id=BUYER, plan_id=3, pg_user_id=700, pg_username="svc",
                                    remark="order:1", shop_id=SHOP_A, **values))
            await session.flush()
            for order_id in renewals:
                (await session.get(Order, order_id)).service_id = 40
            await session.commit()

    async def set_service(self, **values) -> None:
        async with self.Session() as session:
            service = await session.get(UserService, 40)
            for key, value in values.items():
                setattr(service, key, value)
            await session.commit()

    async def statuses(self) -> dict[int, str]:
        return {int(r.order_id): r.status for r in await self.rewards()}

    async def test_void_whose_reversal_failed_is_not_paid_later(self) -> None:
        await self.reward(1)
        await self.update_order(1, status=OrderStatus.CANCELLED.value)  # what a void does to the order
        async with self.Session() as session:
            with patch("app.services.referral_rewards.reverse_order_reward",
                       AsyncMock(side_effect=sa.exc.OperationalError("stmt", {}, Exception("connection lost")))):
                await reverse_after_void(session, order_id=1, reason="void")
        self.assertEqual(await self.statuses(), {1: "pending"})
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 0)
        self.assertEqual(await self.statuses(), {1: "cancelled"})
        self.assertEqual(await self.wallet(), 0)
        self.notices.assert_not_awaited()

    async def test_reward_of_a_missing_order_is_not_paid(self) -> None:
        await self.reward(1)
        async with self.Session() as session:
            await session.execute(sa.delete(Order).where(Order.id == 1))
            await session.commit()
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 0)
        self.assertEqual(await self.statuses(), {1: "cancelled"})

    async def test_cancelled_service_cancels_its_current_period_and_pays_older_periods(self) -> None:
        await self.add_service(renewals=(2, 3))
        for order_id in (1, 2, 3, 4):
            await self.reward(order_id)
        await self.set_service(is_cancelled=True)  # the cancellation's own reversal step never ran
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 3)
        self.assertEqual(await self.statuses(), {1: "available", 2: "available", 3: "cancelled", 4: "available"})
        self.assertEqual(await self.wallet(), 30_000)

    async def test_cancelled_purchase_service_cancels_the_purchase_reward(self) -> None:
        await self.add_service(is_cancelled=True)
        await self.reward(1)
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 0)
        self.assertEqual(await self.statuses(), {1: "cancelled"})

    async def test_reward_waits_while_a_cancellation_is_being_decided(self) -> None:
        await self.add_service(cancellation_pending=True)
        await self.reward(1)
        await self.reward(2)
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 1)
        self.assertEqual(await self.statuses(), {1: "pending", 2: "available"})
        await self.set_service(cancellation_pending=False)
        self.assertEqual(await self.mature(NOW + timedelta(days=5)), 1)
        self.assertEqual(await self.statuses(), {1: "available", 2: "available"})
        self.assertEqual(await self.wallet(), 20_000)

    async def test_another_customers_service_with_the_same_remark_does_not_block_the_reward(self) -> None:
        async with self.Session() as session:
            session.add(UserService(id=41, bot_user_id=STRANGER, plan_id=3, pg_user_id=701, pg_username="other",
                                    remark="order:1", shop_id=SHOP_B, is_cancelled=True))
            await session.commit()
        await self.reward(1)
        self.assertEqual(await self.mature(NOW + timedelta(days=4)), 1)
        self.assertEqual(await self.wallet(), 10_000)


class MigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = ROOT / "alembic/versions/0156_referral_rewards.py"
        spec = importlib.util.spec_from_file_location("referral_rewards_migration", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            for step in (module.upgrade, module.upgrade):
                with Operations.context(MigrationContext.configure(conn)):
                    step()
            self.assertTrue(sa.inspect(conn).has_table("referral_rewards"))
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("referral_rewards"))


if __name__ == "__main__":
    unittest.main()
