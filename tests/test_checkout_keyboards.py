"""Paying for an order in the bot: the pay screen, the receipt, and the customer's menu afterwards."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import BotUser, DiscountCode, Order, OrderStatus, Payment
from app.services.users import clear_settings_cache, set_setting
from tests.chat_sim import Shown
from tests.postgres_support import add_rows
from tests.test_shop_entry import CUSTOMER_TELEGRAM_ID, SHOP, ShopEntryCase

CARD = {"id": "c1", "number": "6037991111111111", "holder": "Shop", "enabled": True}


class CheckoutCase(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            await set_setting(session, "pay_card_enabled", "1")
            await set_setting(session, "pay_wallet_enabled", "1")
            await set_setting(session, "payment_cards", json.dumps([CARD]))
            await session.commit()
        clear_settings_cache()
        await self.sim.type(SHOP)
        await self.sim.tap("Economy")
        await self.sim.tap("Eco 30")
        self.checkout = self.latest()
        self.order_id = int(self.callbacks()[0].rsplit(":", 1)[1])

    async def order(self) -> Order:
        async with self.sim.Session() as session:
            return await session.get(Order, self.order_id)

    async def payments(self) -> list[Payment]:
        async with self.sim.Session() as session:
            return list(await session.scalars(select(Payment).where(Payment.order_id == self.order_id)))

    def conversation(self):
        return self.sim.dispatcher.fsm.get_context(self.sim.bot, CUSTOMER_TELEGRAM_ID, CUSTOMER_TELEGRAM_ID)

    def assert_menu_kept(self) -> None:
        self.assertEqual(self.sim.telegram.keyboard, self.menu)
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())

    def cancel_data(self, shown: Shown) -> str:
        return next(data for row in shown.inline for text, data in row if "انصراف" in text or "لغو" in text)


class CardCheckoutTests(CheckoutCase):
    async def test_card_payment_shows_the_card_with_an_inline_cancel(self) -> None:
        await self.sim.tap("کارت")
        pay_screen = self.latest()
        self.assertEqual(pay_screen.message_id, self.checkout.message_id)
        self.assertIn(CARD["number"][-4:], pay_screen.text.replace("‌", ""))
        self.assertIn("pay_rcpt", self.cancel_data(pay_screen))
        self.assert_menu_kept()

    async def test_a_receipt_photo_is_saved_and_the_menu_stays(self) -> None:
        await self.sim.tap("کارت")
        await self.sim.send_photo()
        [payment] = await self.payments()
        self.assertTrue(payment.receipt_file_id)
        self.assert_menu_kept()

    async def test_cancel_brings_back_the_payment_choices_on_the_same_message(self) -> None:
        await self.sim.tap("کارت")
        await self.sim._tap(self.latest(), self.cancel_data(self.latest()))
        shown = self.sim.telegram.messages[self.checkout.message_id]
        self.assertIn(f"pay:wallet:{self.order_id}", [data for row in shown.inline for _, data in row])
        self.assert_menu_kept()

    async def test_a_photo_sent_later_still_reaches_the_open_card_payment(self) -> None:
        await self.sim.tap("کارت")
        await self.sim._tap(self.latest(), self.cancel_data(self.latest()))
        await self.sim.send_photo()
        [payment] = await self.payments()
        self.assertTrue(payment.receipt_file_id)
        self.assert_menu_kept()


class WalletCheckoutTests(CheckoutCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.delivery = AsyncMock()
        for target, value in (
            ("app.bot.handlers.shop.pay_with_wallet", AsyncMock(side_effect=self._paid)),
            ("app.bot.handlers.shop.send_delivery_to_user", self.delivery),
            ("app.services.notifications.notify_new_subscription", AsyncMock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _paid(self, session, order: Order, user: BotUser) -> Order:
        order.status = OrderStatus.DELIVERED.value
        await session.commit()
        return order

    async def test_paying_from_the_wallet_closes_the_checkout_and_delivers_once(self) -> None:
        await self.sim.tap("کیف پول")
        shown = self.sim.telegram.messages[self.checkout.message_id]
        self.assertIn("پرداخت تأیید شد", shown.text)
        self.assertEqual(shown.inline, [])
        self.delivery.assert_awaited_once()
        self.assertEqual(self.delivery.await_args.args[1], CUSTOMER_TELEGRAM_ID)
        self.assert_menu_kept()

    async def test_paying_ends_any_half_finished_input_on_the_checkout(self) -> None:
        await self.sim._tap(self.checkout, f"pay:discount:{self.order_id}")
        self.assertIsNotNone(await self.conversation().get_state())
        await self.sim._tap(self.checkout, f"pay:wallet:{self.order_id}")
        self.assertIsNone(await self.conversation().get_state())

    async def test_a_refused_wallet_payment_leaves_the_checkout_open(self) -> None:
        with patch("app.bot.handlers.shop.pay_with_wallet", AsyncMock(side_effect=ValueError("موجودی کافی نیست"))):
            await self.sim.tap("کیف پول")
        self.assertIn("موجودی کافی نیست", self.sim.telegram.alerts[-1])
        self.assertEqual(self.sim.telegram.messages[self.checkout.message_id].inline, self.checkout.inline)
        self.delivery.assert_not_awaited()
        self.assertEqual((await self.order()).status, "pending")


class DeliveryKeyboardTests(CheckoutCase):
    async def test_the_delivery_carries_the_menu_a_restart_builds(self) -> None:
        from app.bot.menu_nav import build_main_reply_keyboard
        from app.services.delivery import _buyer_reply_markup

        async with self.sim.Session() as session:
            user = await session.scalar(select(BotUser).where(BotUser.telegram_id == CUSTOMER_TELEGRAM_ID))
            markup = await _buyer_reply_markup(session, None, await session.get(Order, self.order_id))
            restart, _, _ = await build_main_reply_keyboard(session, user, is_reseller_bot=False,
                                                            reseller_owner_id=None)
        self.assertEqual(markup.keyboard, restart.keyboard)



class TopupReceiptTests(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            await set_setting(session, "pay_card_enabled", "1")
            await set_setting(session, "payment_cards", json.dumps([CARD]))
            await set_setting(session, "wallet_topup_presets", "50000,100000")
            await session.commit()
        clear_settings_cache()

    async def test_a_top_up_receipt_is_saved_and_the_menu_stays(self) -> None:
        wallet = next(label for row in self.menu for label in row if "کیف پول" in label)
        await self.sim.type(wallet)
        await self.sim.tap("شارژ")
        await self.sim.tap(self.latest().inline[0][0][0])
        await self.sim.tap("کارت")
        await self.sim.send_photo()
        async with self.sim.Session() as session:
            [payment] = list(await session.scalars(select(Payment)))
        self.assertTrue(payment.is_wallet_topup)
        self.assertTrue(payment.receipt_file_id)
        self.assertEqual(self.sim.telegram.keyboard, self.menu)
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())


class WholesaleEntryTests(ShopEntryCase):
    async def test_back_from_wholesale_returns_to_the_shop_in_place(self) -> None:
        await self.sim.type(SHOP)
        shop_message = self.latest().message_id
        await self.sim._tap(self.latest(), "shop:kind:wholesale")
        self.assertEqual(self.latest().message_id, shop_message)
        self.assertIn("عمده", self.latest().text)
        await self.sim.tap("بازگشت")
        self.assertEqual(self.latest().message_id, shop_message)
        self.assertIn("shop:cat:1", self.callbacks())


class WalletHistoryTests(ShopEntryCase):
    async def test_the_history_lists_a_purchase_paid_by_card(self) -> None:
        async with self.sim.Session() as session:
            user = await session.scalar(select(BotUser).where(BotUser.telegram_id == CUSTOMER_TELEGRAM_ID))
            await add_rows(session, [
                Order(id=70, user_id=user.id, plan_id=11, amount=80_000, status="delivered",
                      quantity=5, note="wholesale:5"),
                Payment(user_id=user.id, order_id=70, amount=80_000, status="approved", method="card"),
            ])
            await session.commit()
        wallet = next(label for row in self.menu for label in row if "کیف پول" in label)
        await self.sim.type(wallet)
        await self.sim._tap(self.latest(), "nv:w:tx")
        self.assertIn("خرید عمده", self.latest().text)


class DiscountCodeTests(CheckoutCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            await set_setting(session, "pay_discount_enabled", "1")
            session.add(DiscountCode(code="SAVE10", percent=10, is_active=True))
            await session.commit()
        clear_settings_cache()
        self.full_price = (await self.order()).amount

    async def send_code(self, code: str) -> None:
        await self.sim._tap(self.checkout, f"pay:discount:{self.order_id}")
        await self.sim.type(code)

    async def test_a_typed_code_lowers_the_order_price(self) -> None:
        await self.send_code("SAVE10")
        order = await self.order()
        self.assertEqual(order.amount, self.full_price * 90 // 100)
        self.assertEqual(order.discount_code, "SAVE10")

    async def test_an_unknown_code_keeps_the_price_and_shows_a_warning(self) -> None:
        await self.send_code("NOPE")
        order = await self.order()
        self.assertEqual((order.amount, order.discount_code), (self.full_price, None))
        self.assertIn("⚠️", self.latest().text)

    async def test_another_customers_order_cannot_be_discounted(self) -> None:
        async with self.sim.Session() as session:
            await add_rows(session, [
                BotUser(id=880, telegram_id=8800, referral_code="other880"),
                Order(id=881, user_id=880, plan_id=11, amount=self.full_price, status=OrderStatus.PENDING.value),
            ])
            await session.commit()
        await self.sim._tap(self.checkout, "pay:discount:881")
        await self.sim.type("SAVE10")
        async with self.sim.Session() as session:
            other = await session.get(Order, 881)
        self.assertEqual((other.amount, other.discount_code), (self.full_price, None))
