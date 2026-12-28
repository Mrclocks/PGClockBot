"""An application fee is never kept when the applicant does not get a shop for it."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Base,
    BotUser,
    Order,
    Payment,
    ResellerApplication,
    ResellerPlan,
    ResellerProfile,
    WalletTransaction,
)
from app.services import reseller_application_notify as notify
from app.services.orders import fulfill_paid_order
from app.services.org_principals import bind_reseller_profile_principal, ensure_owner_principal
from app.services.resellers import create_application, reject_application
from tests.postgres_support import scoped_async_engine

APPLICANT = 9
FEE = 500_000


class ApplicationCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=APPLICANT, telegram_id=99, referral_code="u9", role="user", wallet_balance=0),
                ResellerPlan(id=1, name="p", billing_mode="fixed", price=FEE, included_gb=50, is_active=True),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def seed(self, *, app: str, order: str, paid: bool = True) -> None:
        async with self.Session() as session:
            session.add(Order(id=81, user_id=APPLICANT, amount=FEE, status=order, note="reseller_app:1"))
            await session.flush()
            session.add(ResellerApplication(id=1, user_id=APPLICANT, plan_id=1, status=app, order_id=81))
            if paid:
                session.add(Payment(user_id=APPLICANT, order_id=81, amount=FEE, method="card", status="approved"))
            await session.commit()

    async def state(self) -> tuple[int, str, str]:
        async with self.Session() as session:
            return (
                int((await session.get(BotUser, APPLICANT)).wallet_balance),
                (await session.get(ResellerApplication, 1)).status,
                (await session.get(Order, 81)).status,
            )

    async def reject(self) -> int:
        async with self.Session() as session:
            return await reject_application(session, await session.get(ResellerApplication, 1), reviewer_tg=1)


class RejectionRefundTests(ApplicationCase):
    async def test_rejecting_a_paid_application_returns_the_fee_once(self) -> None:
        await self.seed(app="awaiting_approval", order="delivered")
        self.assertEqual(await self.reject(), FEE)
        self.assertEqual(await self.state(), (FEE, "rejected", "cancelled"))
        with self.assertRaises(ValueError):
            await self.reject()
        self.assertEqual((await self.state())[0], FEE)

    async def test_two_rejections_at_once_return_the_fee_once(self) -> None:
        await self.seed(app="awaiting_approval", order="delivered")
        results = await asyncio.gather(self.reject(), self.reject(), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(WalletTransaction.id))), 1)
        self.assertEqual((await self.state())[0], FEE)

    async def test_rejecting_an_unpaid_application_moves_no_money(self) -> None:
        await self.seed(app="pending_payment", order="pending", paid=False)
        self.assertEqual(await self.reject(), 0)
        self.assertEqual(await self.state(), (0, "rejected", "cancelled"))

    async def test_an_application_being_activated_cannot_be_rejected(self) -> None:
        await self.seed(app="provisioning", order="delivered")
        with self.assertRaises(ValueError):
            await self.reject()
        self.assertEqual(await self.state(), (0, "provisioning", "delivered"))

    async def test_the_applicant_reads_that_the_fee_came_back(self) -> None:
        with patch.object(notify, "notify_payer", AsyncMock(return_value=True)) as send:
            await notify.tell_applicant_rejected(AsyncMock(), APPLICANT, refunded=FEE)
            await notify.tell_applicant_rejected(AsyncMock(), APPLICANT)
        paid, unpaid = (call.kwargs["body"] for call in send.await_args_list)
        self.assertIn("کیف پول", paid)
        self.assertNotIn("کیف پول", unpaid)


class PaidTooLateTests(ApplicationCase):
    async def pay(self) -> Order:
        async with self.Session() as session:
            return await fulfill_paid_order(session, await session.get(Order, 81))

    async def test_a_fee_paid_after_the_application_was_cancelled_comes_back(self) -> None:
        await self.seed(app="cancelled", order="paid")
        self.assertEqual((await self.pay()).status, "cancelled")
        self.assertEqual(await self.state(), (FEE, "cancelled", "cancelled"))

    async def test_a_fee_paid_after_the_application_was_rejected_comes_back(self) -> None:
        await self.seed(app="rejected", order="paid")
        self.assertEqual((await self.pay()).status, "cancelled")
        self.assertEqual(await self.state(), (FEE, "rejected", "cancelled"))

    async def test_a_fee_paid_by_someone_who_already_has_a_shop_comes_back(self) -> None:
        await self.seed(app="pending_payment", order="paid")
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=APPLICANT, is_active=True, pg_admin_username="shop9"))
            await session.commit()
        await self.pay()
        self.assertEqual(await self.state(), (FEE, "cancelled", "cancelled"))


class ConcurrencyTests(ApplicationCase):
    async def test_two_taps_at_once_open_one_application(self) -> None:
        async def apply() -> None:
            async with self.Session() as session:
                user = await session.get(BotUser, APPLICANT)
                await create_application(session, user=user, plan=await session.get(ResellerPlan, 1))

        results = await asyncio.gather(apply(), apply(), return_exceptions=True)
        self.assertEqual([type(r) for r in results if r is not None], [ValueError])
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(ResellerApplication.id))), 1)
            self.assertEqual(await session.scalar(select(func.count(Order.id))), 1)

    async def test_an_owner_made_between_the_two_reads_is_used(self) -> None:
        async with self.Session() as session:
            owner_id = int((await ensure_owner_principal(session)).id)
            await session.commit()
        async with self.Session() as session:
            with patch("app.services.org_principals.get_active_owner", AsyncMock(return_value=None)):
                self.assertEqual(int((await ensure_owner_principal(session)).id), owner_id)

    async def test_the_first_requests_of_a_shop_share_one_principal(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(id=3, user_id=APPLICANT, is_active=True, setup_completed_at=datetime.now(timezone.utc)))
            await session.commit()

        async def bind(session: AsyncSession) -> int | None:
            async with session:
                row = await bind_reseller_profile_principal(session, await session.get(ResellerProfile, 3))
                await session.commit()
                return row and int(row.id)

        ids = await asyncio.gather(*(bind(self.Session()) for _ in range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertIsNotNone(ids[0])


if __name__ == "__main__":
    unittest.main()
