"""«بازگشت» from a card / gateway / wallet choice: back to the methods of one's own pending order only."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot import keyboards as kb
from app.bot.handlers import pay_picker_back as back
from app.bot.handlers import shop

WALLETS = [
    {"id": "a", "asset": "USDT", "network": "TRC20", "address": "T1"},
    {"id": "b", "asset": "TON", "network": "TON", "address": "U2"},
]


def callback(data: str) -> SimpleNamespace:
    return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace())


class OrderBackTests(unittest.IsolatedAsyncioTestCase):
    async def tap(self, *, owned: bool = True, status: str = "pending"):
        order = SimpleNamespace(id=5, status=status, user_id=3)
        tap = callback("pay:m:5")
        shown = AsyncMock()
        with (
            patch.object(back, "is_customer_order_in_current_shop", return_value=owned) as owns,
            patch.object(back, "checkout_summary", AsyncMock(return_value="summary")),
            patch.object(back, "present_order_pay", shown),
        ):
            await back.order_picker_back(tap, SimpleNamespace(get=AsyncMock(return_value=order)),
                                         SimpleNamespace(id=3), state=AsyncMock())
        return tap, shown, owns

    async def test_ones_own_pending_order_shows_its_methods_again(self) -> None:
        tap, shown, owns = await self.tap()
        shown.assert_awaited_once()
        self.assertEqual(shown.await_args.args[3], 5)
        self.assertEqual(shown.await_args.kwargs["summary"], "summary")
        owns.assert_called_once()
        self.assertEqual(owns.call_args.args[1], 3)

    async def test_another_customers_or_shops_order_is_refused(self) -> None:
        tap, shown, _ = await self.tap(owned=False)
        shown.assert_not_awaited()
        self.assertTrue(tap.answer.await_args.kwargs["show_alert"])

    async def test_an_order_past_the_payment_step_is_refused(self) -> None:
        for status in ("awaiting_receipt", "paid", "cancelled"):
            tap, shown, _ = await self.tap(status=status)
            shown.assert_not_awaited()
            self.assertEqual(tap.answer.await_args.args[0], back.ORDER_GONE)

    async def test_an_id_beyond_the_order_column_is_refused_without_a_query(self) -> None:
        session = SimpleNamespace(get=AsyncMock())
        tap = callback("pay:m:9999999999")
        await back.order_picker_back(tap, session, SimpleNamespace(id=3), state=AsyncMock())
        session.get.assert_not_awaited()
        self.assertEqual(tap.answer.await_args.args[0], back.ORDER_GONE)


class TopupBackTests(unittest.IsolatedAsyncioTestCase):
    async def tap(self, data: dict):
        tap = callback(kb.TOPUP_PICKER_BACK)
        state = AsyncMock()
        state.get_data.return_value = data
        shown = AsyncMock()
        with patch.object(back, "present_topup_methods", shown):
            await back.topup_picker_back(tap, AsyncMock(), SimpleNamespace(id=3), state)
        return tap, shown

    async def test_the_same_amount_shows_the_top_up_methods_again(self) -> None:
        _tap, shown = await self.tap({"topup_amount": 50_000})
        self.assertEqual(shown.await_args.args[4], 50_000)

    async def test_without_an_amount_nothing_is_shown(self) -> None:
        tap, shown = await self.tap({})
        shown.assert_not_awaited()
        self.assertEqual(tap.answer.await_args.args[0], back.TOPUP_GONE)


class PickerScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_wallet_choice_ends_with_the_back_button_to_the_methods(self) -> None:
        ui = {"pay_crypto_enabled": "1", "btn_back": "↪️ برگرد"}
        tap = callback("pay:crypto:5")
        edited = AsyncMock()
        with (
            patch.object(shop, "get_all_settings", AsyncMock(return_value=ui)),
            patch.object(shop, "is_customer_order_in_current_shop", return_value=True),
            patch("app.services.payment_destinations.enabled_crypto_wallets", return_value=WALLETS),
            patch.object(shop, "safe_edit_text", edited),
        ):
            await shop.pay_crypto_cb(tap, SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id=5))),
                                     SimpleNamespace(id=3), state=None)
        last = edited.await_args.kwargs["reply_markup"].inline_keyboard[-1][0]
        self.assertEqual((last.text, last.callback_data), ("↪️ برگرد", "pay:m:5"))


if __name__ == "__main__":
    unittest.main()
