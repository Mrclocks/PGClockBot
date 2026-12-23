"""A card receipt sent as text, as a photo or as both: one review, staff see the words, and a person decides."""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select

from app.db.models import (
    BotUser, DepositRecord, Payment, PaymentReceipt, PaymentReceiptText, PaymentReviewMessage, PaymentStatus, Setting,
)
from app.services import receipt_intake as intake
from app.services import receipts
from app.services.approval_rule import ApprovalRule
from app.services.deposit_review import load_review, needs_person, save_facts
from app.services.deposit_matching import DepositEvidence
from app.services.deposit_text import names_a_deposit
from app.services.notifications import _receipt_photo
from app.services.payment_receipts import photo_counts, receipt_file_id
from app.services.receipt_mode import BOTH, MODE_KEY, PHOTO
from app.services.receipt_texts import TEXT_LIMIT, TEXT_RECEIPT, clean_text, staff_text_note, texts_of
from app.services.scheduled_approval import due_payments
from app.services.staff_audit import StaffActor
from app.services.users import clear_settings_cache
from app.services.wallet_topup import TopupError, keep_topup_text, submit_topup_receipt
from tests.postgres_support import scoped_sync_engine
from tests.test_payment_receipts import BOT_ID, ReceiptCase

MIGRATION = Path(__file__).resolve().parents[1] / "alembic/versions/0196_receipt_texts.py"
SMS = "انتقال به کارت\nمبلغ: 1,000,000 ریال\nشماره پیگیری: 445566"
OTHER_AMOUNT = "مبلغ ۲۰۰٬۰۰۰ تومان واریز شد"
HOSTILE = "مبلغ ۱۰۰٬۰۰۰ تومان <b>x</b><script>"
SHOP = 9
STAFF = StaffActor(shop_id=None, kind="owner", user_id=None, label="staff")


class TextBot:
    def __init__(self) -> None:
        self.id = BOT_ID
        self.photos: list[dict] = []
        self.texts: list[dict] = []

    async def send_photo(self, **kwargs) -> None:
        self.photos.append(kwargs)

    async def send_message(self, **kwargs) -> None:
        self.texts.append(kwargs)


class TextCase(ReceiptCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        self.bot = TextBot()
        self.notes: list[str | None] = []

        async def review(session, payment, *, reviewer_note=None, **_kwargs):
            self.reviews += 1
            self.notes.append(reviewer_note)
            session.add(PaymentReviewMessage(
                bot_id=BOT_ID, chat_id=77, message_id=500 + self.reviews, payment_id=int(payment.id), text="card",
            ))
            await session.commit()
            return "first answer"

        patcher = patch("app.services.receipts.process_receipt", review)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def use_mode(self, mode: str) -> None:
        async with self.Session() as session:
            session.add(Setting(key=MODE_KEY, value=mode))
            await session.commit()
        clear_settings_cache()

    async def take(self, *, text: str | None = None, photo: str | None = None, payment_id: int = 1) -> intake.ReceiptAnswer:
        async with self.Session() as session:
            return await intake.take_receipt(
                session, await session.get(Payment, payment_id), bot=self.bot, user_tg_id=1001, text=text,
                photo=intake.ReceiptPhoto(photo, f"u-{photo}") if photo else None,
            )

    async def add_payment(self, payment_id: int, **values) -> None:
        fields = {"user_id": 1, "amount": 100_000, "method": "card", "status": "pending", "is_wallet_topup": True, **values}
        async with self.Session() as session:
            session.add(Payment(id=payment_id, **fields))
            await session.commit()

    async def count(self, model) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(model)))


