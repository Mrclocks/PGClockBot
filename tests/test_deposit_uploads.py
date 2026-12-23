"""A sent receipt photo: refused when used in this shop, let through when it never was, and held for a person."""

from __future__ import annotations

from dataclasses import replace

from app.db.models import Payment
from app.services import deposit_ledger as ledger
from app.services.deposit_matching import DepositEvidence
from app.services.deposit_review import needs_person
from app.services.deposit_settings import TRACKING_KEY
from app.services.receipt_fingerprints import blocks_upload, find_duplicate_receipts, used_in_other_shop
from tests.test_deposit_ledger import ACTOR, AMOUNT_PAID, BUYER, OTHER, PHOTO, SHOP, STRANGER, DepositCase


class UploadTests(DepositCase):
    async def is_refused(self, *, user: int = BUYER, shop: int = SHOP) -> bool:
        new_id = await self.topup(photo=None, user=user, shop=shop)
        async with self.Session() as session:
            found = await find_duplicate_receipts(
                session, exclude_payment_id=new_id, file_unique_id=PHOTO.file_unique_id, sha256=PHOTO.sha256, shop_id=shop
            )
            return bool(found) and await blocks_upload(session, found, user_id=user)

    async def test_a_customers_own_rejected_receipt_can_be_sent_again(self) -> None:
        await self.topup(status="rejected")
        self.assertFalse(await self.is_refused())
        self.assertTrue(await self.is_refused(user=STRANGER))

    async def test_a_receipt_in_use_is_refused(self) -> None:
        await self.topup(status="approved")
        self.assertTrue(await self.is_refused())

    async def test_a_released_deposit_is_let_through(self) -> None:
        payment = await self.topup()
        await self.approve(payment)
        (record,) = await self.records()
        async with self.Session() as session:
            await ledger.release_deposit(session, SHOP, record.id, reason="اشتباه تأیید شد", actor=ACTOR)
            await session.commit()
        self.assertFalse(await self.is_refused())

    async def test_another_shops_receipt_only_raises_a_warning(self) -> None:
        await self.topup(shop=OTHER, user=STRANGER, status="approved")
        self.assertFalse(await self.is_refused())
        async with self.Session() as session:
            self.assertTrue(await used_in_other_shop(
                session, file_unique_id=PHOTO.file_unique_id, sha256=PHOTO.sha256, shop_id=SHOP
            ))


class AutomaticApprovalTests(DepositCase):
    async def waits(self, payment_id: int) -> bool:
        async with self.Session() as session:
            return await needs_person(session, await session.get(Payment, payment_id), SHOP)

    async def test_a_receipt_like_nothing_before_may_be_approved_automatically(self) -> None:
        self.assertFalse(await self.waits(await self.topup()))

    async def test_a_receipt_registered_by_hand_waits_for_a_person(self) -> None:
        await self.register(DepositEvidence(amount=AMOUNT_PAID, photos=(PHOTO,)))
        self.assertTrue(await self.waits(await self.topup()))

    async def test_an_equal_amount_alone_does_not_hold_a_receipt(self) -> None:
        await self.register(DepositEvidence(amount=AMOUNT_PAID, photos=(replace(PHOTO, file_unique_id="x", sha256="ef" * 32),)))
        self.assertFalse(await self.waits(await self.topup()))

    async def test_a_required_tracking_number_turns_automatic_approval_off(self) -> None:
        await self.setting(TRACKING_KEY, "1")
        self.assertTrue(await self.waits(await self.topup()))
