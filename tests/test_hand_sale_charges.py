"""A hand sale whose answer was lost: looking it up in the panel also closes the PAYG charge taken for it."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from app.db.models import BotUser, DepositRecord, Plan, ResellerCharge, ResellerPlan, ResellerProfile, UserService
from app.services.deposit_delivery import CHECK, DELIVERED, DELIVERING, allow_retry
from app.services.hand_sale import AccountSale, SaleNotDelivered
from app.services.pasarguard import PasarGuardError
from app.services.payg_charges import ChargeStatus, resolve_review_charge
from tests.test_deposit_ledger import ACTOR, BUYER, OTHER, SHOP
from tests.test_hand_sale import PLAN, HandSaleCase

START_BALANCE = 1_000_000
PRICE_PER_GB = 1000
PLAN_COST = 50 * PRICE_PER_GB
SMALL_PLAN = 4
ACCOUNT, SERVICE = 70, 11


class ChargedSaleCase(HandSaleCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        started = patch("app.services.billing_alerts._send", AsyncMock())
        started.start()
        self.addCleanup(started.stop)
        async with self.Session() as session:
            session.add_all([
                ResellerPlan(id=1, name="payg", billing_mode="payg", price_per_gb=PRICE_PER_GB, payg_basis="traffic",
                             payg_charge_upfront=True),
                Plan(id=SMALL_PLAN, name="کوچک", price=1, owner_reseller_id=SHOP, duration_days=30, data_limit_gb=10,
                     pg_group_ids="1"),
            ])
            await session.flush()
            await session.execute(update(ResellerProfile).where(ResellerProfile.user_id == SHOP).values(
                plan_id=1, billing_mode="payg", payg_wallet_linked=True
            ))
            await session.execute(update(BotUser).where(BotUser.id == SHOP).values(wallet_balance=START_BALANCE))
            await session.commit()

    async def lose(self, sale: AccountSale = AccountSale(PLAN), *, is_late: bool = True, **deposit: str) -> int:
        """Sell while the panel's answer is lost; ``is_late`` means the panel did the work."""
        call = "create" if sale.account_id is None else "modify"
        self.panel.fail, self.panel.is_late = {call: TimeoutError()}, is_late
        with self.assertRaises(SaleNotDelivered) as lost:
            await self.sell(sale, **deposit)
        self.panel.fail = {}
        return lost.exception.record_id

    async def charges(self) -> list[ResellerCharge]:
        async with self.Session() as session:
            return list(await session.scalars(select(ResellerCharge).order_by(ResellerCharge.id)))

    async def assert_charges(self, *statuses: ChargeStatus, paid: int = PLAN_COST) -> None:
        self.assertEqual([charge.status for charge in await self.charges()], list(statuses))
        async with self.Session() as session:
            balance = await session.scalar(select(BotUser.wallet_balance).where(BotUser.id == SHOP))
        self.assertEqual(START_BALANCE - balance, paid)