class AcceptTests(TextCase):
    async def test_a_text_alone_opens_one_review_with_what_it_says(self) -> None:
        answer = await self.take(text=SMS)
        self.assertEqual((answer.text, answer.is_complete, self.reviews), ("first answer", True, 1))
        payment = await self.payment()
        self.assertEqual(payment.receipt_file_id, TEXT_RECEIPT)
        self.assertIsNotNone(payment.receipt_at)
        self.assertIsNone(_receipt_photo(payment), "the marker is never sent to Telegram as a photo")
        self.assertIn("445566", self.notes[0])
        self.assertIn("عکس ندارد", self.notes[0])
        async with self.Session() as session:
            record = await session.scalar(select(DepositRecord))
        self.assertEqual((record.status, record.tracking_number, record.payment_id), ("review", "445566", 1))

    async def test_a_photo_with_a_caption_is_one_receipt_with_both(self) -> None:
        self.assertTrue((await self.take(photo="F1", text=SMS)).is_complete)
        self.assertEqual((await self.payment()).receipt_file_id, "F1")
        self.assertIn("445566", self.notes[0])
        self.assertNotIn("عکس ندارد", self.notes[0])

    async def test_a_photo_after_the_text_joins_the_same_review(self) -> None:
        await self.take(text=SMS)
        self.assertTrue((await self.take(photo="F2")).is_complete)
        self.assertEqual(self.reviews, 1)
        self.assertEqual([sent["photo"] for sent in self.bot.photos], ["F2"])
        async with self.Session() as session:
            payment = await session.get(Payment, 1)
            self.assertEqual(await receipt_file_id(session, payment, 0), "F2")
            self.assertIsNone(await receipt_file_id(session, payment, 1))
            self.assertEqual(await photo_counts(session, [payment]), {1: 1})

    async def test_a_text_after_the_photo_is_sent_under_the_card_once(self) -> None:
        await self.take(photo="F1")
        self.assertEqual((await self.take(text=OTHER_AMOUNT)).text, intake.TEXT_ADDED)
        self.assertEqual((await self.take(text=OTHER_AMOUNT)).text, intake.TEXT_ALREADY_SENT)
        (sent,) = self.bot.texts
        self.assertEqual((sent["chat_id"], sent["reply_to_message_id"], sent["parse_mode"]), (77, 501, None))
        self.assertIn("یکی نیست", sent["text"])
        self.assertEqual(self.reviews, 1)

    async def test_a_greeting_is_not_a_receipt(self) -> None:
        answer = await self.take(text="سلام، زدم")
        self.assertEqual((answer.text, answer.is_complete), (intake.NOT_A_RECEIPT, False))
        self.assertIsNone((await self.payment()).receipt_file_id)
        self.assertEqual(await self.count(PaymentReceiptText), 0)

    async def test_two_texts_at_once_open_one_review(self) -> None:
        await asyncio.gather(self.take(text=SMS), self.take(text=OTHER_AMOUNT))
        self.assertEqual(self.reviews, 1)
        self.assertEqual(await self.count(PaymentReceiptText), 2)

    async def test_a_decided_payment_takes_no_text(self) -> None:
        async with self.Session() as session:
            await session.execute(sa.update(Payment).values(status=PaymentStatus.REJECTED.value, receipt_file_id="F1"))
            await session.commit()
        self.assertEqual((await self.take(text=SMS)).text, intake.TEXT_ALREADY_SENT)
        self.assertEqual((self.reviews, await self.count(PaymentReceiptText)), (0, 0))

    async def test_a_crypto_payment_keeps_asking_for_a_photo(self) -> None:
        await self.add_payment(2, method="crypto")
        self.assertEqual((await self.take(text=SMS, payment_id=2)).text, intake.PHOTO_ONLY)


class ModeTests(TextCase):
    async def test_photo_only_refuses_a_text_and_takes_a_photo(self) -> None:
        await self.use_mode(PHOTO)
        self.assertEqual((await self.take(text=SMS)).text, intake.PHOTO_ONLY)
        self.assertTrue((await self.take(photo="F1")).is_complete)

    async def test_both_waits_for_the_text_then_opens_with_the_kept_photo(self) -> None:
        await self.use_mode(BOTH)
        first = await self.take(photo="F1")
        self.assertEqual((first.text, first.is_complete, self.reviews), (intake.TEXT_MISSING, False, 0))
        self.assertEqual((await self.take(text="سلام")).text, intake.NOT_A_RECEIPT)
        self.assertTrue((await self.take(text=SMS)).is_complete)
        self.assertEqual(((await self.payment()).receipt_file_id, self.reviews), ("F1", 1))
        self.assertEqual((await self.count(PaymentReceipt), self.bot.photos), (0, []), "the kept copy is not a second photo")

    async def test_both_waits_for_the_photo_then_opens_with_the_kept_text(self) -> None:
        await self.use_mode(BOTH)
        self.assertEqual((await self.take(text=SMS)).text, intake.PHOTO_MISSING)
        self.assertTrue((await self.take(photo="F1")).is_complete)
        self.assertIn("445566", self.notes[0])

    async def test_both_in_one_message_is_complete(self) -> None:
        await self.use_mode(BOTH)
        self.assertTrue((await self.take(photo="F1", text=SMS)).is_complete)


