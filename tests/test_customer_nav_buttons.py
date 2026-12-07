"""Customer screens: the guide list backs up to its service, old QR photos can still be removed, and
every back button wears the shop's own label and colour."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import cancellation_screen
from app.bot.handlers import guides, loyalty, service_freeze, service_import, service_link_reset, service_transfer
from app.bot.handlers import services
from app.bot.handlers.service_search import _results_markup
from app.services.service_cancellation_settings import cancellation_policy
from app.services.service_cancellations import CancellationOffer

BACK = "🔙 برگرد"
HOME = "🏡 خانه"
UI = {"btn_back": BACK, "btn_menu_home": HOME, "btn_style_back": "success"}
GUIDES = [{"id": "android", "title": "اندروید", "enabled": True, "audience": "user"}]


def buttons(markup: InlineKeyboardMarkup) -> list[InlineKeyboardButton]:
    return [button for row in markup.inline_keyboard for button in row]


def last(markup: InlineKeyboardMarkup) -> InlineKeyboardButton:
    return markup.inline_keyboard[-1][-1]


class GuideListBackTests(unittest.IsolatedAsyncioTestCase):
    async def show(self, svc_id: int | None) -> InlineKeyboardMarkup:
        callback = MagicMock(answer=AsyncMock(), message=MagicMock())
        with (
            patch.object(guides, "get_all_settings", AsyncMock(return_value=UI)),
            patch.object(guides, "get_connection_guides", AsyncMock(return_value=GUIDES)),
            patch.object(guides, "guides_for_audience", side_effect=lambda items, _aud: items),
            patch.object(guides, "CallbackQuery", MagicMock),
            patch.object(guides, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await guides.show_guides_list(callback, MagicMock(), MagicMock(), svc_id=svc_id, audience="user")
        return edit.await_args.kwargs["reply_markup"]

    async def test_guides_opened_from_a_service_go_back_to_that_service(self) -> None:
        back = last(await self.show(42))
        self.assertEqual(back.callback_data, "svc:view:42")
        self.assertEqual(back.text, BACK)

    async def test_guides_opened_from_a_delivery_message_keep_the_shops_home_button(self) -> None:
        home = last(await self.show(None))
        self.assertEqual(home.callback_data, "menu:home")
        self.assertEqual(home.text, HOME)


class QrMessageTests(unittest.IsolatedAsyncioTestCase):
    """QR photos sent before the link card carry a delete button, which still works."""

    async def test_delete_removes_the_photo_it_sits_on(self) -> None:
        callback = MagicMock(answer=AsyncMock(), message=MagicMock(delete=AsyncMock()))
        await services.svc_qr_delete(callback)
        callback.message.delete.assert_awaited_once()
        callback.answer.assert_awaited_once_with()

    async def test_a_photo_too_old_to_delete_explains_instead_of_failing(self) -> None:
        refused = TelegramBadRequest(method=MagicMock(), message="Bad Request: message can't be deleted")
        callback = MagicMock(answer=AsyncMock(), message=MagicMock(delete=AsyncMock(side_effect=refused)))
        await services.svc_qr_delete(callback)
        callback.answer.assert_awaited_once_with(services.QR_DELETE_TOO_OLD, show_alert=True)

    def test_the_link_card_only_goes_back_to_its_service(self) -> None:
        (back,) = buttons(services.link_card_markup(7, UI))
        self.assertEqual(back.callback_data, f"{services.QR_BACK_PREFIX}7")
        self.assertEqual(back.text, BACK)
        self.assertEqual(back.style, "success")


class ShopBackLabelTests(unittest.TestCase):
    """Every customer back button below used to ignore the shop's label and colour."""

    def assert_shop_back(self, button: InlineKeyboardButton) -> None:
        self.assertEqual(button.text, BACK)
        self.assertEqual(button.style, "success")

    def test_service_result_screens(self) -> None:
        self.assert_shop_back(last(services.service_back_markup(5, UI)))

    def test_cancellation_screens(self) -> None:
        offer = CancellationOffer(None, cancellation_policy({}), "x", None)
        self.assert_shop_back(last(cancellation_screen.offer_screen(offer, 5, "تومان", ui=UI)[1]))
        self.assert_shop_back(last(cancellation_screen.confirm_screen(offer, 5, "تومان", ui=UI)[1]))

    def test_freeze_transfer_and_link_reset_screens(self) -> None:
        for module in (service_freeze, service_transfer, service_link_reset):
            with self.subTest(module=module.__name__):
                self.assert_shop_back(module._back(5, UI)[0])

    def test_import_and_search_screens(self) -> None:
        self.assert_shop_back(last(service_import._services_back(UI)))
        self.assert_shop_back(last(_results_markup([], UI, frozenset())))

    def test_loyalty_club_screens(self) -> None:
        self.assert_shop_back(last(loyalty._ref_actions_keyboard(ui=UI)))
        self.assert_shop_back(last(loyalty._wheel_spin_keyboard(can_spin=True, ui=UI)))
        self.assert_shop_back(last(loyalty._rewards_redeem_keyboard([], include_back=True, ui=UI)))
        self.assert_shop_back(last(loyalty._hist_page_keyboard(page=0, has_more=False, include_back=True, ui=UI)))


