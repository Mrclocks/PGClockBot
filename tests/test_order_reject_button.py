"""The bot's order «رد» button: only an unpaid order is rejected, however old the card with the button is."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import admin
from app.db.models import BotUser, Order, Payment
from tests.postgres_support import PostgresTestCase


class OrderRejectButtonTests(PostgresTestCase):
    message: AsyncMock | None = None

    async def _press(self, order_status: str, payment_status: str | None) -> tuple[AsyncMock, str]:
        async with self.Session() as session:
            session.add(BotUser(id=9, telegram_id=9, referral_code="c"))
            await session.flush()
            session.add(Order(id=1, user_id=9, amount=100, status=order_status))
            await session.flush()
            if payment_status:
                session.add(Payment(order_id=1, user_id=9, amount=100, method="card", status=payment_status))
            await session.commit()
        callback = SimpleNamespace(
            data="ordrev:no:1", answer=AsyncMock(), message=self.message, bot=AsyncMock(), from_user=SimpleNamespace(id=1),
        )
        with patch.object(admin, "_is_admin", return_value=True), \
                patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)):
            async with self.Session() as session:
                await admin.order_reject_cb(callback, session, SimpleNamespace(id=1, telegram_id=1))
        async with self.Session() as session:
            return callback.answer, (await session.get(Order, 1)).status

    async def test_an_old_button_never_rejects_a_paid_or_delivered_order(self) -> None:
        answer, status = await self._press("delivered", "approved")
        self.assertEqual(status, "delivered")
        self.assertIn("قابل رد نیست", answer.await_args.args[0])

    async def test_a_paid_order_keeps_its_status(self) -> None:
        self.assertEqual((await self._press("paid", "approved"))[1], "paid")

    async def test_an_unpaid_order_is_rejected(self) -> None:
        self.assertEqual((await self._press("awaiting_approval", None))[1], "rejected")

    async def test_a_receipt_waiting_for_review_asks_for_a_reason_first(self) -> None:
        self.message = AsyncMock()
        _answer, status = await self._press("awaiting_approval", "pending")
        self.assertEqual(status, "awaiting_approval")
        markup = self.message.answer.await_args.kwargs["reply_markup"]
        self.assertTrue(markup.inline_keyboard[0][0].callback_data.startswith("payrev:rr:"))

    async def test_a_paid_order_offers_no_reject_button(self) -> None:
        def callbacks(status: str) -> list[str]:
            rows = admin._order_actions(SimpleNamespace(id=1, reseller_id=None, status=status), None)
            return [button.callback_data for row in rows for button in row]

        self.assertEqual(callbacks("paid"), ["ordrev:ok:1"])
        self.assertEqual(callbacks("awaiting_approval"), ["ordrev:ok:1", "ordrev:no:1"])