class StaffTests(TextCase):
    async def test_a_different_amount_and_a_reused_text_are_pointed_out(self) -> None:
        await self.add_payment(2)
        await self.take(text=OTHER_AMOUNT, payment_id=2)
        await self.take(text=OTHER_AMOUNT)
        self.assertIn("یکی نیست", self.notes[1])
        self.assertIn("همین متن قبلاً برای پرداخت #۲", self.notes[1])

    async def test_the_same_text_in_another_shop_is_not_revealed(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=SHOP, telegram_id=9009, referral_code="s9"))
            await session.commit()
        await self.add_payment(2, wallet_shop_id=SHOP)
        await self.take(text=SMS, payment_id=2)
        await self.take(text=SMS)
        self.assertNotIn("همین متن", self.notes[1])

    async def test_a_used_tracking_number_is_a_certain_match(self) -> None:
        async with self.Session() as session:
            session.add(DepositRecord(
                source="manual", status="used", amount=100_000, tracking_number="445566", actor="x",
            ))
            await session.commit()
        await self.take(text=SMS)
        self.assertIn("قبلاً مصرف شده", self.notes[0])
        async with self.Session() as session:
            self.assertTrue((await load_review(session, None, 1)).is_used)

    async def test_what_staff_typed_is_not_replaced_by_a_later_text(self) -> None:
        await self.take(photo="F1")
        async with self.Session() as session:
            await save_facts(session, None, 1, DepositEvidence(tracking_number="999000"), actor=STAFF)
            await session.commit()
        await self.take(text=SMS)
        async with self.Session() as session:
            self.assertEqual((await session.scalar(select(DepositRecord))).tracking_number, "999000")

    async def test_hostile_words_are_escaped_and_a_long_text_is_bounded(self) -> None:
        await self.take(text=HOSTILE)
        self.assertIn("&lt;script&gt;", self.notes[0])
        self.assertNotIn("<script>", self.notes[0])
        self.assertEqual(len(clean_text("ا" * 9000)), TEXT_LIMIT)
        self.assertEqual(clean_text("a\x00\u202eb\n\n c"), "ab\nc")

    async def test_a_long_text_is_shortened_on_the_card_and_sent_in_full_below(self) -> None:
        await self.take(text=SMS + "\n" + "توضیح " * 100)
        self.assertLess(len(self.notes[0]), 600)
        (sent,) = self.bot.texts
        self.assertIn("توضیح " * 90, sent["text"])


class AutomaticApprovalTests(TextCase):
    async def held(self) -> bool:
        async with self.Session() as session:
            return await needs_person(session, await session.get(Payment, 1), None)

    async def at_once(self) -> bool:
        limits = patch("app.services.receipts.meets_approval_limits", AsyncMock(return_value=True))
        async with self.Session() as session:
            session.add(Setting(key="auto_approve_payments", value="1"))
            await session.commit()
            clear_settings_cache()
            with limits:
                return await receipts._approves_at_once(session, await session.get(Payment, 1), risk=None)

    async def due(self) -> list[int]:
        rule = ApprovalRule(minutes=1, max_amount=0, returning_only=False)
        async with self.Session() as session:
            found = await due_payments(session, shop_id=None, rule=rule, now=datetime.now(timezone.utc) + timedelta(hours=1))
            return [int(payment.id) for payment in found]

    async def test_a_text_receipt_is_never_approved_automatically(self) -> None:
        await self.take(text=SMS)
        self.assertFalse(await self.at_once())
        self.assertTrue(await self.held())
        await self.take(photo="F2")
        self.assertEqual(await self.due(), [], "a photo sent later does not hand the receipt to the schedule")

    async def test_a_photo_whose_text_fits_may_still_be_approved_automatically(self) -> None:
        await self.take(photo="F1", text=SMS)
        self.assertTrue(await self.at_once())
        self.assertEqual(await self.due(), [1])

    async def test_a_photo_with_another_amount_waits_for_a_person(self) -> None:
        await self.take(photo="F1", text=OTHER_AMOUNT)
        self.assertFalse(await self.at_once())


