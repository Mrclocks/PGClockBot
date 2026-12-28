"""A button colour chosen in the panel is the colour the customer's button has, on every screen that shows it."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.handlers import service_plan_change, service_reservation, services
from app.bot.handlers.guides import guides_list_keyboard
from app.bot.handlers.reseller_plan_extra_packs_admin import _kind_list_kb
from app.bot.renewal_keyboards import renewal_category_keyboard, renewal_keyboard
from app.services.service_renewals import renewal_choices
from app.services.service_reservations import ReservationChoice, ReservationScreen
from app.services.users import clear_settings_cache, get_all_settings, set_setting
from tests.chat_sim import ChatSim

UI = {"btn_style_shop_kind_fixed": "primary", "btn_style_shop_kind_wholesale": "primary"}
GREEN = SimpleNamespace(id=10, name="ویژه", button_style="success", icon_custom_emoji_id=None)
CATEGORIES = {10: GREEN}


def _plan(plan_id: int, *, category_id: int | None = None, style: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=plan_id, name=f"پلن {plan_id}", price=100, discount_percent=0, data_limit_gb=50, duration_days=30,
        category_id=category_id, button_style=style, is_trial=False,
    )


PLANS = [_plan(1, category_id=10, style="danger"), _plan(2, category_id=10), _plan(3)]
PLAN_COLOURS = ["danger", "success", "primary"]


def _styles(markup: InlineKeyboardMarkup, prefix: str) -> list[str | None]:
    return [b.style for row in markup.inline_keyboard for b in row if (b.callback_data or b.url or "").startswith(prefix)]


class SupportContactColourTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(6901)
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        self.markups: list[InlineKeyboardMarkup] = []
        send = self.sim.telegram.make_request

        async def recorded(bot, method, timeout=None):  # noqa: ASYNC109 - the signature of the replaced method
            if isinstance(markup := getattr(method, "reply_markup", None), InlineKeyboardMarkup):
                self.markups.append(markup)
            return await send(bot, method, timeout)

        self.sim.telegram.make_request = recorded
        contacts = [
            {"id": "a", "title": "فروش", "telegram": "@sales_desk", "enabled": True, "button_style": "danger"},
            {"id": "b", "title": "فنی", "telegram": "@tech_desk", "enabled": True, "button_style": ""},
            {"id": "c", "title": "مالی", "telegram": "@money_desk", "enabled": True},
        ]
        async with self.sim.Session() as session:
            await set_setting(session, "support_contacts", json.dumps(contacts))
            await set_setting(session, "btn_style_support", "success")
        clear_settings_cache()
        await self.sim.type("/start")

    async def test_each_contact_has_its_own_colour_and_the_rest_the_support_colour(self) -> None:
        async with self.sim.Session() as session:
            label = kb._t(await get_all_settings(session), "btn_support").strip()
        await self.sim.type(label)
        self.assertEqual(_styles(self.markups[-1], "https://t.me/"), ["danger", None, "success"])

        panel = [m for m in self.sim.telegram.visible() if m.from_bot and m.inline][-1]
        await self.sim._tap(panel, "support:home")
        self.assertEqual(_styles(self.markups[-1], "https://t.me/"), ["danger", None, "success"])


class PlanColourTests(unittest.IsolatedAsyncioTestCase):
    """The plan's own colour, else its category's, else the default of plans: the same in every list."""

    def test_renewal(self) -> None:
        choices = renewal_choices(PLANS, [], current_plan_id=1)
        self.assertEqual(_styles(renewal_keyboard(7, choices, UI, CATEGORIES), "svc:renewpay:"), PLAN_COLOURS)
        self.assertEqual(
            _styles(renewal_category_keyboard(7, PLANS, choices, UI, CATEGORIES), "svc:renewpay:"), PLAN_COLOURS
        )
        suggested = renewal_keyboard(7, choices, UI, CATEGORIES, suggested=PLANS[1])
        self.assertEqual(suggested.inline_keyboard[0][0].style, "success")

    def test_wholesale(self) -> None:
        self.assertEqual(
            _styles(kb.wholesale_plans_keyboard(PLANS, UI, categories=CATEGORIES), "shop:wholesale:plan:"), PLAN_COLOURS
        )

    async def test_plan_change(self) -> None:
        callback = MagicMock(data="svc:pc:7", answer=AsyncMock())
        offers = [SimpleNamespace(plan=p, offers=[SimpleNamespace(amount=10)]) for p in PLANS]
        with (
            patch.object(service_plan_change, "_service", AsyncMock(return_value=SimpleNamespace(id=7))),
            patch.object(service_plan_change, "_plans", AsyncMock(return_value=offers)),
            patch.object(service_plan_change, "get_all_settings", AsyncMock(return_value=UI)),
            patch.object(service_plan_change, "shop_category_map", AsyncMock(return_value=CATEGORIES)),
            patch.object(service_plan_change, "safe_edit_text", AsyncMock()) as shown,
        ):
            await service_plan_change.plan_change_list(callback, MagicMock(), MagicMock(id=1))
        self.assertEqual(_styles(shown.await_args.kwargs["reply_markup"], "svc:pcp:"), PLAN_COLOURS)

    async def _reservation_rows(self, plans: list[SimpleNamespace]) -> InlineKeyboardMarkup:
        choices = [ReservationChoice(p.id, p.name, 100, p.category_id, False, p.button_style) for p in plans]
        screen = ReservationScreen(service_id=7, service_name="me", choices=choices)
        with patch.object(service_reservation, "shop_category_map", AsyncMock(return_value=CATEGORIES)):
            _body, rows = await service_reservation._choose_view(MagicMock(), screen, UI)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def test_reservation(self) -> None:
        self.assertEqual(_styles(await self._reservation_rows(PLANS[:2]), "svc:rsvq:"), PLAN_COLOURS[:2])
        self.assertEqual(_styles(await self._reservation_rows(PLANS), "svc:rsvc:"), ["success", "primary"])

    async def _automation(self, data: str, categories: list) -> InlineKeyboardMarkup:
        callback = MagicMock(data=data, answer=AsyncMock())
        automation = "app.services.service_automation."
        with (
            patch(automation + "owned_automation_service", AsyncMock()),
            patch(automation + "automation_choices", AsyncMock(return_value={"renew": PLANS})),
            patch("app.services.plan_categories.shop_category_map", AsyncMock(return_value=CATEGORIES)),
            patch("app.services.plan_categories.shop_categories_for_menu", AsyncMock(return_value=categories)),
            patch.object(services, "get_all_settings", AsyncMock(return_value=UI)),
            patch.object(services, "offered_actions", MagicMock(return_value=("renew",))),
            patch.object(services, "safe_edit_text", AsyncMock()) as shown,
        ):
            await services.svc_auto_pick(callback, MagicMock(), MagicMock(id=1))
        return shown.await_args.kwargs["reply_markup"]

    async def test_automatic_renewal(self) -> None:
        self.assertEqual(_styles(await self._automation("svc:autopick:7:renew", []), "svc:autoset:"), PLAN_COLOURS)
        self.assertEqual(
            _styles(await self._automation("svc:autopick:7:renew", [GREEN]), "svc:autopick:")[0], "success"
        )


class OtherChosenColoursTests(unittest.TestCase):
    def test_a_guide_set_to_white_is_white(self) -> None:
        guides = [{"id": "a", "title": "سفید", "style": ""}, {"id": "b", "title": "سبز", "style": "success"}, {"id": "c", "title": "ارث"}]
        markup = guides_list_keyboard(guides, {"btn_style_guides": "danger"})
        self.assertEqual(_styles(markup, "guide:"), [None, "success", "danger"])

    def test_a_representative_pack_without_a_colour_has_the_plan_colour_of_the_settings(self) -> None:
        plan = SimpleNamespace(id=4, button_style=None, category_id=None, billing_mode="fixed")
        packs = [SimpleNamespace(id=9, amount=5, button_style=None)]
        markup = _kind_list_kb(plan, packs, "gb", {"btn_style_plan_res_fixed": "danger"})
        self.assertEqual(_styles(markup, "adm:resx:v:"), ["danger"])


if __name__ == "__main__":
    unittest.main()
