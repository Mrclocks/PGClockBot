"""What a low trust score changes: nothing until the shop turns it on, then only in that shop."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa

from app.config import get_settings
from app.db.models import BotUser, BotUserShop, CustomerTrustEvent, Order, Payment, PaymentReceiptFingerprint, ResellerSetting, Setting
from app.services import receipts
from app.services.orders import create_wallet_topup, reject_payment, start_method_payment
from app.services.payment_limits import PaymentLimitError
from app.services.receipt_reject_reasons import get_reason
from app.services.staff_audit import ACTOR_SHOP_OWNER, StaffActor
from app.services.trust_limits import METHOD_CLOSED_TEXT, holds_receipt
from app.services.trust_settings import AUTO_BLOCK_KEY, ENFORCE_KEY
from tests.postgres_support import PostgresTestCase

SHOP, OTHER, BUYER = 41, 42, 7


class TrustLimitTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.next_id = 100
        async with self.Session() as session:
            session.add_all([
                BotUser(id=shop, telegram_id=1000 + shop, referral_code=f"s{shop}", role="reseller") for shop in (SHOP, OTHER)
            ])
            await session.flush()
            session.add(BotUser(id=BUYER, telegram_id=107, referral_code="b", role="user", reseller_id=SHOP))
            await session.commit()

    async def turn_on(self, key: str, shop: int | None = SHOP, value: str = "1") -> None:
        async with self.Session() as session:
            session.add(Setting(key=key, value=value) if shop is None
                        else ResellerSetting(reseller_user_id=shop, key=key, value=value))
            await session.commit()

    async def score(self, delta: int, *, kind: str = "manual", shop: int | None = SHOP) -> None:
        async with self.Session() as session:
            for _ in range(-(-abs(delta) // 50)):
                session.add(CustomerTrustEvent(
                    user_id=BUYER, shop_id=shop, kind=kind, delta=max(-50, delta), title="t", actor="a"
                ))
            await session.commit()

    async def topup(self, method: str = "card", shop: int | None = SHOP) -> Payment:
        async with self.Session() as session:
            return await create_wallet_topup(session, BUYER, 50_000, method=method, wallet_shop_id=shop)

    async def order_payment(self, method: str = "card") -> Payment:
        self.next_id += 1
        async with self.Session() as session:
            order = Order(id=self.next_id, user_id=BUYER, amount=10, status="pending", reseller_id=SHOP)
            session.add(order)
            await session.commit()
            with patch("app.services.orders._require_checkout_contact", AsyncMock()):
                return await start_method_payment(session, order, BUYER, method)

    async def test_nothing_changes_until_the_shop_turns_it_on(self) -> None:
        await self.score(-100)
        self.assertEqual((await self.topup()).status, "pending")
        self.assertEqual((await self.order_payment()).status, "pending")
        async with self.Session() as session:
            self.assertFalse(await holds_receipt(session, SHOP, BUYER))

    async def test_a_risky_customer_cannot_start_a_receipt_payment_but_can_use_a_gateway(self) -> None:
        await self.turn_on(ENFORCE_KEY)
        await self.score(-50)
        for method in ("card", "crypto", "gateway"):
            for start in (self.topup, self.order_payment):
                with self.subTest(method=method, start=start.__name__), self.assertRaisesRegex(
                    PaymentLimitError, METHOD_CLOSED_TEXT
                ):
                    await start(method)
        self.assertEqual((await self.topup("psp")).status, "pending")
        self.assertEqual((await self.topup(shop=OTHER)).status, "pending", "another shop's rule and score do not apply")
        async with self.Session() as session:
            refused = await session.scalars(sa.select(Order.status).where(Order.payment_method.is_not(None)))
            self.assertEqual(refused.all(), [], "a refused method leaves the order payable")

    async def test_a_suspicious_customer_pays_by_card_but_a_person_decides(self) -> None:
        await self.turn_on(ENFORCE_KEY)
        await self.turn_on("auto_approve_payments")
        await self.turn_on("auto_approve_after_returning_only", value="0")
        payment = await self.order_payment()
        async with self.Session() as session:
            session.add(PaymentReceiptFingerprint(payment_id=payment.id, sha256=f"{payment.id:064d}"))
            await session.flush()
            self.assertTrue(await receipts._approves_at_once(session, payment, risk=None))
        await self.score(-30)
        payment = await self.order_payment()
        async with self.Session() as session:
            session.add(PaymentReceiptFingerprint(payment_id=payment.id, sha256=f"{payment.id:064d}"))
            await session.flush()
            self.assertFalse(await receipts._approves_at_once(session, payment, risk=None))

    async def test_a_low_customer_has_one_receipt_in_review_at_a_time(self) -> None:
        await self.turn_on(ENFORCE_KEY)
        async with self.Session() as session:
            session.add(Payment(id=1, user_id=BUYER, amount=10, method="card", status="pending", is_wallet_topup=True,
                                wallet_shop_id=SHOP, receipt_file_id="photo"))
            await session.commit()
        payment = await self.topup()

        async def refusal() -> str | None:
            async with self.Session() as session:
                fresh = await session.get(Payment, payment.id)
                return await receipts._review_room_refusal(session, fresh, shop_id=SHOP)

        self.assertIsNone(await refusal())
        await self.score(-30)
        self.assertIn("رسید قبلی شما", await refusal() or "")

    async def reject_as_fake(self, shop: int | None = SHOP) -> None:
        self.next_id += 1
        async with self.Session() as session:
            payment = Payment(id=self.next_id, user_id=BUYER, amount=10, method="card", status="pending",
                              is_wallet_topup=True, wallet_shop_id=shop, receipt_file_id="photo")
            session.add(payment)
            await session.commit()
            actor = StaffActor(shop_id=shop, kind=ACTOR_SHOP_OWNER, user_id=SHOP, label="مالک")
            reason = await get_reason(session, shop, "s.fake")
            await reject_payment(session, payment, 0, reason=reason, actor=actor, sync_review_cards=False)

    async def blocked(self) -> tuple[bool, list[int | None]]:
        async with self.Session() as session:
            shops = await session.scalars(sa.select(BotUserShop.shop_id).where(BotUserShop.is_blocked))
            return (await session.get(BotUser, BUYER)).is_blocked, list(shops)

    async def test_two_fakes_block_in_that_shop_only_and_only_when_on(self) -> None:
        await self.reject_as_fake()
        await self.reject_as_fake()
        self.assertEqual(await self.blocked(), (False, []))
        await self.turn_on(AUTO_BLOCK_KEY)
        await self.reject_as_fake()
        self.assertEqual(await self.blocked(), (False, [SHOP]))

    async def test_fakes_far_apart_do_not_block(self) -> None:
        await self.turn_on(AUTO_BLOCK_KEY)
        async with self.Session() as session:
            session.add(CustomerTrustEvent(user_id=BUYER, shop_id=SHOP, kind="fake", delta=-1, title="t", actor="a",
                                           created_at=datetime.now(timezone.utc) - timedelta(days=91)))
            await session.commit()
        await self.reject_as_fake()
        self.assertEqual(await self.blocked(), (False, []))
        await self.reject_as_fake()
        self.assertEqual(await self.blocked(), (False, [SHOP]))

    async def test_an_admin_whose_role_is_not_stored_yet_is_never_blocked(self) -> None:
        await self.turn_on(AUTO_BLOCK_KEY, None)
        with patch.object(get_settings(), "admin_ids", [107]):
            await self.reject_as_fake(None)
            await self.reject_as_fake(None)
        self.assertEqual(await self.blocked(), (False, []))

    async def test_two_fakes_at_the_same_moment_still_block(self) -> None:
        await self.turn_on(AUTO_BLOCK_KEY)
        await asyncio.gather(self.reject_as_fake(), self.reject_as_fake())
        self.assertEqual(await self.blocked(), (False, [SHOP]))

    async def test_the_platforms_block_is_for_the_account_and_never_for_staff(self) -> None:
        await self.turn_on(AUTO_BLOCK_KEY, None)
        await self.reject_as_fake(None)
        self.assertEqual(await self.blocked(), (False, []))
        async with self.Session() as session:
            await session.execute(sa.update(BotUser).where(BotUser.id == BUYER).values(role="reseller"))
            await session.commit()
        await self.reject_as_fake(None)
        self.assertEqual(await self.blocked(), (False, []))
        async with self.Session() as session:
            await session.execute(sa.update(BotUser).where(BotUser.id == BUYER).values(role="user"))
            await session.commit()
        await self.reject_as_fake(None)
        self.assertEqual(await self.blocked(), (True, []))