class WebTopupTests(TextCase):
    async def submit(self, *, image: bytes | None = None, text: str = "", user_id: int = 1, shop_id: int | None = None):
        await self.add_payment(5) if not await self.has(5) else None
        async with self.Session() as session:
            return await submit_topup_receipt(
                session, bot=self.bot, user_id=user_id, shop_id=shop_id, telegram_id=1001, payment_id=5, image=image, text=text,
            )

    async def has(self, payment_id: int) -> bool:
        async with self.Session() as session:
            return await session.get(Payment, payment_id) is not None

    async def test_a_top_up_takes_a_text_once(self) -> None:
        self.assertEqual((await self.submit(text=SMS)).status, "pending")
        with self.assertRaises(TopupError):
            await self.submit(text=SMS)
        self.assertEqual(self.reviews, 1)

    async def test_nothing_or_a_greeting_is_refused(self) -> None:
        for text in ("", "سلام"):
            with self.assertRaises(TopupError):
                await self.submit(text=text)
        self.assertEqual(self.reviews, 0)

    async def test_another_customer_and_another_shop_cannot_send_it(self) -> None:
        for scope in ({"user_id": 2}, {"shop_id": SHOP}):
            with self.assertRaises(TopupError):
                await self.submit(text=SMS, **scope)
            async with self.Session() as session:
                with self.assertRaises(TopupError):
                    await keep_topup_text(session, **{"user_id": 1, "shop_id": None, **scope}, payment_id=5, text=SMS)
        self.assertEqual(await self.count(PaymentReceiptText), 0)

    async def test_a_kept_text_waits_for_its_photo(self) -> None:
        await self.add_payment(5)
        async with self.Session() as session:
            await keep_topup_text(session, user_id=1, shop_id=None, payment_id=5, text=SMS)
            self.assertEqual(await texts_of(session, 5), [SMS])
            self.assertIsNone((await session.get(Payment, 5)).receipt_file_id)
        self.assertEqual(self.reviews, 0)


class WordsTests(TextCase):
    def test_what_counts_as_a_receipt_text(self) -> None:
        for text in (SMS, OTHER_AMOUNT, "برداشت:1,500,000\nمانده:3,000", "کد پیگیری ۱۲۳۴۵۶", "۲۵۰ هزار تومان زدم"):
            self.assertTrue(names_a_deposit(text), text)
        for text in ("سلام", "کی تأیید میشه؟", "سرویس ۱۰۰ تومان شد؟", "123456"):
            self.assertFalse(names_a_deposit(text), text)

    async def test_an_old_unpaid_order_does_not_answer_every_message(self) -> None:
        async with self.Session() as session:
            payment = await intake.payment_awaiting_receipt(session, 1, None, for_text=True)
            self.assertTrue(await intake.wants_words(session, payment, "سلام"))
            self.assertFalse(await intake.wants_words(session, payment, "🛒 خرید"))
            payment.created_at = datetime.now(timezone.utc) - timedelta(days=1)
            self.assertFalse(await intake.wants_words(session, payment, "سلام"))
            self.assertTrue(await intake.wants_words(session, payment, SMS))
            self.assertIsNone(await intake.payment_awaiting_receipt(session, 1, SHOP, for_text=True))
            self.assertIsNone(await intake.payment_awaiting_receipt(session, 2, None, for_text=True))

    async def test_staff_note_is_empty_without_a_text(self) -> None:
        async with self.Session() as session:
            self.assertIsNone(await staff_text_note(session, await session.get(Payment, 1), None))


class MigrationTests(TextCase):
    async def test_the_table_is_added_twice_and_dropped_without_touching_payments(self) -> None:
        spec = importlib.util.spec_from_file_location("receipt_texts_migration", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE payments (id integer PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO payments VALUES (1)"))
            with Operations.context(MigrationContext.configure(conn)):
                module.upgrade()
                module.upgrade()
                conn.execute(sa.text("INSERT INTO payment_receipt_texts (payment_id, text, digest) VALUES (1, 'a', 'd')"))
                names = {column["name"] for column in sa.inspect(conn).get_columns("payment_receipt_texts")}
                self.assertEqual(names, {column.name for column in PaymentReceiptText.__table__.columns})
                module.downgrade()
                module.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("payment_receipt_texts"))
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM payments")), 1)
