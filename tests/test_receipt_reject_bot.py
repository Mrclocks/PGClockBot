"""Rejecting a receipt in the bot: reason first, a second step for serious reasons, rejected and told once."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import payments, receipt_reject
from app.db.models import BotUser, Payment
from app.services.receipt_reject_reasons import ReasonDraft, create_reason
from tests.postgres_support import PostgresTestCase

BUYER_TG = 777
HOSTILE = "<b>رسید</b> & جعلی"


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class BotRejectTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add(BotUser(id=7, telegram_id=BUYER_TG, referral_code="b", role="user"))
            await session.flush()
            session.add(Payment(id=9, user_id=7, amount=10, method="card", status="pending"))
            self.own = (await create_reason(session, None, ReasonDraft(HOSTILE, HOSTILE))).ref
            await session.commit()
        self.bot = MagicMock()
        self.bot.send_message = AsyncMock()
        self.may_review = AsyncMock(return_value=True)
        for target in (
            patch.object(payments, "reseller_can_review_payment", self.may_review),
            patch("app.services.payment_review_messages.remember_review_message", AsyncMock()),
            patch("app.services.orders._sync_payment_review_messages", AsyncMock()),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.edit = AsyncMock()
        editing = patch.object(receipt_reject, "safe_edit_text", self.edit)
        editing.start()
        self.addCleanup(editing.stop)

    async def tap(self, data: str, handler) -> AsyncMock:
        callback = AsyncMock()
        callback.data, callback.bot, callback.message = data, self.bot, AsyncMock()
        async with self.Session() as session:
            await handler(callback, session=session, db_user=SimpleNamespace(telegram_id=555))
        return callback

    async def pick(self, ref: str, step: str = "rr") -> AsyncMock:
        return await self.tap(f"payrev:{step}:9:{ref}", receipt_reject.pay_reject_with_reason)

    async def payment(self) -> Payment:
        async with self.Session() as session:
            return await session.get(Payment, 9)

    async def test_reject_offers_the_reasons_without_rejecting_yet(self) -> None:
        callback = await self.tap("payrev:no:9", receipt_reject.pay_reject)
        data = callbacks(callback.message.answer.await_args.kwargs["reply_markup"])
        self.assertIn("payrev:rr:9:s.unreadable", data)
        self.assertIn(f"payrev:rr:9:{self.own}", data)
        self.assertEqual(data[-1], "payrev:nx:9")
        self.assertTrue(all(len(item.encode()) <= 64 for item in data))
        self.assertEqual((await self.payment()).status, "pending")
        self.bot.send_message.assert_not_awaited()

    async def test_the_chosen_reason_is_saved_and_sent_escaped_once(self) -> None:
        first = await self.pick(self.own)
        payment = await self.payment()
        self.assertEqual((payment.status, payment.review_note), ("rejected", HOSTILE))
        self.assertEqual(payment.reject_reason_code, f"custom:{self.own[2:]}")
        self.assertEqual(payment.reviewed_by, 555)
        self.assertEqual(self.bot.send_message.await_args.args[0], BUYER_TG)
        self.assertIn("&lt;b&gt;رسید&lt;/b&gt;", self.bot.send_message.await_args.args[1])
        self.assertNotIn(HOSTILE, self.bot.send_message.await_args.args[1])
        first.message.delete.assert_awaited_once()

        again = await self.pick("s.unreadable")
        self.assertTrue(again.answer.await_args.kwargs["show_alert"])
        self.bot.send_message.assert_awaited_once()
        self.assertEqual((await self.payment()).review_note, HOSTILE, "a second tap does not overwrite the reason")

    async def test_a_serious_reason_asks_again_and_never_accuses_the_customer(self) -> None:
        await self.pick("s.fake")
        self.assertEqual((await self.payment()).status, "pending")
        self.assertEqual(callbacks(self.edit.await_args.kwargs["reply_markup"]), ["payrev:rc:9:s.fake", "payrev:rb:9"])
        await self.pick("s.fake", step="rc")
        payment = await self.payment()
        self.assertEqual((payment.status, payment.reject_reason_code), ("rejected", "fake"))
        self.assertNotIn("جعلی", self.bot.send_message.await_args.args[1])

    async def test_back_from_the_confirmation_shows_the_list_again(self) -> None:
        await self.tap("payrev:rb:9", receipt_reject.pay_reject_back)
        self.assertIn("payrev:rr:9:s.fake", callbacks(self.edit.await_args.kwargs["reply_markup"]))

    async def test_a_reason_that_does_not_exist_rejects_nothing(self) -> None:
        for ref in ("c.999", "s.staff_cleanup"):
            callback = await self.pick(ref)
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        self.assertEqual((await self.payment()).status, "pending")

    async def test_a_reviewer_without_access_cannot_reject(self) -> None:
        self.may_review.return_value = False
        await self.pick("s.unreadable")
        await self.pick("s.fake", step="rc")
        self.assertEqual((await self.payment()).status, "pending")
        self.bot.send_message.assert_not_awaited()

    async def test_a_picker_from_before_the_update_rejects_nothing(self) -> None:
        callback = AsyncMock()
        callback.data = "payrev:nr:9:2"
        await receipt_reject.pay_reject_old_picker(callback)
        callback.message.delete.assert_awaited_once()
        self.assertEqual((await self.payment()).status, "pending")

    async def test_dismiss_removes_the_picker_only(self) -> None:
        callback = AsyncMock()
        callback.data = "payrev:nx:9"
        await receipt_reject.pay_reject_dismiss(callback)
        callback.message.delete.assert_awaited_once()
        self.assertEqual((await self.payment()).status, "pending")
