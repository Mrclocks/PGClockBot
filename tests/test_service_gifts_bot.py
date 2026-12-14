"""Bot screens for a service gift: one «دریافت» button, the bot's shop and customer, escaped plan names."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import reward_gifts, service_gifts
from app.services.reward_grant_apply import GiftInReview
from tests.test_reward_gifts_bot import buttons, callback, grant

HANDLER = "app.bot.handlers.service_gifts"


def service_grant(**values: object) -> SimpleNamespace:
    return grant(kind="service", amount=1, plan_id=3, plan_name="<b>طلایی</b>", **values)


class ListViewTests(unittest.TestCase):
    def test_a_service_gift_gets_a_receive_button_instead_of_a_service_picker(self) -> None:
        text, markup = reward_gifts._list_view([service_grant()], {})
        self.assertEqual(buttons(markup), ["rg:s:7", "ref:home"])
        self.assertNotIn("<b>طلایی</b>", text)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user = SimpleNamespace(id=8, telegram_id=1008, full_name="x", username=None)
        self.session = SimpleNamespace()
        for name, value in (("get_all_settings", AsyncMock(return_value={})),
                            ("current_shop_reseller_id", lambda: 5)):
            patcher = patch(f"{HANDLER}.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        edit = patch(f"{HANDLER}.safe_edit_text", AsyncMock())
        self.edit = edit.start()
        self.addCleanup(edit.stop)

    async def test_confirmation_escapes_the_plan_name_and_offers_one_create_button(self) -> None:
        cb = callback("rg:s:7")
        with patch(f"{HANDLER}.customer_grant", AsyncMock(return_value=service_grant())) as load:
            await service_gifts.service_gift_confirm(cb, self.session, self.user)
        self.assertEqual(load.await_args.kwargs, {"user_id": 8, "shop_id": 5, "grant_id": 7})
        text = self.edit.await_args.args[1]
        self.assertIn("&lt;b&gt;طلایی&lt;/b&gt;", text)
        self.assertEqual(buttons(self.edit.await_args.kwargs["reply_markup"])[0], "rg:sy:7")

    async def test_confirmation_refuses_a_volume_gift(self) -> None:
        cb = callback("rg:s:7")
        with patch(f"{HANDLER}.customer_grant", AsyncMock(return_value=grant())), \
                patch(f"{HANDLER}.render_gift_list", AsyncMock()):
            await service_gifts.service_gift_confirm(cb, self.session, self.user)
        self.assertTrue(cb.answer.await_args.kwargs.get("show_alert"))
        self.edit.assert_not_awaited()

    async def test_malformed_callback_creates_nothing(self) -> None:
        for data in ("rg:sy:abc", "rg:sy:0", "rg:sy:7:1"):
            cb = callback(data)
            with self.subTest(data=data), patch(f"{HANDLER}.claim_service_gift", AsyncMock()) as claim:
                await service_gifts.service_gift_claim(cb, self.session, self.user)
                claim.assert_not_awaited()

    async def test_claim_passes_the_bot_shop_and_sends_the_service_card(self) -> None:
        cb = callback("rg:sy:7")
        cb.bot = SimpleNamespace()
        order = SimpleNamespace(id=50)
        with patch(f"{HANDLER}.claim_service_gift", AsyncMock(return_value=order)) as claim, \
                patch(f"{HANDLER}.send_delivery_to_user", AsyncMock()) as card, \
                patch(f"{HANDLER}.notify_new_subscription", AsyncMock(side_effect=RuntimeError)):
            await service_gifts.service_gift_claim(cb, self.session, self.user)
        self.assertEqual(claim.await_args.kwargs, {"user_id": 8, "shop_id": 5, "grant_id": 7})
        card.assert_awaited_once()
        self.assertIs(card.await_args.args[-1], order)

    async def test_unknown_outcome_shows_the_review_message_without_a_card(self) -> None:
        cb = callback("rg:sy:7")
        with patch(f"{HANDLER}.claim_service_gift", AsyncMock(side_effect=GiftInReview("بررسی می‌شود"))), \
                patch(f"{HANDLER}.send_delivery_to_user", AsyncMock()) as card:
            await service_gifts.service_gift_claim(cb, self.session, self.user)
        self.assertIn("بررسی می‌شود", self.edit.await_args.args[1])
        card.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
