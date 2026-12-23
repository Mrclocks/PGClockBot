"""A hand sale's deposit gives one service or one renewal, also when the panel's answer is lost."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from app.db.models import DepositRecord, Plan, ShopStaffAction, UserService
from app.services import deposit_ledger as ledger
from app.services.deposit_delivery import CHECK, DELIVERED, DELIVERING, DeliveryRequest, allow_retry, deliver
from app.services.deposit_matching import DepositEvidence
from tests.test_deposit_ledger import ACTOR, AMOUNT_PAID, BUYER, OTHER, SHOP, STRANGER, DepositCase, key

STAFF = {"role": "reseller", "permissions": ["deposits", "customer_services"], "bot_user_id": SHOP, "pg_user_actions": {"create": True, "update": True}}
PROVISION = "app.services.deposit_delivery.admin_provision_service"
RENEW = "app.services.deposit_delivery.admin_renew_service"


class DeliveryTests(DepositCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        notices = patch("app.services.deposit_delivery.notify_customers", AsyncMock())
        self.notify = notices.start()
        self.addCleanup(notices.stop)
        await self.make_customers()
        async with self.Session() as session:
            session.add(Plan(id=1, name="p", price=1, owner_reseller_id=SHOP, is_active=True))
            await session.flush()
            session.add_all([
                UserService(id=11, bot_user_id=BUYER, plan_id=1, pg_username="mine", shop_id=SHOP),
                UserService(id=12, bot_user_id=STRANGER, pg_username="theirs", shop_id=OTHER),
            ])
            record = await ledger.register_deposit(
                session, SHOP, ledger.ManualDeposit(DepositEvidence(amount=AMOUNT_PAID, tracking_number="123456"), "new"),
                actor=ACTOR, request_key=key("a"), reuse=None,
            )
            await session.commit()
            self.record_id = int(record.id)

    async def run_delivery(self, request: DeliveryRequest, staff: dict = STAFF) -> int:
        async with self.Session() as session:
            return await deliver(session, staff, SHOP, self.record_id, request, actor=ACTOR)

    async def record(self) -> DepositRecord:
        async with self.Session() as session:
            return await session.get(DepositRecord, self.record_id)

    async def test_two_taps_create_one_service(self) -> None:
        started = asyncio.Event()

        async def slow(*_args, **_kw):
            started.set()
            await asyncio.sleep(0.2)
            return SimpleNamespace(id=11, pg_user_id=70, pg_username="new")

        with patch(PROVISION, AsyncMock(side_effect=slow)) as create:
            first = asyncio.create_task(self.run_delivery(DeliveryRequest(BUYER, plan_id=1)))
            await asyncio.wait_for(started.wait(), 5)
            with self.assertRaises(ledger.DepositError):
                await self.run_delivery(DeliveryRequest(BUYER, plan_id=1))
            self.assertEqual(await first, 11)
            with self.assertRaises(ledger.DepositError):
                await self.run_delivery(DeliveryRequest(BUYER, plan_id=1))
        create.assert_awaited_once()
        record = await self.record()
        self.assertEqual((record.delivery_status, record.service_id), (DELIVERED, 11))

    async def test_a_renewal_tells_the_customer(self) -> None:
        with patch(RENEW, AsyncMock()) as renew:
            await self.run_delivery(DeliveryRequest(BUYER, service_id=11))
        renew.assert_awaited_once()
        self.notify.assert_awaited_once()
        self.assertEqual((await self.record()).service_id, 11)

    async def test_another_shops_service_or_customer_is_never_touched(self) -> None:
        with patch(RENEW, AsyncMock()) as renew, patch(PROVISION, AsyncMock()) as create:
            for request in (DeliveryRequest(BUYER, service_id=12), DeliveryRequest(STRANGER, service_id=12),
                            DeliveryRequest(STRANGER, plan_id=1)):
                with self.subTest(request=request), self.assertRaises(ValueError):
                    await self.run_delivery(request)
            with self.assertRaises(ledger.DepositError):
                await self.run_delivery(DeliveryRequest(BUYER, service_id=11), STAFF | {"permissions": ["deposits"]})
        renew.assert_not_awaited()
        create.assert_not_awaited()
        self.assertIsNone((await self.record()).delivery_status)

    async def test_a_lost_answer_waits_for_a_person(self) -> None:
        request = DeliveryRequest(BUYER, plan_id=1)
        with patch(PROVISION, AsyncMock(side_effect=TimeoutError("secret detail"))) as create:
            with self.assertRaises(ledger.DepositError) as refused:
                await self.run_delivery(request)
            self.assertNotIn("secret", str(refused.exception))
            self.assertEqual((await self.record()).delivery_status, CHECK)
            with self.assertRaises(ledger.DepositError):
                await self.run_delivery(request)
        create.assert_awaited_once()
        async with self.Session() as session:
            await allow_retry(session, SHOP, self.record_id, reason="در پنل نبود", actor=ACTOR)
        with patch(PROVISION, AsyncMock(return_value=SimpleNamespace(id=11, pg_user_id=70, pg_username="new"))):
            self.assertEqual(await self.run_delivery(request), 11)
        async with self.Session() as session:
            actions = set(await session.scalars(select(ShopStaffAction.action)))
        self.assertLessEqual({"deposit_delivery_reset", "deposit_deliver"}, actions)

    async def test_a_running_delivery_is_not_reopened_but_an_abandoned_one_is(self) -> None:
        async def set_claim(age: timedelta) -> None:
            async with self.Session() as session:
                now = await session.scalar(select(DepositRecord.created_at).where(DepositRecord.id == self.record_id))
                await session.execute(update(DepositRecord).values(delivery_status=DELIVERING, delivery_at=now - age))
                await session.commit()

        await set_claim(timedelta())
        async with self.Session() as session:
            with self.assertRaises(ledger.DepositError):
                await allow_retry(session, SHOP, self.record_id, reason="دلیل", actor=ACTOR)
        await set_claim(timedelta(hours=1))
        async with self.Session() as session:
            with self.assertRaises(ledger.DepositError):
                await allow_retry(session, OTHER, self.record_id, reason="دلیل", actor=ACTOR)
        async with self.Session() as session:
            await allow_retry(session, SHOP, self.record_id, reason="دلیل", actor=ACTOR)
        self.assertIsNone((await self.record()).delivery_status)

    async def test_a_deposit_is_not_released_while_its_service_is_being_made(self) -> None:
        async def release() -> None:
            async with self.Session() as session:
                await ledger.release_deposit(session, SHOP, self.record_id, reason="دلیل", actor=ACTOR)
                await session.commit()

        async def release_meanwhile(*_args, **_kw):
            with self.assertRaises(ledger.DepositError):
                await release()
            return SimpleNamespace(id=11, pg_user_id=70, pg_username="new")

        with patch(PROVISION, AsyncMock(side_effect=release_meanwhile)):
            await self.run_delivery(DeliveryRequest(BUYER, plan_id=1))
        await release()
        self.assertEqual((await self.record()).status, "released")

    async def test_a_number_no_id_can_have_is_answered_as_not_found(self) -> None:
        async with self.Session() as session:
            for action in (ledger.release_deposit, allow_retry):
                with self.assertRaisesRegex(ledger.DepositError, ledger.NOT_FOUND):
                    await action(session, SHOP, 2**40, reason="دلیل", actor=ACTOR)
