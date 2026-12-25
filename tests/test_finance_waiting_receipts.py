"""«منتظر» in «مالی» holds the same receipts as the home page: real photos of this shop, the oldest first.

An online checkout nobody paid used to be listed there as a receipt with a «تأیید» button, and a shop's own wallet
top-ups were missing although the shop may review them.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, CustomerTrustEvent, Order, OrderStatus, Payment, ResellerProfile
from app.services.finance_payment_list import count_of, payment_list_query
from app.services.numbers import to_fa_digits
from app.services.operator_queues import count_pending_receipts
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

SHOP, OTHER_SHOP = 5, 6
BUYER, SHOP_BUYER, OTHER_BUYER, DEMO_BUYER = 50, 51, 52, 53
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
PHOTO = "AgACAgQAAxkBAAI"
APPROVE = re.compile(r'action="/payments/(\d+)/approve"')
COUNTER = re.compile(r'class="li-count">\s*([۰-۹]+) رسید')


class WaitingReceiptsCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(BotUser(id=OTHER_SHOP, telegram_id=106, referral_code="shop6", role="reseller"))
            session.add(ResellerProfile(user_id=OTHER_SHOP, is_active=True, web_username="other"))
            await session.flush()
            session.add_all([
                BotUser(id=BUYER, telegram_id=1050, referral_code="b50"),
                BotUser(id=SHOP_BUYER, telegram_id=1051, referral_code="b51", reseller_id=SHOP),
                BotUser(id=OTHER_BUYER, telegram_id=1052, referral_code="b52", reseller_id=OTHER_SHOP),
                BotUser(id=DEMO_BUYER, telegram_id=1053, referral_code="b53", is_demo=True),
            ])
            await session.commit()

    async def pay(
        self, *, user: int = BUYER, shop: int | None = None, topup: bool = False, file_id: str | None = PHOTO,
        receipt_days: int | None = 1, created_days: int = 1,
    ) -> int:
        """One pending payment; ``receipt_days=None`` is a row from before receipts had a time."""
        async with self.Session() as session:
            order_id = None
            if not topup:
                order = Order(user_id=user, amount=1000, status=OrderStatus.AWAITING_APPROVAL.value, reseller_id=shop)
                session.add(order)
                await session.flush()
                order_id = int(order.id)
            payment = Payment(
                user_id=user, amount=1000, method="card", status="pending", order_id=order_id, is_wallet_topup=topup,
                wallet_shop_id=shop if topup else None, receipt_file_id=file_id,
                receipt_at=None if receipt_days is None else NOW - timedelta(days=receipt_days),
                created_at=NOW - timedelta(days=created_days),
            )
            session.add(payment)
            await session.commit()
            return int(payment.id)

    async def listed(self, shop_id: int | None, *, waiting: bool) -> list[int]:
        async with self.Session() as session:
            return [int(p.id) for p in (await session.scalars(payment_list_query(shop_id, waiting=waiting))).all()]

    async def waiting_page(self, principal: dict) -> str:
        response = await self.call(principal, "GET", "/finance?tab=waiting")
        self.assertEqual(response.status_code, 200)
        return response.text


class WaitingPageTests(WaitingReceiptsCase):
    async def test_only_a_receipt_photo_waits_for_the_owner(self) -> None:
        photo = await self.pay()
        no_receipt = await self.pay(file_id=None, receipt_days=None)
        gateway = await self.pay(file_id="psp:zarinpal:A123")
        page = await self.waiting_page(OWNER_SESSION)
        self.assertEqual(APPROVE.findall(page), [str(photo)])
        self.assertEqual(COUNTER.findall(page), ["۱"])
        payments = await self.call(OWNER_SESSION, "GET", "/finance?tab=payments")
        for payment_id in (photo, no_receipt, gateway):
            self.assertIn(to_fa_digits(payment_id), payments.text)

    async def test_a_shop_sees_its_own_order_and_topup_receipts_and_nobody_elses(self) -> None:
        order = await self.pay(user=SHOP_BUYER, shop=SHOP, receipt_days=3)
        topup = await self.pay(user=SHOP_BUYER, shop=SHOP, topup=True, receipt_days=2)
        await self.pay(user=OTHER_BUYER, shop=OTHER_SHOP)
        await self.pay(user=OTHER_BUYER, shop=OTHER_SHOP, topup=True)
        await self.pay()
        await self.pay(topup=True)
        page = await self.waiting_page(SHOP_SESSION)
        self.assertEqual(APPROVE.findall(page), [str(order), str(topup)])
        self.assertEqual(await self.listed(SHOP, waiting=False), [topup, order])

    async def test_a_plain_receipt_is_approved_at_once_and_a_doubtful_one_asks_first(self) -> None:
        plain = await self.pay()
        page = await self.waiting_page(OWNER_SESSION)
        self.assertNotIn("data-confirm", self.approve_form(page, plain))
        async with self.Session() as session:
            session.add(CustomerTrustEvent(user_id=BUYER, shop_id=None, kind="reject", delta=-30, title="t", actor="a"))
            await session.commit()
        page = await self.waiting_page(OWNER_SESSION)
        self.assertIn("اعتماد مشتری پایین است", self.approve_form(page, plain))

    @staticmethod
    def approve_form(page: str, payment_id: int) -> str:
        return re.search(rf'<form[^>]*action="/payments/{payment_id}/approve"[^>]*>', page).group(0)

    async def test_an_empty_list_leads_to_the_work_that_does_wait(self) -> None:
        async with self.Session() as session:
            session.add(Order(id=77, user_id=BUYER, amount=1000, status=OrderStatus.PAID.value,
                              created_at=NOW - timedelta(days=2)))
            await session.commit()
        page = await self.waiting_page(OWNER_SESSION)
        self.assertIn("رسیدی منتظر تأیید نیست", page)
        self.assertRegex(page, r'class="card-row" href="/finance\?tab=delivery".*?<span class="card-row-value">۱</span>')
        self.assertRegex(page, r'<a class="active" href="/finance\?tab=delivery"[^>]*>(?:<[^>]+>)*منتظر')


class WaitingQueryTests(WaitingReceiptsCase):
    async def test_the_oldest_receipt_is_first_then_the_payment_then_the_id(self) -> None:
        newest = await self.pay(receipt_days=1, created_days=30)
        undated = await self.pay(receipt_days=None, created_days=5)
        oldest = await self.pay(receipt_days=9, created_days=2)
        twin = await self.pay(receipt_days=9, created_days=1)
        self.assertEqual(await self.listed(None, waiting=True), [oldest, twin, undated, newest])

    async def test_the_count_is_the_home_pages_count_in_every_shop(self) -> None:
        for user, shop in ((BUYER, None), (SHOP_BUYER, SHOP), (OTHER_BUYER, OTHER_SHOP)):
            await self.pay(user=user, shop=shop)
            await self.pay(user=user, shop=shop, topup=True)
            await self.pay(user=user, shop=shop, file_id=None, receipt_days=None)
            await self.pay(user=user, shop=shop, file_id="psp:zarinpal:Z9")
        await self.pay(user=DEMO_BUYER)
        async with self.Session() as session:
            for shop_id in (None, SHOP, OTHER_SHOP):
                with self.subTest(shop=shop_id):
                    finance = await session.scalar(count_of(payment_list_query(shop_id, waiting=True)))
                    self.assertEqual((finance, await count_pending_receipts(session, shop_id=shop_id)), (2, 2))
            demo = await session.scalars(select(Payment.id).where(Payment.user_id == DEMO_BUYER))
            self.assertEqual(len(demo.all()), 1, "the demo receipt exists, it is only not counted")
