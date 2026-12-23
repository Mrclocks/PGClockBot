"""A customer pays by card and sends the receipt as text, through the real dispatcher; staff review and approve it."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Payment, PaymentStatus, Setting
from app.services.receipt_mode import BOTH, MODE_KEY, PHOTO
from app.services.receipt_texts import TEXT_RECEIPT
from app.services.users import clear_settings_cache
from tests.test_chat_screen import _Flow

SMS = "مبلغ: ۱۰۰٬۰۰۰ تومان\nشماره پیگیری: ۴۴۵۵۶۶"


class ReceiptTextFlow(_Flow):
    mode: str | None = None

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            session.add_all([
                Setting(key="pay_card_enabled", value="1"), Setting(key="card_number", value="6037991122334455"),
                Setting(key="card_holder", value="Ali"),
                *([Setting(key=MODE_KEY, value=self.mode)] if self.mode else []),
            ])
            await session.commit()
        clear_settings_cache()

    async def buy(self) -> None:
        await self.sim.type("🟢🛒 خرید سرویس")
        for label in ("ثابت", "اقتصادی", "کارت به کارت"):
            await self.sim.tap(label)

    async def payment(self) -> Payment:
        async with self.sim.Session() as session:
            return await session.scalar(select(Payment).order_by(Payment.id.desc()).limit(1))

    def shows(self, words: str) -> bool:
        return any(words in message.text for message in self.sim.telegram.visible())

    def reviews(self) -> list:
        return [m for m in self.sim.telegram.visible() if any("تأیید" in label for label in m.buttons())]


class AnyModeTests(ReceiptTextFlow):
    async def test_a_pasted_sms_opens_the_review_without_a_photo(self) -> None:
        await self.buy()
        self.assertTrue(self.shows("یا متن آن"), self.sim.screen())
        await self.sim.type(SMS)
        self.assertEqual((await self.payment()).receipt_file_id, TEXT_RECEIPT)
        (review,) = self.reviews()
        self.assertIn("445566", review.text)
        self.assertIn("عکس ندارد", review.text)
        self.assertTrue(self.shows("رسید دریافت شد"))

    async def test_a_greeting_is_explained_and_the_photo_still_works(self) -> None:
        await self.buy()
        await self.sim.type("سلام زدم")
        self.assertTrue(self.shows("این متن رسید نیست"), self.sim.screen())
        self.assertIsNone((await self.payment()).receipt_file_id)
        await self.sim.send_photo()
        self.assertEqual(len(self.reviews()), 1)

    async def test_a_menu_button_is_never_taken_as_a_receipt(self) -> None:
        await self.buy()
        await self.sim.type("🟣🎧 پشتیبانی")
        self.assertIsNone((await self.payment()).receipt_file_id)
        self.assertFalse(self.shows("این متن رسید نیست"))

    async def test_a_text_after_the_photo_reaches_staff_under_the_review(self) -> None:
        await self.buy()
        await self.sim.send_photo()
        await self.sim.type(SMS)
        self.assertEqual(len(self.reviews()), 1)
        self.assertTrue(self.shows("متن رسید پرداخت"), self.sim.screen())

    async def test_the_waiting_list_opens_a_text_receipt_and_it_can_be_approved(self) -> None:
        await self.buy()
        await self.sim.type(SMS)
        payment = await self.payment()
        await self.sim._tap(self.reviews()[0], f"payrev:ok:{payment.id}")
        self.assertEqual((await self.payment()).status, PaymentStatus.APPROVED.value)

    async def test_the_wallet_step_takes_a_text_and_keeps_waiting_after_a_wrong_one(self) -> None:
        async with self.sim.Session() as session:
            session.add(Payment(id=70, user_id=50, amount=5_000, method="card", status="pending", is_wallet_topup=True))
            await session.commit()
        await self.sim.type("🟡👛 کیف پول")
        await self.sim.tap("شارژ")
        await self.sim.type("100000")
        await self.sim.tap("کارت به کارت")
        self.assertTrue(self.shows("یا متن آن"), self.sim.screen())
        await self.sim.type("سلام")
        self.assertTrue(self.shows("این متن رسید نیست"), self.sim.screen())
        await self.sim.type(SMS)
        self.assertEqual((await self.payment()).receipt_file_id, TEXT_RECEIPT)
        async with self.sim.Session() as session:
            self.assertIsNone((await session.get(Payment, 70)).receipt_file_id, "another customer's payment is untouched")


class PhotoModeTests(ReceiptTextFlow):
    mode = PHOTO

    async def test_a_text_is_answered_with_the_photo_request(self) -> None:
        await self.buy()
        self.assertFalse(self.shows("یا متن آن"))
        await self.sim.type(SMS)
        self.assertTrue(self.shows("عکس رسید لازم است"), self.sim.screen())
        self.assertIsNone((await self.payment()).receipt_file_id)


class BothModeTests(ReceiptTextFlow):
    mode = BOTH

    async def test_the_review_opens_only_when_both_are_here(self) -> None:
        await self.buy()
        await self.sim.send_photo()
        self.assertEqual(self.reviews(), [])
        self.assertTrue(self.shows("هنوز برای بررسی فرستاده نشده"), self.sim.screen())
        await self.sim.type(SMS)
        self.assertEqual(len(self.reviews()), 1)
        self.assertNotIn((await self.payment()).receipt_file_id, (None, TEXT_RECEIPT))
