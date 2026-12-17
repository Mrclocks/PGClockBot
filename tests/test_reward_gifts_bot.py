"""«هدیه‌های من» in the bot: list, service picker, confirmation and apply, with callback ids checked."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import reward_gifts
from app.services.reward_grant_apply import GiftInReview

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
HANDLER = "app.bot.handlers.reward_gifts"


def grant(**values: object) -> SimpleNamespace:
    base: dict[str, object] = {
        "id": 7, "status": "available", "kind": "volume", "amount": 5, "source": "referral_inviter",
        "available_at": NOW, "expires_at": NOW + timedelta(days=30), "user_id": 8, "shop_id": 5,
    }
    base.update(values)
    return SimpleNamespace(**base)


def callback(data: str) -> SimpleNamespace:
    return SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace())


def buttons(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


class ListViewTests(unittest.TestCase):
    def test_only_usable_gifts_get_a_button_and_back_leads_to_the_invite_screen(self) -> None:
        text, markup = reward_gifts._list_view([grant(), grant(id=8, status="pending")], {})
        self.assertEqual(buttons(markup), ["rg:u:7", "ref:home"])
        self.assertIn("۵ گیگابایت", text)

    def test_empty_list_explains_how_to_earn_a_gift(self) -> None:
        text, markup = reward_gifts._list_view([], {})
        self.assertIn("دعوت دوستان", text)
        self.assertEqual(buttons(markup), ["ref:home"])

    def test_callback_ids_must_be_positive_numbers_of_the_right_count(self) -> None:
        self.assertEqual(reward_gifts.grant_ids("rg:y:7:40", 2), (7, 40))
        for bad in ("rg:y:7", "rg:y:7:40:1", "rg:y:-7:40", "rg:y:0:40", "rg:y:7:x", "rg:y:12345678901:1"):
            with self.subTest(data=bad):
                self.assertIsNone(reward_gifts.grant_ids(bad, 2))


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user = SimpleNamespace(id=8)
        self.session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(
            id=40, bot_user_id=8, display_name="<b>x</b>", pg_username="svc")))
        for name, value in (("get_all_settings", AsyncMock(return_value={})),
                            ("current_shop_reseller_id", lambda: 5)):
            patcher = patch(f"{HANDLER}.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        edit = patch(f"{HANDLER}.safe_edit_text", AsyncMock())
        self.edit = edit.start()
        self.addCleanup(edit.stop)

    async def test_malformed_callback_is_refused_without_touching_the_gift(self) -> None:
        cb = callback("rg:y:abc:1")
        with patch(f"{HANDLER}.apply_grant", AsyncMock()) as apply:
            await reward_gifts.gift_apply(cb, self.session, self.user)
        apply.assert_not_awaited()
        self.assertTrue(cb.answer.await_args.kwargs.get("show_alert"))

    async def test_apply_passes_the_bot_shop_and_customer_and_escapes_the_service_name(self) -> None:
        cb = callback("rg:y:7:40")
        with patch(f"{HANDLER}.apply_grant", AsyncMock(return_value=grant(status="applied"))) as apply:
            await reward_gifts.gift_apply(cb, self.session, self.user)
        self.assertEqual(apply.await_args.kwargs, {"user_id": 8, "shop_id": 5, "grant_id": 7, "service_id": 40})
        text = self.edit.await_args.args[1]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertNotIn("<b>x</b>", text)

    async def test_unknown_outcome_shows_the_review_message(self) -> None:
        cb = callback("rg:y:7:40")
        with patch(f"{HANDLER}.apply_grant", AsyncMock(side_effect=GiftInReview("بررسی می‌شود"))):
            await reward_gifts.gift_apply(cb, self.session, self.user)
        self.assertIn("بررسی می‌شود", self.edit.await_args.args[1])

    async def test_refusal_is_an_alert_and_the_list_is_shown_again(self) -> None:
        cb = callback("rg:y:7:40")
        with patch(f"{HANDLER}.apply_grant", AsyncMock(side_effect=ValueError("سرویس پیدا نشد"))), \
                patch(f"{HANDLER}.list_customer_grants", AsyncMock(return_value=[])):
            await reward_gifts.gift_apply(cb, self.session, self.user)
        self.assertEqual(cb.answer.await_args.args[0], "سرویس پیدا نشد")
        self.edit.assert_awaited_once()

    async def test_confirmation_refuses_someone_elses_service(self) -> None:
        self.session.get = AsyncMock(return_value=SimpleNamespace(id=40, bot_user_id=99, display_name="", pg_username="x"))
        cb = callback("rg:c:7:40")
        with patch(f"{HANDLER}.customer_grant", AsyncMock(return_value=grant())):
            await reward_gifts.gift_confirm(cb, self.session, self.user)
        self.assertTrue(cb.answer.await_args.kwargs.get("show_alert"))
        self.edit.assert_not_awaited()


    async def test_confirmation_refuses_the_customers_service_from_another_shop(self) -> None:
        cb = callback("rg:c:7:40")
        with patch(f"{HANDLER}.customer_grant", AsyncMock(return_value=grant())), \
                patch("app.services.service_scope.service_shop_id", AsyncMock(return_value=6)):
            await reward_gifts.gift_confirm(cb, self.session, self.user)
        self.assertTrue(cb.answer.await_args.kwargs.get("show_alert"))
        self.edit.assert_not_awaited()

    async def test_confirmation_shows_the_customers_service_from_this_shop(self) -> None:
        cb = callback("rg:c:7:40")
        with patch(f"{HANDLER}.customer_grant", AsyncMock(return_value=grant())), \
                patch("app.services.service_scope.service_shop_id", AsyncMock(return_value=5)):
            await reward_gifts.gift_confirm(cb, self.session, self.user)
        self.edit.assert_awaited_once()
        self.assertIn("rg:y:7:40", buttons(self.edit.await_args.kwargs["reply_markup"]))

if __name__ == "__main__":
    unittest.main()
