"""The customer's wallet history: wallet moves plus purchases paid another way, from their own shop only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db.models import BotUser, Order, Payment, PaymentMethod, PaymentStatus
from app.services.wallet import credit_wallet, list_activity
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users

CUSTOMER = 11
OTHER_CUSTOMER = 12
SHOP = 41
OTHER_SHOP = 42
EARLIER = datetime.now(timezone.utc) - timedelta(days=1)


def card_purchase(order_id: int, *, user_id: int = CUSTOMER, amount: int = 80_000,
                  status: str = PaymentStatus.APPROVED.value, method: str = PaymentMethod.CARD.value,
                  topup: bool = False) -> Payment:
    return Payment(user_id=user_id, order_id=order_id, amount=amount, status=status, method=method,
                   is_wallet_topup=topup)


class WalletActivityTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11"),
                BotUser(id=OTHER_CUSTOMER, telegram_id=7012, referral_code="c12"),
                Order(id=1, user_id=CUSTOMER, amount=80_000, status="delivered", quantity=5, note="wholesale:5"),
                Order(id=2, user_id=CUSTOMER, amount=30_000, status="delivered", quantity=1),
                Order(id=3, user_id=CUSTOMER, amount=40_000, status="delivered", quantity=1, reseller_id=SHOP),
                Order(id=4, user_id=OTHER_CUSTOMER, amount=50_000, status="delivered", quantity=1),
            ])
            await session.commit()
            await credit_wallet(session, await session.get(BotUser, CUSTOMER), 5_000, "شارژ کیف پول")

    async def seed(self, *payments: Payment) -> None:
        async with self.Session() as session:
            await add_rows(session, payments)
            await session.commit()

    async def activity(self, *, shop_id: int | None = None) -> list[tuple[int, str]]:
        async with self.Session() as session:
            lines = await list_activity(session, CUSTOMER, limit=20, shop_id=shop_id)
        return [(line.amount, line.reason) for line in lines]

    async def test_a_card_wholesale_purchase_appears_beside_the_wallet_moves(self) -> None:
        await self.seed(card_purchase(1))
        [purchase, top_up] = await self.activity()
        self.assertEqual(top_up, (5_000, "شارژ کیف پول"))
        self.assertEqual(purchase[0], -80_000)
        self.assertIn("خرید عمده", purchase[1])
        self.assertIn("کارت", purchase[1])

    async def test_wallet_payments_and_top_ups_are_not_counted_twice(self) -> None:
        await self.seed(
            card_purchase(2, method=PaymentMethod.WALLET.value),
            card_purchase(2, topup=True),
        )
        self.assertEqual(await self.activity(), [(5_000, "شارژ کیف پول")])

    async def test_unapproved_payments_are_left_out(self) -> None:
        await self.seed(card_purchase(2, status=PaymentStatus.PENDING.value),
                        card_purchase(2, status=PaymentStatus.REJECTED.value))
        self.assertEqual(await self.activity(), [(5_000, "شارژ کیف پول")])

    async def test_each_shop_shows_only_its_own_purchases(self) -> None:
        await self.seed(card_purchase(2, amount=30_000), card_purchase(3, amount=40_000))
        self.assertEqual([amount for amount, _ in await self.activity()], [-30_000, 5_000])
        self.assertEqual([amount for amount, _ in await self.activity(shop_id=SHOP)], [-40_000])
        self.assertEqual(await self.activity(shop_id=OTHER_SHOP), [])

    async def test_another_customers_purchase_never_shows(self) -> None:
        await self.seed(card_purchase(4, user_id=OTHER_CUSTOMER, amount=50_000))
        self.assertEqual(await self.activity(), [(5_000, "شارژ کیف پول")])
