"""Every inline top-up method button reaches the wallet method picker."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from aiogram.types import CallbackQuery, Chat, Message, User

from app.bot.handlers import wallet
from app.bot.nav_inline import topup_methods_keyboard
from app.services.wallet_topup import TOPUP_METHODS

ALL_METHODS_ON = {flag: "1" for flag, _method in TOPUP_METHODS.values()}


def _callback(data: str) -> CallbackQuery:
    user = User(id=7, is_bot=False, first_name="x")
    message = Message(
        message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=7, type="private"), from_user=user
    )
    return CallbackQuery(id="1", from_user=user, chat_instance="c", data=data, message=message)


async def _handlers_for(data: str, state: str | None) -> list[str]:
    matched = []
    for handler in wallet.router.callback_query.handlers:
        passed, _kwargs = await handler.check(_callback(data), raw_state=state)
        if passed:
            matched.append(handler.callback.__name__)
    return matched


class InlineTopupButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_method_button_opens_the_method_picker(self) -> None:
        buttons = [
            button.callback_data
            for row in topup_methods_keyboard(ALL_METHODS_ON).inline_keyboard
            for button in row
            if (button.callback_data or "").startswith("wtop:")
        ]
        self.assertEqual({data.split(":")[1] for data in buttons}, set(TOPUP_METHODS))
        for data in buttons:
            with self.subTest(data=data):
                matched = await _handlers_for(data, wallet.WalletStates.choose_method.state)
                self.assertEqual(matched, ["wtop_choose_method"])

    async def test_picker_buttons_with_a_destination_still_match(self) -> None:
        for data in ("wtop:card:0:abc12def3456", "wtop:gateway:0:gw1", "wtop:crypto:0:deadbeef"):
            with self.subTest(data=data):
                self.assertEqual(
                    await _handlers_for(data, wallet.WalletStates.choose_method.state), ["wtop_choose_method"]
                )

    async def test_unknown_or_malformed_methods_are_not_picked(self) -> None:
        for data in ("wtop:cardp", "wtop:bbcx", "wtop:card:0:abc:extra", "wtop:cardpay:x"):
            with self.subTest(data=data):
                self.assertNotIn(
                    "wtop_choose_method", await _handlers_for(data, wallet.WalletStates.choose_method.state)
                )

    async def test_a_method_button_outside_the_top_up_step_is_ignored(self) -> None:
        self.assertNotIn("wtop_choose_method", await _handlers_for("wtop:bbc", None))


if __name__ == "__main__":
    unittest.main()
