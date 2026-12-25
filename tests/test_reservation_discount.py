"""A discount code on a plan reservation: counted once, handed to the renewal order, returned on a refund."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from sqlalchemy import select

from app.db.models import (
    BotUser,
    ChargeCode,
    ChargeCodeUse,
    DiscountCode,
    LoyaltyDiscountEntitlement,
    OrderDiscount,
    PlanCategory,
    RandomDiscount,
    ServiceReservation,
    UserService,
)
from app.services import discount_checkout
from app.services.gift_codes import create_gift_code
from app.services.loyalty import consume_loyalty_discount_for_order
from app.services.orders import create_order
from app.services.service_reservation_discounts import RANDOM_CODE_UNSUPPORTED
from app.services.service_reservations import (
    CODES_OFF,
    cancel_reservation,
    create_reservation,
    quote_with_code,
)
from tests.test_service_reservations import ON, ReservationTestCase

COUPON = "LOYTEST01"


class ReservationDiscountTests(ReservationTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        discount_checkout._failures.clear()
        # The shared set-up replaces this step; here the order must really use the code up.
        consume = patch("app.services.loyalty.consume_loyalty_discount_for_order", new=consume_loyalty_discount_for_order)
        consume.start()
        self.addCleanup(consume.stop)

    async def code(self, key: str = "SAVE20", **rules) -> None:
        async with self.Session() as session:
            await create_gift_code(session, code=key, kind="discount", **{"percent": 20, "max_uses": None, **rules})

    async def pay(self, code: str, price: int, *, plan_id: int | None = None, user_id: int | None = None, ui=None):
        async with self.Session() as session:
            user = await session.get(BotUser, user_id or self.user_id)
            return await create_reservation(
                session, user, self.service_id, plan_id or self.bigger_id, ui=dict(ui or ON), expected_price=price, code=code
            )

    async def quote(self, code: str, *, plan_id: int | None = None, ui=None):
        async with self.Session() as session:
            user = await session.get(BotUser, self.user_id)
            return await quote_with_code(session, user, self.service_id, plan_id or self.bigger_id, ui=dict(ui or ON), code=code)

    async def uses(self) -> tuple[int, list[tuple[str, int | None]]]:
        async with self.Session() as session:
            used = await session.scalar(select(ChargeCode.used_count))
            rows = await session.scalars(select(ChargeCodeUse).order_by(ChargeCodeUse.id))
            return int(used), [(row.status, row.order_id) for row in rows]

    async def cancel(self) -> None:
        async with self.Session() as session:
            await cancel_reservation(session, await session.get(BotUser, self.user_id), self.service_id)

    async def balance(self) -> int:
        return (await self.state())[0].wallet_balance

    async def test_a_quote_shows_the_price_and_takes_nothing(self) -> None:
        await self.code()
        quote = await self.quote("save20")
        self.assertEqual((quote.discount, quote.total, quote.code), (60, 240, "SAVE20"))
        self.assertEqual((await self.uses(), await self.balance()), ((0, []), 1000))

    async def test_paying_debits_the_reduced_price_and_holds_one_use(self) -> None:
        await self.code()
        row = await self.pay("SAVE20", 240)
        self.assertEqual((row.amount, row.discount_amount, row.discount_code), (240, 60, "SAVE20"))
        self.assertEqual((await self.uses(), await self.balance()), ((1, [("reserved", None)]), 760))

    async def test_a_price_without_the_code_is_refused_and_the_use_is_not_burnt(self) -> None:
        await self.code()
        with self.assertRaisesRegex(ValueError, "قیمت تغییر کرده"):
            await self.pay("SAVE20", 300)
        self.assertEqual((await self.uses(), await self.balance()), ((0, []), 1000))

    async def test_concurrent_payments_take_one_use(self) -> None:
        await self.code()
        await asyncio.gather(self.pay("SAVE20", 240), self.pay("SAVE20", 240), return_exceptions=True)
        self.assertEqual((await self.uses(), await self.balance()), ((1, [("reserved", None)]), 760))

    async def test_a_cancelled_reservation_refunds_what_was_paid_and_returns_the_code(self) -> None:
        await self.code(max_uses=1)
        await self.pay("SAVE20", 240)
        await self.cancel()
        self.assertEqual((await self.uses(), await self.balance()), ((0, [("released", None)]), 1000))
        await self.pay("SAVE20", 240)
        self.assertEqual((await self.uses())[0], 1)

    async def test_the_activation_hands_the_code_to_the_order_once(self) -> None:
        await self.code()
        row = await self.pay("SAVE20", 240)
        self.pg.run_out()
        await self.tick(row.id)
        await self.tick(row.id)
        _user, rows, orders, ledger, _ = await self.state()
        self.assertEqual((rows[0].status, len(orders), orders[0].status), ("done", 1, "delivered"))
        self.assertEqual((orders[0].amount, orders[0].discount_amount, orders[0].discount_code), (240, 60, "SAVE20"))
        self.assertEqual((await self.uses(), len(ledger)), ((1, [("consumed", orders[0].id)]), 1))
        async with self.Session() as session:
            lines = list(await session.scalars(select(OrderDiscount)))
        self.assertEqual([(line.source, line.amount) for line in lines], [("gift", 60)])

    async def test_a_code_covering_the_whole_price_debits_nothing(self) -> None:
        await self.code(percent=100)
        row = await self.pay("SAVE20", 0)
        self.pg.run_out()
        await self.tick(row.id)
        user, rows, _orders, ledger, _ = await self.state()
        self.assertEqual((rows[0].status, user.wallet_balance, ledger), ("done", 1000, []))

    async def test_the_codes_own_rules_apply(self) -> None:
        async with self.Session() as session:
            own_category = await session.scalar(select(PlanCategory.id).where(PlanCategory.id != self.foreign_category_id))
        await self.code("NEWONLY", purchase_types=["new"])
        await self.code("FIRST", first_purchase_only=True)
        await self.code("FOREIGN", category_ids=[str(self.foreign_category_id)])
        await self.code("OWN", category_ids=[str(own_category)])
        for key in ("NEWONLY", "FIRST", "FOREIGN", "NOSUCH"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                await self.quote(key)
            discount_checkout._failures.clear()
        self.assertEqual((await self.quote("OWN")).total, 240)
        self.assertEqual((await self.quote("FOREIGN", plan_id=self.foreign_id)).total, 320)

    async def test_a_held_code_counts_towards_the_customers_limit(self) -> None:
        await self.code(max_uses_per_user=1)
        await self.pay("SAVE20", 240)
        async with self.Session() as session:
            second = UserService(bot_user_id=self.user_id, plan_id=self.current_id, pg_user_id=102, pg_username="second")
            session.add(second)
            await session.commit()
            with self.assertRaisesRegex(ValueError, "سقف استفاده شما"):
                await create_reservation(
                    session, await session.get(BotUser, self.user_id), second.id, self.bigger_id,
                    ui=dict(ON), expected_price=240, code="SAVE20",
                )

    async def test_another_shops_code_is_refused(self) -> None:
        await self.code(reseller_id=self.other_user_id)
        with self.assertRaisesRegex(ValueError, "فروشگاه شما نیست"):
            await self.pay("SAVE20", 240)
        self.assertEqual((await self.uses(), await self.balance()), ((0, []), 1000))

    async def test_a_shop_without_codes_takes_none(self) -> None:
        await self.code()
        off = {**ON, "pay_discount_enabled": "0"}
        with self.assertRaisesRegex(ValueError, CODES_OFF):
            await self.quote("SAVE20", ui=off)
        with self.assertRaisesRegex(ValueError, CODES_OFF):
            await self.pay("SAVE20", 240, ui=off)

    async def test_guessing_codes_by_paying_is_limited_too(self) -> None:
        for _ in range(discount_checkout.CODE_FAILURE_LIMIT):
            with self.assertRaises(ValueError):
                await self.pay("GUESS", 1)
        await self.code()
        with self.assertRaisesRegex(ValueError, "تلاش"):
            await self.pay("SAVE20", 240)

    async def test_an_older_platform_code_works_and_comes_back(self) -> None:
        async with self.Session() as session:
            session.add(DiscountCode(code="OLD10", percent=10, max_uses=1))
            await session.commit()
        await self.pay("OLD10", 270)
        await self.cancel()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(DiscountCode.used_count)), 0)
        self.assertEqual(await self.balance(), 1000)

    async def test_a_random_draw_code_says_why_it_does_not_fit(self) -> None:
        async with self.Session() as session:
            session.add(RandomDiscount(
                shop_key=0, title="قرعه", code="LUCKY", mode="code", reduction_kind="percent",
                minimum=5, maximum=10, window_minutes=60, request_key="r" * 32,
            ))
            await session.commit()
        with self.assertRaisesRegex(ValueError, RANDOM_CODE_UNSUPPORTED):
            await self.quote("LUCKY")

    async def coupon(self, user_id: int) -> None:
        async with self.Session() as session:
            session.add(LoyaltyDiscountEntitlement(user_id=user_id, code=COUPON, percent=50, status="available"))
            await session.commit()

    async def coupon_state(self) -> tuple[str, int | None]:
        async with self.Session() as session:
            row = await session.scalar(select(LoyaltyDiscountEntitlement))
            return row.status, row.reserved_order_id

    async def test_a_club_coupon_is_held_returned_and_handed_over(self) -> None:
        await self.coupon(self.user_id)
        await self.pay(COUPON, 150)
        self.assertEqual(await self.coupon_state(), ("reserved", None))
        await self.cancel()
        self.assertEqual((await self.coupon_state(), await self.balance()), (("available", None), 1000))
        row = await self.pay(COUPON, 150)
        self.pg.run_out()
        await self.tick(row.id)
        async with self.Session() as session:
            order_id = (await session.get(ServiceReservation, row.id)).order_id
        self.assertEqual(await self.coupon_state(), ("consumed", order_id))

    async def test_another_customers_coupon_is_refused(self) -> None:
        await self.coupon(self.other_user_id)
        with self.assertRaisesRegex(ValueError, "نامعتبر"):
            await self.pay(COUPON, 150)
        self.assertEqual((await self.coupon_state(), await self.balance()), (("available", None), 1000))

    async def test_a_held_first_purchase_code_blocks_a_second_one(self) -> None:
        """A use held without an order still counts for «only the first purchase»."""
        await self.code("FIRST", first_purchase_only=True)
        async with self.Session() as session:
            code_id = await session.scalar(select(ChargeCode.id))
            session.add(ChargeCodeUse(charge_code_id=code_id, user_id=self.other_user_id, status="reserved"))
            await session.commit()
            with self.assertRaisesRegex(ValueError, "اولین خرید"):
                await create_order(session, user_id=self.other_user_id, plan_id=self.bigger_id, discount_code="FIRST")