class AutomationBackTests(unittest.IsolatedAsyncioTestCase):
    async def test_automatic_settings_back_button_matches_the_rest_of_the_bot(self) -> None:
        service = SimpleNamespace(pg_username="ali")
        row = SimpleNamespace(
            needs_review=False, renew_enabled=False, renew_notice=None, duration_enabled=False,
            duration_notice=None, volume_enabled=False, volume_notice=None,
            renew_plan_id=None, duration_pack_id=None, volume_pack_id=None,
        )
        callback = MagicMock(message=MagicMock())
        with (
            patch.object(services, "get_all_settings", AsyncMock(return_value=UI)),
            patch("app.services.service_automation.owned_automation_service", AsyncMock(return_value=service)),
            patch("app.services.service_automation.get_automation", AsyncMock(return_value=row)),
            patch("app.services.service_automation.automation_choices", AsyncMock(return_value={"renew": [], "duration": [], "volume": []})),
            patch("app.services.service_automation.selected_choice", AsyncMock(return_value=None)),
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services._show_automation(callback, AsyncMock(), MagicMock(), 5)
        back = last(edit.await_args.kwargs["reply_markup"])
        self.assertEqual(back.callback_data, "svc:view:5")
        self.assertEqual(back.text, BACK)
        self.assertEqual(back.style, "success")

    async def _screen(self, *, ahead_hours: str, pack_offered: bool) -> str:
        service = SimpleNamespace(pg_username="<b>ali</b>")
        row = SimpleNamespace(
            needs_review=False, renew_enabled=True, renew_notice=None, duration_enabled=False,
            duration_notice=None, volume_enabled=False, volume_notice=None,
            renew_plan_id=3, duration_pack_id=None, volume_pack_id=None,
        )
        chosen = SimpleNamespace(name="ماهانه", carry_remaining_time=True, carry_remaining_volume=True)
        choices = {"renew": [chosen], "duration": [object()] if pack_offered else [], "volume": []}
        callback = MagicMock(message=MagicMock())
        with (
            patch.object(services, "get_all_settings", AsyncMock(return_value={**UI, "auto_renew_ahead_hours": ahead_hours})),
            patch("app.services.service_automation.owned_automation_service", AsyncMock(return_value=service)),
            patch("app.services.service_automation.get_automation", AsyncMock(return_value=row)),
            patch("app.services.service_automation.automation_choices", AsyncMock(return_value=choices)),
            patch("app.services.service_automation.selected_choice", AsyncMock(side_effect=lambda _s, _r, a: chosen if a == "renew" else None)),
            patch.object(services, "sale_price", return_value=180_000),
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services._show_automation(callback, AsyncMock(), MagicMock(), 5)
        return edit.await_args.args[1]

    async def test_screen_says_renewal_runs_ahead_when_the_shop_renews_early(self) -> None:
        text = await self._screen(ahead_hours="6", pack_offered=False)
        self.assertIn("حدود 6 ساعت پیش از پایان زمان", text)
        self.assertNotIn("پس از پایان زمان یا حجم", text)
        self.assertIn("&lt;b&gt;ali&lt;/b&gt;", text)

    async def test_priority_note_only_when_an_extra_purchase_is_shown(self) -> None:
        self.assertNotIn(services.AUTOMATION_PRIORITY_NOTE, await self._screen(ahead_hours="0", pack_offered=False))
        self.assertIn(services.AUTOMATION_PRIORITY_NOTE, await self._screen(ahead_hours="0", pack_offered=True))


if __name__ == "__main__":
    unittest.main()
