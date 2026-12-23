"""Per-customer caps on open wallet top-ups and on receipts waiting for staff review."""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import BotUser, Order, Payment, PaymentStatus, Plan
from app.services.deposit_matching import ReceiptMarks
from app.services.orders import create_wallet_topup
from app.services.payment_limits import OPEN_TOPUP_LIMIT, PENDING_REVIEW_LIMIT, PaymentLimitError
from app.services.receipts import submit_receipt
from app.services.wallet_topup import TopupError, submit_topup_receipt
from app.services.users import set_setting
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users

CUSTOMER = 11
OTHER_CUSTOMER = 12
SHOP = 41
OTHER_SHOP = 42
AMOUNT = 50_000
CARD = {"id": "c1", "number": "6037991111111111", "holder": "Shop", "enabled": True}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _topup(
    user_id: int, shop_id: int | None, *, receipt: str | None = None, status: str = PaymentStatus.PENDING.value
) -> Payment:
    return Payment(
        user_id=user_id,
        amount=AMOUNT,
        method="card",
        status=status,
        is_wallet_topup=True,
        wallet_shop_id=shop_id,
        receipt_file_id=receipt,
        receipt_at=datetime.now(timezone.utc) if receipt else None,
    )


class OpenTopupLimitTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11"),
                BotUser(id=OTHER_CUSTOMER, telegram_id=7012, referral_code="c12"),
            ])
            await session.commit()

    async def _seed(self, *rows: Payment) -> None:
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def _create(self, user_id: int = CUSTOMER, shop_id: int | None = SHOP) -> Payment:
        async with self.Session() as session:
            return await create_wallet_topup(session, user_id, AMOUNT, wallet_shop_id=shop_id)

    async def _open_count(self, user_id: int = CUSTOMER) -> int:
        async with self.Session() as session:
            return int(await session.scalar(
                select(func.count()).select_from(Payment).where(Payment.user_id == user_id)
            ))

    async def test_a_top_up_past_the_open_limit_is_refused(self) -> None:
        for _ in range(OPEN_TOPUP_LIMIT):
            await self._create()

        with self.assertRaises(PaymentLimitError):
            await self._create()
        self.assertEqual(await self._open_count(), OPEN_TOPUP_LIMIT)

    async def test_top_ups_of_another_purse_or_customer_do_not_count(self) -> None:
        await self._seed(
            *(_topup(CUSTOMER, OTHER_SHOP) for _ in range(OPEN_TOPUP_LIMIT)),
            *(_topup(CUSTOMER, None) for _ in range(OPEN_TOPUP_LIMIT)),
            *(_topup(OTHER_CUSTOMER, SHOP) for _ in range(OPEN_TOPUP_LIMIT)),
        )

        payment = await self._create()

        self.assertEqual(payment.wallet_shop_id, SHOP)

    async def test_a_top_up_with_its_receipt_sent_frees_its_place(self) -> None:
        await self._seed(*(_topup(CUSTOMER, SHOP, receipt=f"photo{i}") for i in range(OPEN_TOPUP_LIMIT)))

        payment = await self._create()

        self.assertIsNone(payment.receipt_file_id)

    async def test_concurrent_top_ups_cannot_both_take_the_last_place(self) -> None:
        await self._seed(*(_topup(CUSTOMER, SHOP) for _ in range(OPEN_TOPUP_LIMIT - 1)))

        results = await asyncio.gather(self._create(), self._create(), return_exceptions=True)

        refused = [r for r in results if isinstance(r, PaymentLimitError)]
        self.assertEqual(len(refused), 1, results)
        self.assertEqual(await self._open_count(), OPEN_TOPUP_LIMIT)


class BotTopupLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(5812)
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await set_setting(session, "pay_card_enabled", "1")
            await set_setting(session, "payment_cards", json.dumps([CARD]))
            await set_setting(session, "wallet_topup_presets", "50000,100000")
            await session.commit()
        await self.sim.type("/start")

    async def _card_topup(self) -> None:
        keyboard = self.sim.telegram.keyboard_carriers()[-1].keyboard
        wallet = next(label for row in keyboard for label in row if "کیف پول" in label)
        await self.sim.type(wallet)
        await self.sim.tap("شارژ")
        await self.sim.tap(self.sim.telegram.visible()[-1].inline[0][0][0])
        await self.sim.tap("کارت")

    async def test_the_bot_refuses_a_card_top_up_past_the_open_limit(self) -> None:
        for _ in range(OPEN_TOPUP_LIMIT + 1):
            await self._card_topup()

        async with self.sim.Session() as session:
            count = await session.scalar(select(func.count()).select_from(Payment))
        self.assertEqual(count, OPEN_TOPUP_LIMIT, self.sim.screen())
        self.assertIn("شارژ پرداخت‌نشده", self.sim.telegram.alerts[-1])



class FakeBot:
    def __init__(self) -> None:
        self.photos: list[dict] = []

    async def send_photo(self, **kwargs) -> None:
        self.photos.append(kwargs)


class PendingReviewLimitTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11"),
                BotUser(id=OTHER_CUSTOMER, telegram_id=7012, referral_code="c12"),
                Plan(id=1, name="p", price=AMOUNT),
            ])
            await session.commit()
        self.bot = FakeBot()
        self.reviews = AsyncMock(return_value="review opened")
        for target, value in (
            ("app.services.receipts.download_receipt_marks", AsyncMock(return_value=ReceiptMarks())),
            ("app.services.receipts.find_duplicate_receipts", AsyncMock(return_value=[])),
            ("app.services.receipts.get_receipt_dup_policy", AsyncMock(return_value="warn")),
            ("app.services.receipts._assess_risk", AsyncMock(return_value=None)),
            ("app.services.receipts.process_receipt", self.reviews),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    async def _seed(self, *rows: object) -> None:
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def _waiting(self, count: int = PENDING_REVIEW_LIMIT, *, shop_id: int | None = SHOP) -> None:
        await self._seed(*(_topup(CUSTOMER, shop_id, receipt=f"photo{i}") for i in range(count)))

    async def _new_topup(self, shop_id: int | None = SHOP) -> int:
        async with self.Session() as session:
            payment = _topup(CUSTOMER, shop_id)
            await add_rows(session, [payment])
            await session.commit()
            return int(payment.id)

    async def _send(self, payment_id: int, file_id: str = "newphoto") -> str | None:
        async with self.Session() as session:
            payment = await session.get(Payment, payment_id)
            return await submit_receipt(session, payment, bot=self.bot, file_id=file_id, file_unique_id=file_id)

    async def _receipt_of(self, payment_id: int) -> str | None:
        async with self.Session() as session:
            return (await session.get(Payment, payment_id)).receipt_file_id

    async def test_a_receipt_past_the_review_limit_is_refused_and_not_reviewed(self) -> None:
        await self._waiting()
        payment_id = await self._new_topup()

        answer = await self._send(payment_id)

        self.assertIn("در انتظار بررسی", answer)
        self.assertIsNone(await self._receipt_of(payment_id))
        self.reviews.assert_not_awaited()

    async def test_an_order_receipt_counts_against_its_shop(self) -> None:
        await self._waiting(PENDING_REVIEW_LIMIT - 1)
        await self._seed(
            Order(id=5, user_id=CUSTOMER, plan_id=1, amount=AMOUNT, status="awaiting_approval", reseller_id=SHOP),
            Payment(id=5, user_id=CUSTOMER, order_id=5, amount=AMOUNT, method="card",
                    status=PaymentStatus.PENDING.value, receipt_file_id="orderphoto"),
        )
        payment_id = await self._new_topup()

        await self._send(payment_id)

        self.assertIsNone(await self._receipt_of(payment_id))

    async def test_other_purses_customers_gateways_and_decided_payments_do_not_count(self) -> None:
        await self._waiting(shop_id=OTHER_SHOP)
        await self._waiting(shop_id=None)
        await self._seed(
            *(_topup(OTHER_CUSTOMER, SHOP, receipt=f"other{i}") for i in range(PENDING_REVIEW_LIMIT)),
            *(_topup(CUSTOMER, SHOP, receipt=f"psp:gw:{i}") for i in range(PENDING_REVIEW_LIMIT)),
            *(_topup(CUSTOMER, SHOP, receipt=f"done{i}", status=PaymentStatus.APPROVED.value)
              for i in range(PENDING_REVIEW_LIMIT)),
        )
        payment_id = await self._new_topup()

        self.assertEqual(await self._send(payment_id), "review opened")
        self.assertEqual(await self._receipt_of(payment_id), "newphoto")

    async def test_another_photo_of_an_open_review_is_still_taken(self) -> None:
        payment_id = await self._new_topup()
        await self._send(payment_id)
        await self._waiting()

        answer = await self._send(payment_id, file_id="page2")

        self.assertNotIn("در انتظار بررسی", answer or "")
        self.assertEqual(self.reviews.await_count, 1)

    async def test_a_payment_reviewed_again_a_day_later_does_not_count_itself(self) -> None:
        await self._waiting(PENDING_REVIEW_LIMIT - 1)
        payment_id = await self._new_topup()
        await self._send(payment_id)
        async with self.Session() as session:
            payment = await session.get(Payment, payment_id)
            payment.receipt_at = datetime.now(timezone.utc) - timedelta(days=2)
            await session.commit()

        self.assertEqual(await self._send(payment_id, file_id="again"), "review opened")
        self.assertEqual(await self._receipt_of(payment_id), "again")

    async def test_the_mini_app_refuses_before_sending_the_photo_to_telegram(self) -> None:
        await self._waiting()
        payment_id = await self._new_topup()

        async with self.Session() as session:
            with self.assertRaisesRegex(TopupError, "در انتظار بررسی"):
                await submit_topup_receipt(
                    session, bot=self.bot, user_id=CUSTOMER, shop_id=SHOP, telegram_id=7011,
                    payment_id=payment_id, image=PNG,
                )

        self.assertEqual(self.bot.photos, [])
        self.assertIsNone(await self._receipt_of(payment_id))


if __name__ == "__main__":
    unittest.main()
