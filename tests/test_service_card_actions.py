"""Every action of a service is on its card: no «⚙️ بیشتر» screen and no refresh button."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import services
from app.bot.nav_inline import ServiceCardOptions, service_card_keyboard
from app.services import bot_feedback_texts as feedback


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


class CardLayoutTests(unittest.TestCase):
    def test_the_card_has_auto_renewal_and_delete_without_more_or_refresh(self) -> None:
        self.assertEqual(
            _callbacks(service_card_keyboard(7, {})),
            ["svc:renew:7", "svc:addon:7", "svc:link:7", "guide:svc:7", "svc:auto:7", "svc:delask:7", "svc:list"],
        )

    def test_optional_actions_sit_between_auto_renewal_and_delete(self) -> None:
        options = ServiceCardOptions(wireguard=True, emergency=True, link_reset=True, freeze="pause", transfer="start", cancel=True)
        data = _callbacks(service_card_keyboard(7, {}, options=options))
        optional = ["svc:wg:7", "svc:emg:7", "svc:lnk:7", "svc:frz:7", "svc:trn:7", "svc:cancel:7"]
        self.assertEqual(data[data.index("svc:auto:7") + 1 : data.index("svc:delask:7")], optional)

    def test_delete_has_a_row_of_its_own(self) -> None:
        options = ServiceCardOptions(wireguard=True, cancel=True)
        rows = service_card_keyboard(7, {}, options=options).inline_keyboard
        delete_row = next(row for row in rows if any(b.callback_data == "svc:delask:7" for b in row))
        self.assertEqual(len(delete_row), 1)

    def test_an_edited_label_is_kept(self) -> None:
        texts = [b.text for row in service_card_keyboard(7, {"btn_svc_auto": "🔂 خودکار"}).inline_keyboard for b in row]
        self.assertIn("🔂 خودکار", texts)


class OldMoreButtonTests(unittest.IsolatedAsyncioTestCase):
    def _callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def test_more_on_an_old_card_opens_the_card(self) -> None:
        callback = self._callback("svc:more:7")
        with patch.object(services, "_open_service_card", AsyncMock()) as card:
            await services.svc_more(callback, MagicMock(), SimpleNamespace(id=1))
        card.assert_awaited_once()
        self.assertFalse(card.await_args.kwargs["replace"])

    async def test_another_customers_service_is_refused(self) -> None:
        callback = self._callback("svc:more:8")
        with (
            patch.object(services, "get_all_settings", AsyncMock(return_value={})),
            patch.object(services, "customer_may_use_service", AsyncMock(return_value=False)),
            patch.object(services, "safe_edit_text", AsyncMock()) as shown,
        ):
            await services.svc_more(callback, MagicMock(get=AsyncMock(return_value=None)), SimpleNamespace(id=1))
        callback.answer.assert_awaited_once_with(feedback.NOT_FOUND, show_alert=True)
        shown.assert_not_awaited()

    async def test_a_forged_id_is_refused(self) -> None:
        callback = self._callback("svc:more:x")
        await services.svc_more(callback, MagicMock(), SimpleNamespace(id=1))
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_screens_opened_from_the_card_back_up_to_it(self) -> None:
        self.assertEqual(services.card_callback(7), "svc:view:7")
        callback = self._callback("svc:delask:7")
        with (
            patch.object(services, "customer_may_use_service", AsyncMock(return_value=True)),
            patch.object(services, "is_external_service", return_value=False),
            patch.object(services, "safe_edit_text", AsyncMock()) as shown,
        ):
            await services.svc_delete_ask(
                callback, MagicMock(get=AsyncMock(return_value=SimpleNamespace(id=7, pg_username="a"))), SimpleNamespace(id=1)
            )
        self.assertIn("svc:view:7", _callbacks(shown.await_args.kwargs["reply_markup"]))


if __name__ == "__main__":
    unittest.main()