class NewAccountChargeTests(ChargedSaleCase):
    async def test_an_account_found_in_the_panel_closes_its_charge(self) -> None:
        record_id = await self.lose()
        await self.assert_charges(ChargeStatus.REVIEW)
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED)
        async with self.Session() as session:
            charge_id = (await self.charges())[0].id
            self.assertFalse(await resolve_review_charge(session, charge_id, applied=False, actor="owner"))
        await self.assert_charges(ChargeStatus.SETTLED)

    async def test_an_account_that_is_not_there_keeps_the_charge_for_the_next_try(self) -> None:
        record_id = await self.lose(is_late=False)
        self.assertFalse(await self.check(record_id))
        await self.assert_charges(ChargeStatus.REVIEW)
        await self.again(record_id)
        await self.assert_charges(ChargeStatus.SETTLED)

    async def test_a_refused_sale_gives_the_money_back_and_opens_the_deposit(self) -> None:
        self.panel.fail = {"create": PasarGuardError("bad", status_code=422)}
        with self.assertRaises(SaleNotDelivered):
            await self.sell()
        self.assertIsNone((await self.only()).delivery_status)
        await self.assert_charges(ChargeStatus.REFUNDED, paid=0)

    async def test_a_sale_cut_off_by_a_restart_closes_its_charge(self) -> None:
        record_id = await self.lose()
        async with self.Session() as session:
            await session.execute(update(ResellerCharge).values(status=ChargeStatus.PENDING))
            await session.execute(update(DepositRecord).values(
                delivery_status=DELIVERING, delivery_at=DepositRecord.created_at - timedelta(hours=1)
            ))
            await session.commit()
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED)

    async def test_the_parents_half_of_the_charge_is_closed_with_it(self) -> None:
        record_id = await self.lose()
        (charge,) = await self.charges()
        async with self.Session() as session:
            parent = ResellerCharge(
                shop_id=OTHER, event="create", status=ChargeStatus.REVIEW, request_key=charge.request_key, amount=1,
                idempotency_key="parent",
            )
            session.add(parent)
            await session.flush()
            await session.execute(
                update(ResellerCharge).where(ResellerCharge.id == charge.id).values(linked_charge_id=parent.id)
            )
            await session.commit()
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED, ChargeStatus.SETTLED)

    async def test_two_open_charges_of_one_sale_are_left_to_the_owner(self) -> None:
        record_id = await self.lose(is_late=False)
        self.assertFalse(await self.check(record_id))
        self.panel.fail, self.panel.is_late = {"create": TimeoutError()}, True
        with self.assertRaises(ValueError):
            await self.again(record_id, AccountSale(SMALL_PLAN))
        self.panel.fail = {}
        self.assertTrue(await self.check(record_id))
        self.assertEqual((await self.only()).delivery_status, DELIVERED)
        await self.assert_charges(ChargeStatus.REVIEW, ChargeStatus.REVIEW, paid=PLAN_COST + 10 * PRICE_PER_GB)

    async def test_charges_of_another_sale_and_another_shop_stay_open(self) -> None:
        record_id = await self.lose()
        key = (await self.charges())[0].request_key
        async with self.Session() as session:
            for shop_id, request_key in ((SHOP, f"hand-sale:{record_id}0:{PLAN}"), (OTHER, key)):
                session.add(ResellerCharge(
                    shop_id=shop_id, event="create", status=ChargeStatus.REVIEW, request_key=request_key, amount=1,
                    idempotency_key=f"{shop_id}:{request_key}",
                ))
            await session.commit()
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED, ChargeStatus.REVIEW, ChargeStatus.REVIEW)


class RenewalChargeTests(ChargedSaleCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel.add(ACCOUNT, "ali_1")

    async def add_service(self) -> None:
        async with self.Session() as session:
            session.add(UserService(
                id=SERVICE, bot_user_id=BUYER, pg_username="ali_1", pg_user_id=ACCOUNT, shop_id=SHOP, subscription_token="t"
            ))
            await session.commit()

    async def test_a_renewal_proved_by_its_end_date_closes_its_charge(self) -> None:
        record_id = await self.lose(AccountSale(PLAN, ACCOUNT))
        await self.assert_charges(ChargeStatus.REVIEW)
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED)

    async def test_a_bot_customers_renewal_closes_its_charge(self) -> None:
        await self.add_service()
        record_id = await self.lose(AccountSale(PLAN, ACCOUNT))
        self.assertEqual((await self.only()).delivery_status, CHECK)
        await self.assert_charges(ChargeStatus.REVIEW)
        self.assertTrue(await self.check(record_id))
        await self.assert_charges(ChargeStatus.SETTLED)

    async def test_a_renewal_tried_again_on_a_persons_word_is_charged_anew(self) -> None:
        for is_customer in (False, True):
            with self.subTest(is_customer=is_customer):
                if is_customer:
                    await self.add_service()
                before = len(await self.charges())
                record_id = await self.lose(
                    AccountSale(PLAN, ACCOUNT), request="ab"[is_customer], tracking=f"55555{int(is_customer)}"
                )
                async with self.Session() as session:
                    await allow_retry(session, SHOP, record_id, reason="در پنل نبود", actor=ACTOR)
                with patch("app.services.deposit_delivery.notify_customers", AsyncMock()):
                    await self.again(record_id, AccountSale(PLAN, ACCOUNT))
                statuses = [charge.status for charge in (await self.charges())[before:]]
                self.assertEqual(statuses, [ChargeStatus.REVIEW, ChargeStatus.SETTLED])

    async def test_a_bot_customers_renewal_tried_again_is_charged_once(self) -> None:
        await self.add_service()
        record_id = await self.lose(AccountSale(PLAN, ACCOUNT), is_late=False)
        self.assertFalse(await self.check(record_id))
        with patch("app.services.deposit_delivery.notify_customers", AsyncMock()):
            await self.again(record_id, AccountSale(PLAN, ACCOUNT))
        await self.assert_charges(ChargeStatus.SETTLED)
