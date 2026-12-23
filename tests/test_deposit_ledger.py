"""One bank deposit is used once: by the bot, by support staff, or by both at the same moment."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import (
    BotUser,
    DepositImage,
    DepositRecord,
    Payment,
    PaymentReceiptFingerprint,
    PaymentSettlement,
    PaymentStatus,
    ResellerSetting,
    ShopStaffAction,
)
from app.services import deposit_ledger as ledger
from app.services.deposit_matching import AMOUNT, FILE, NUMBER, WAITING, DepositEvidence, ReceiptMarks, find_matches
from app.services.deposit_review import allow_reuse, load_review, save_facts
from app.services.order_purge import _delete_payments
from app.services.orders import approve_payment
from app.services.payment_settlement import settle_and_approve
from app.services.staff_audit import ACTOR_SHOP_OWNER, StaffActor
from app.services.user_purge import purge_user_references
from tests.postgres_support import PostgresTestCase, add_shop_users, scoped_sync_engine

SHOP, OTHER, BUYER, STRANGER = 41, 42, 7, 8
ACTOR = StaffActor(shop_id=SHOP, kind=ACTOR_SHOP_OWNER, user_id=SHOP, label="مالک")
PHOTO = ReceiptMarks("tg-1", "ab" * 32)
AMOUNT_PAID = 250_000
NUMBERED = DepositEvidence(amount=AMOUNT_PAID, tracking_number="123456", paid_on=date(2026, 12, 1))
ROOT = Path(__file__).resolve().parents[1]


def key(char: str) -> str:
    return char * 32


class DepositCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER, BUYER, STRANGER)
        self.next_id = 100
        cards = patch("app.services.orders._sync_payment_review_messages", AsyncMock())
        cards.start()
        self.addCleanup(cards.stop)

    async def make_customers(self) -> None:
        """Turn the two customers into real ones: one of each shop."""
        async with self.Session() as session:
            for customer, shop in ((BUYER, SHOP), (STRANGER, OTHER)):
                await session.execute(sa.update(BotUser).where(BotUser.id == customer).values(role="user", reseller_id=shop))
            await session.commit()

    async def topup(
        self, *, shop: int | None = SHOP, photo: ReceiptMarks | None = PHOTO, user: int = BUYER,
        method: str = "card", receipt: str = "file", status: str = "pending", amount: int = AMOUNT_PAID,
    ) -> int:
        self.next_id += 1
        async with self.Session() as session:
            session.add(Payment(
                id=self.next_id, user_id=user, amount=amount, method=method, status=status, is_wallet_topup=True,
                wallet_shop_id=shop, receipt_file_id=receipt,
            ))
            await session.flush()
            if photo:
                session.add(PaymentReceiptFingerprint(
                    payment_id=self.next_id, file_unique_id=photo.file_unique_id, sha256=photo.sha256,
                    signature=photo.signature,
                ))
            await session.commit()
        return self.next_id

    async def approve(self, payment_id: int, **kwargs) -> None:
        async with self.Session() as session:
            await approve_payment(session, await session.get(Payment, payment_id), 0, **({"actor": ACTOR} | kwargs))

    async def status(self, payment_id: int) -> str:
        async with self.Session() as session:
            return await session.scalar(sa.select(Payment.status).where(Payment.id == payment_id))

    async def records(self) -> list[DepositRecord]:
        async with self.Session() as session:
            return list(await session.scalars(sa.select(DepositRecord).order_by(DepositRecord.id)))

    async def register(self, evidence: DepositEvidence = NUMBERED, *, shop: int | None = SHOP, request: str = "a", **kwargs):
        async with self.Session() as session:
            record = await ledger.register_deposit(
                session, shop, ledger.ManualDeposit(evidence, "new"), actor=replace(ACTOR, shop_id=shop),
                request_key=key(request), **kwargs,
            )
            await session.commit()
            return record

    async def setting(self, name: str, value: str, shop: int = SHOP) -> None:
        async with self.Session() as session:
            session.add(ResellerSetting(reseller_user_id=shop, key=name, value=value))
            await session.commit()

    async def matches(self, evidence: DepositEvidence, *, shop: int | None = SHOP, **kwargs) -> list[tuple[str, int]]:
        async with self.Session() as session:
            found = await find_matches(session, shop, evidence, **kwargs)
            return [(m.kind, int(m.record.id) if m.record else int(m.payment_id)) for m in found]


class ApprovalTests(DepositCase):
    async def test_an_approved_receipt_is_written_down_with_its_photo(self) -> None:
        payment = await self.topup()
        await self.approve(payment)
        (record,) = await self.records()
        self.assertEqual(
            (record.shop_id, record.source, record.status, record.amount, record.payment_ref, record.actor),
            (SHOP, "bot", "used", AMOUNT_PAID, payment, "مالک"),
        )
        self.assertEqual(await self.matches(DepositEvidence(photos=(PHOTO,))), [(FILE, record.id)])

    async def test_a_receipt_sold_by_hand_cannot_be_approved_in_the_bot(self) -> None:
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        payment = await self.topup()
        with self.assertRaisesRegex(ledger.DepositAlreadyUsed, "ثبت دستی"):
            await self.approve(payment)
        self.assertEqual(await self.status(payment), PaymentStatus.PENDING.value)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(sa.text("SELECT count(*) FROM wallet_transactions")), 0)

    async def test_a_receipt_approved_in_the_bot_cannot_be_registered_by_hand(self) -> None:
        await self.approve(await self.topup())
        with self.assertRaises(ledger.DepositAlreadyUsed):
            await self.register(replace(NUMBERED, photos=(PHOTO,)))

    async def test_two_approvals_at_the_same_moment_use_a_deposit_once(self) -> None:
        payments = [await self.topup(user=user) for user in (BUYER, STRANGER, BUYER)]
        results = await asyncio.gather(*(self.approve(p) for p in payments), return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 1, results)
        self.assertEqual(sum(isinstance(result, ledger.DepositAlreadyUsed) for result in results), 2)
        self.assertEqual(len(await self.records()), 1)

    async def test_an_approval_and_a_hand_sale_at_the_same_moment_use_a_deposit_once(self) -> None:
        payment = await self.topup()
        results = await asyncio.gather(
            self.approve(payment), self.register(replace(NUMBERED, photos=(PHOTO,))), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(result, ledger.DepositAlreadyUsed) for result in results), 1, results)
        self.assertEqual(len([r for r in await self.records() if r.status == "used"]), 1)

    async def test_approving_one_payment_twice_writes_one_record(self) -> None:
        payment = await self.topup()
        await self.approve(payment)
        await self.approve(payment)
        self.assertEqual(len(await self.records()), 1)

    async def test_a_gateway_payment_is_written_down_but_never_refused(self) -> None:
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        payment = await self.topup(method="cardpay", receipt="cardpay:x:1")
        await self.approve(payment)
        self.assertEqual(await self.status(payment), PaymentStatus.APPROVED.value)
        self.assertEqual([r.source for r in await self.records()], ["manual", "bot"])

    async def test_another_shop_is_neither_blocked_nor_told(self) -> None:
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        payment = await self.topup(shop=OTHER)
        self.assertEqual(await self.matches(replace(NUMBERED, photos=(PHOTO,)), shop=OTHER, hints=True), [(WAITING, payment)])
        await self.approve(payment)
        self.assertEqual(await self.status(payment), PaymentStatus.APPROVED.value)

    async def test_the_guard_can_be_turned_off_and_the_repeat_is_marked(self) -> None:
        await self.setting("deposit_guard_enabled", "0")
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        await self.approve(await self.topup())
        self.assertIn("تکراری", (await self.records())[1].reuse_note)

    async def test_an_authorized_person_accepts_a_repeat_with_a_reason(self) -> None:
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        payment = await self.topup()
        staff = {"role": "reseller", "bot_user_id": SHOP, "permissions": ["payments"], "reseller_profile_id": 1}
        async with self.Session() as session:
            with self.assertRaisesRegex(ledger.DepositError, "دسترسی"):
                await allow_reuse(session, staff, SHOP, payment, reason="دو خرید", actor=ACTOR)
            staff["permissions"].append("deposit_override")
            with self.assertRaises(ledger.DepositError):
                await allow_reuse(session, staff, OTHER, payment, reason="دو خرید", actor=ACTOR)
            reuse = await allow_reuse(session, staff, SHOP, payment, reason="یک واریز برای دو خرید", actor=ACTOR)
            await approve_payment(session, await session.get(Payment, payment), 0, actor=ACTOR, reuse=reuse)
            logged = await session.scalar(sa.select(ShopStaffAction).where(ShopStaffAction.action == "deposit_reuse"))
        self.assertEqual(logged.reason, "یک واریز برای دو خرید")
        self.assertEqual((await self.records())[1].reuse_by, "مالک")

    async def test_a_reason_is_logged_only_when_it_let_a_repeat_through(self) -> None:
        reuse = ledger.DepositReuse(note="دو خرید", by=ACTOR)
        await self.approve(await self.topup(), reuse=reuse)
        await self.setting("deposit_tracking_required", "1")
        with self.assertRaises(ledger.DepositNeedsTracking):
            await self.approve(await self.topup(), reuse=reuse)
        async with self.Session() as session:
            actions = list(await session.scalars(sa.select(ShopStaffAction.action)))
        self.assertNotIn("deposit_reuse", actions)
        self.assertIsNone((await self.records())[0].reuse_note)

    async def test_a_payment_the_bank_confirmed_is_not_held_by_the_customers_photo(self) -> None:
        await self.register(replace(NUMBERED, photos=(PHOTO,)))
        await self.setting("deposit_tracking_required", "1")
        payment_id = await self.topup()
        async with self.Session() as session:
            settlement = PaymentSettlement(
                payment_id=payment_id, shop_owner_id=SHOP, tenant_key=SHOP, channel="card_auto", provider="generic",
                status="awaiting", amount=AMOUNT_PAID, currency="IRT", idempotency_key="cardauto:1",
            )
            session.add(settlement)
            await session.commit()
            await settle_and_approve(session, settlement, expected_amount=AMOUNT_PAID, external_ref="bank-1")
        self.assertEqual(await self.status(payment_id), "approved")
        self.assertIn("بانک", (await self.records())[1].reuse_note)

    async def test_a_failed_wallet_credit_leaves_the_deposit_free(self) -> None:
        payment = await self.topup()
        with patch("app.services.orders.credit_wallet", AsyncMock(side_effect=ValueError("x"))):
            with self.assertRaises(ValueError):
                await self.approve(payment)
        self.assertEqual([r.status for r in await self.records()], ["review"])
        await self.approve(await self.topup(user=STRANGER))

    async def test_a_required_tracking_number_is_noted_before_the_approval(self) -> None:
        await self.setting("deposit_tracking_required", "1")
        payment = await self.topup()
        with self.assertRaises(ledger.DepositNeedsTracking):
            await self.approve(payment)
        async with self.Session() as session:
            self.assertTrue((await load_review(session, SHOP, payment)).needs_tracking)
            await save_facts(session, SHOP, payment, NUMBERED, actor=ACTOR)
            await session.commit()
        await self.approve(payment)
        (record,) = await self.records()
        self.assertEqual((record.status, record.tracking_number), ("used", "123456"))

    async def test_facts_are_saved_only_for_a_waiting_payment_of_the_shop(self) -> None:
        payment = await self.topup()
        async with self.Session() as session:
            with self.assertRaises(ledger.DepositError):
                await save_facts(session, OTHER, payment, NUMBERED, actor=ACTOR)
            with self.assertRaises(ledger.DepositError):
                await load_review(session, None, payment)
        await self.approve(payment)
        async with self.Session() as session:
            with self.assertRaises(ledger.DepositError):
                await save_facts(session, SHOP, payment, NUMBERED, actor=ACTOR)


class RegisterTests(DepositCase):
    async def test_a_repeated_submit_writes_one_record(self) -> None:
        first, second = await self.register(), await self.register()
        self.assertEqual(first.id, second.id)

    async def test_the_same_number_and_amount_is_the_same_transaction(self) -> None:
        await self.register()
        for evidence in (NUMBERED, replace(NUMBERED, paid_on=None), replace(NUMBERED, card_last4="1234")):
            with self.subTest(evidence=evidence), self.assertRaises(ledger.DepositAlreadyUsed):
                await self.register(evidence, request="b")

    async def test_the_same_number_on_another_transaction_is_only_a_warning(self) -> None:
        first = await self.register()
        for request, evidence in (("b", replace(NUMBERED, amount=1000)), ("c", replace(NUMBERED, paid_on=date(2026, 12, 2)))):
            self.assertIn((NUMBER, first.id), await self.matches(evidence))
            await self.register(evidence, request=request)

    async def test_amount_alone_is_not_proof(self) -> None:
        with self.assertRaisesRegex(ledger.DepositError, "پیگیری"):
            await self.register(DepositEvidence(amount=5000))

    async def test_an_equal_amount_is_a_hint_only_when_asked_for(self) -> None:
        record = await self.register(replace(NUMBERED, paid_on=None))
        self.assertEqual(await self.matches(DepositEvidence(amount=AMOUNT_PAID)), [])
        self.assertEqual(await self.matches(DepositEvidence(amount=AMOUNT_PAID), hints=True), [(AMOUNT, record.id)])

    async def test_a_released_deposit_can_be_used_again_and_only_by_its_shop(self) -> None:
        record = await self.register()
        async with self.Session() as session:
            with self.assertRaises(ledger.DepositError):
                await ledger.release_deposit(session, OTHER, record.id, reason="اشتباه", actor=ACTOR)
            await ledger.release_deposit(session, SHOP, record.id, reason="اشتباه ثبت شد", actor=ACTOR)
            await session.commit()
            with self.assertRaises(ledger.DepositError):
                await ledger.release_deposit(session, SHOP, record.id, reason="دوباره", actor=ACTOR)
        await self.register(request="b")

    async def test_the_list_shows_one_shop_and_finds_by_number(self) -> None:
        await self.register()
        async with self.Session() as session:
            self.assertEqual((await ledger.list_records(session, OTHER))[1], 0)
            self.assertEqual((await ledger.list_records(session, SHOP, search="2345"))[1], 1)
            self.assertEqual((await ledger.list_records(session, SHOP, search="99999"))[1], 0)
            with self.assertRaises(ledger.DepositError):
                await ledger.get_record(session, OTHER, (await self.records())[0].id)


class HistoryTests(DepositCase):
    async def test_deleting_old_payments_keeps_their_deposits_used(self) -> None:
        payment, waiting = await self.topup(), await self.topup(photo=None)
        await self.approve(payment)
        async with self.Session() as session:
            await save_facts(session, SHOP, waiting, replace(NUMBERED, tracking_number="777777"), actor=ACTOR)
            await _delete_payments(session, Payment.wallet_shop_id == SHOP)
            await session.commit()
        (record,) = await self.records()
        self.assertEqual((record.payment_id, record.payment_ref, record.status), (None, payment, "used"))
        with self.assertRaises(ledger.DepositAlreadyUsed):
            await self.approve(await self.topup(user=STRANGER))

    async def test_deleting_a_customer_keeps_the_deposit_and_deleting_the_shop_removes_it(self) -> None:
        await self.approve(await self.topup())
        async with self.Session() as session:
            await purge_user_references(session, BUYER)
            await session.commit()
        self.assertEqual(len(await self.records()), 1)
        async with self.Session() as session:
            await purge_user_references(session, SHOP)
            await session.commit()
        self.assertEqual(await self.records(), [])

    async def test_a_removed_shops_deposits_stay_used_on_the_platform(self) -> None:
        await self.register(shop=None, request="b")
        await self.register()
        async with self.Session() as session:
            await ledger.move_deposits_to_platform(session, SHOP)
            await session.commit()
        self.assertEqual([r.shop_id for r in await self.records()], [None, None])


class MigrationTests(unittest.TestCase):
    def test_upgrade_copies_approved_receipts_and_downgrade_keeps_payments(self) -> None:
        spec = importlib.util.spec_from_file_location("deposits", ROOT / "alembic/versions/0191_deposit_records.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine(tables=True)
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            conn.execute(sa.insert(BotUser.__table__).values([
                {"id": number, "telegram_id": number, "referral_code": f"r{number}"} for number in (1, 2)
            ]))
            rows = [
                {"id": 1, "status": "approved", "method": "card", "receipt_file_id": "a", "wallet_shop_id": 2},
                {"id": 2, "status": "pending", "method": "card", "receipt_file_id": "b", "wallet_shop_id": 2},
                {"id": 3, "status": "approved", "method": "card", "receipt_file_id": "card_auto:x", "wallet_shop_id": None},
            ]
            for row in rows:
                conn.execute(sa.insert(Payment.__table__).values(user_id=1, amount=9000, is_wallet_topup=True, **row))
                conn.execute(sa.text("INSERT INTO payment_receipt_fingerprints (payment_id, sha256) VALUES (:id, 'ab')"),
                             {"id": row["id"]})
            migration.upgrade()
            migration.upgrade()
            copied = conn.execute(sa.select(DepositRecord.shop_id, DepositRecord.payment_ref, DepositRecord.status)).all()
            self.assertEqual(copied, [(2, 1, "used")])
            self.assertEqual(conn.scalar(sa.select(sa.func.count(DepositImage.id))), 1)
            migration.downgrade()
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM payments")), 3)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()

    def test_the_sold_account_columns_come_and_go_without_losing_deposits(self) -> None:
        spec = importlib.util.spec_from_file_location("account", ROOT / "alembic/versions/0192_deposit_panel_account.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine(tables=True)

        def columns(conn: sa.Connection) -> set[str]:
            return {column["name"] for column in sa.inspect(conn).get_columns("deposit_records")}

        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.insert(DepositRecord.__table__).values(source="manual", status="used", amount=9000, actor="a"))
            current = columns(conn)
            migration.downgrade()
            self.assertEqual(current - columns(conn), {"panel_username", "panel_user_id", "renews_until", "plan_name"})
            migration.upgrade()
            migration.upgrade()
            self.assertEqual(columns(conn), current)
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM deposit_records")), 1)
        engine.dispose()
