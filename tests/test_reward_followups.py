"""A reward or a reversal that failed after its sale or refund is finished later, exactly once."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text

from app.db.models import (
    CashbackGrant,
    Order,
    Payment,
    PointsTransaction,
    RewardFollowup,
    ServiceCancellation,
    ShopWallet,
    UserService,
)
from app.services import cashback, orders
from app.services.reward_followup_runner import run_due_followups
from app.services.reward_followups import MAX_RETRY, FollowupKind, claim_followup, open_followup, retry_delay
from app.services.service_cancellations import approve_cancellation
from tests.postgres_support import scoped_sync_engine
from tests.test_payment_voids import VoidCase

LATER = timedelta(hours=1)


class BrokenDatabase:
    """Fails the wrapped coroutine while ``broken`` is set, the way a dropped connection would."""

    def __init__(self, real) -> None:
        self.real, self.broken = real, True

    async def __call__(self, *args, **kwargs):
        if self.broken:
            raise ConnectionError("database went away")
        return await self.real(*args, **kwargs)


class FollowupCase(VoidCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.session.add_all([
            CashbackGrant(id=1, shop_id=2, user_id=4, order_id=11, base_amount=200, amount=50, status="available",
                          available_at=datetime.now(timezone.utc)),
            ShopWallet(user_id=4, reseller_id=2, balance=80),
            PointsTransaction(user_id=4, amount=5, balance_after=5, tx_type="earn", source="rule:purchase",
                              reference="11", idempotency_key="order:11:purchase", reseller_id=2),
        ])
        await self.session.commit()

    def break_call(self, module, name: str) -> BrokenDatabase:
        broken = BrokenDatabase(getattr(module, name))
        patcher = patch.object(module, name, broken)
        patcher.start()
        self.addCleanup(patcher.stop)
        return broken

    async def open_rows(self) -> list[tuple[str, int]]:
        async with self.Session() as session:
            rows = (await session.execute(select(RewardFollowup.kind, RewardFollowup.target_id))).all()
        return [tuple(row) for row in rows]

    async def run_later(self, after: timedelta = LATER) -> int:
        async with self.Session() as session:
            return await run_due_followups(session, now=datetime.now(timezone.utc) + after)

    async def points_reversed(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(
                select(func.count(PointsTransaction.id)).where(PointsTransaction.tx_type == "reverse")
            ))


class VoidFollowupTests(FollowupCase):
    async def test_a_failed_cashback_reversal_is_finished_once(self) -> None:
        broken = self.break_call(cashback, "debit_wallet")
        await self.void()
        self.assertEqual(await self.shop_balance(), 80)
        self.assertEqual(await self.open_rows(), [("order_void", 101)])
        self.assertEqual(await self.points_reversed(), 1, "the other steps still ran")

        broken.broken = False
        self.assertEqual(await self.run_later(), 1)
        self.assertEqual(await self.run_later(), 0)
        self.assertEqual(await self.shop_balance(), 30)
        self.assertEqual((await self.points_reversed(), await self.open_rows()), (1, []))

    async def test_a_void_whose_steps_succeed_leaves_nothing_behind(self) -> None:
        await self.void()
        self.assertEqual((await self.shop_balance(), await self.open_rows()), (30, []))

    async def test_a_row_is_not_repeated_while_its_request_still_works(self) -> None:
        self.break_call(cashback, "debit_wallet")
        await self.void()
        self.assertEqual(await self.run_later(timedelta(0)), 0)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(RewardFollowup.attempts)), 0)

    async def test_two_workers_do_not_take_the_same_row(self) -> None:
        now = datetime.now(timezone.utc) + LATER
        await open_followup(self.session, FollowupKind.ORDER_VOID, 101)
        await self.session.commit()
        row_id = await self.session.scalar(select(RewardFollowup.id))
        async with self.Session() as other:
            self.assertIsNotNone(await claim_followup(self.session, row_id, now=now))
            self.assertIsNone(await claim_followup(other, row_id, now=now))

    def test_the_wait_grows_and_stays_bounded(self) -> None:
        waits = [retry_delay(n) for n in range(1, 40)]
        self.assertEqual(waits, sorted(waits))
        self.assertEqual(waits[-1], MAX_RETRY)


class CancellationFollowupTests(FollowupCase):
    async def test_a_refunded_cancellation_takes_the_cashback_back_later(self) -> None:
        self.session.add(ServiceCancellation(id=1, service_id=21, user_id=4, reseller_id=2, reason="x", pg_user_id=501))
        await self.session.commit()
        broken = self.break_call(cashback, "debit_wallet")
        with patch("app.services.service_cancellations.get_pg_for_reseller", self.panel_client):
            await approve_cancellation(self.session, 1, shop_id=2, amount=100, actor="staff-1")
        self.assertEqual(await self.shop_balance(), 180)
        self.assertEqual(await self.open_rows(), [("cancellation", 21)])
        broken.broken = False
        self.assertEqual(await self.run_later(), 1)
        self.assertEqual((await self.shop_balance(), await self.open_rows()), (130, []))

    async def panel_client(self, *_args):
        return self.panel


class DeliveryFollowupTests(FollowupCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.loyalty = self.break_call(orders, "grant_after_delivery")

    async def grant(self) -> None:
        """The reward steps as delivery runs them, with the follow-up row written before."""
        order = await self.session.get(Order, 12)
        await open_followup(self.session, FollowupKind.DELIVERY, 12)
        await self.session.commit()
        with self.assertRaises(ConnectionError):  # a crash between the sale and its rewards
            await orders._settle_delivery_rewards(self.session, order, orders._reward_new_sale)
        await self.session.rollback()

    async def test_rewards_lost_in_a_crash_are_given_later(self) -> None:
        await self.grant()
        given = []

        async def record(_session, order) -> bool:
            given.append(int(order.id))
            return True

        self.loyalty.real, self.loyalty.broken = record, False
        self.assertEqual(await self.run_later(), 1)
        self.assertEqual(await self.run_later(), 0)
        self.assertEqual((given, await self.open_rows()), ([12], []))

    async def test_a_sale_undone_in_the_meantime_earns_nothing(self) -> None:
        for undo in ("order", "service"):
            with self.subTest(undo=undo):
                await self.grant()
                async with self.Session() as session:
                    order, service = await session.get(Order, 12), await session.get(UserService, 22)
                    order.service_id = 22
                    order.status = "cancelled" if undo == "order" else "delivered"
                    service.is_cancelled = undo == "service"
                    await session.commit()
                self.assertEqual(await self.run_later(), 1)  # the broken grant would raise if it ran
                self.assertEqual(await self.open_rows(), [])

    async def test_a_failing_topup_bonus_does_not_stop_the_other_rows(self) -> None:
        self.session.add(Payment(id=200, user_id=1, amount=100, method="card", status="approved", is_wallet_topup=True))
        await open_followup(self.session, FollowupKind.DELIVERY, 12)
        await open_followup(self.session, FollowupKind.TOPUP, 200)
        await self.session.commit()
        self.assertEqual(await self.run_later(), 1)
        self.assertEqual(await self.open_rows(), [("delivery", 12)])


class FollowupMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0186_reward_followups.py"
        spec = importlib.util.spec_from_file_location("reward_followups_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
            insert = text("INSERT INTO reward_followups (kind, target_id, next_at) VALUES ('topup', 1, now())")
            conn.execute(insert)
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(insert)
            migration.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("reward_followups"))
            migration.upgrade()


if __name__ == "__main__":
    unittest.main()
