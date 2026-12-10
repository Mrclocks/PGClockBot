"""The bot has no «manage in the web panel» buttons or links; their buttons on older messages open the menu."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InlineKeyboardMarkup

from app.bot.marketing_panels import cashback_panel, gift_codes_panel
from app.bot.nav_inline import admin_settings_hub_keyboard, admin_users_hub_keyboard, reseller_settings_hub_keyboard
from app.bot.panel_history import panel_history
from app.services.cashback_rules import CashbackSettings
from app.services.users import DEFAULT_SETTINGS
from tests.chat_sim import ChatSim

ADMIN_PANEL = "🛠 پنل ادمین"


def _urls(markup: InlineKeyboardMarkup) -> list[str]:
    return [b.url for row in markup.inline_keyboard for b in row if b.url]


def _texts(markup: InlineKeyboardMarkup) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


class MenuTests(unittest.TestCase):
    def test_menus_have_no_web_panel_button(self) -> None:
        ui = dict(DEFAULT_SETTINGS)
        for markup in (admin_users_hub_keyboard(ui), admin_settings_hub_keyboard(ui), reseller_settings_hub_keyboard(ui)):
            with self.subTest(markup=_texts(markup)):
                self.assertFalse(_urls(markup))
                self.assertFalse([t for t in _texts(markup) if "وب‌پنل" in t])

    def test_marketing_panels_offer_no_link(self) -> None:
        _text, gifts = gift_codes_panel([], {}, ui={})
        _text, cashback = cashback_panel(
            CashbackSettings(enabled=True, combine=False, hold_hours=0, monthly_budget=0), [], budget_used_amount=0, ui={}
        )
        self.assertFalse(_urls(gifts) + _urls(cashback))


class OlderMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        for target, value in (
            ("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            ("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(5501)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")
        await self.sim.type(ADMIN_PANEL)
        self.panel = [m for m in self.sim.telegram.visible() if m.from_bot and m.inline][-1]

    def shown(self):
        return self.sim.telegram.messages[self.panel.message_id]

    async def tap(self, data: str) -> None:
        await self.sim._tap(self.shown(), data)

    async def test_the_old_settings_web_button_opens_the_settings_menu(self) -> None:
        await self.tap("nv:adm:settings")
        settings_text = self.shown().text
        await self.tap("nv:adm:users")
        await self.sim._tap(self.shown(), "nv:adm:ra:adm_st_panel")
        self.assertEqual(self.shown().text, settings_text)

    async def test_the_old_users_web_hint_opens_the_users_menu(self) -> None:
        await self.tap("nv:adm:users")
        users_text = self.shown().text
        await self.tap("nv:adm:settings")
        await self.sim._tap(self.shown(), "adm:users:webhint")
        self.assertEqual(self.shown().text, users_text)
        self.assertFalse(self.sim.telegram.alerts)


class ShopOlderMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        panel_history.clear()
        self.addCleanup(panel_history.clear)
        for target, value in (
            ("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            ("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=False)),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(5601)
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")

    def shown(self):
        return [m for m in self.sim.telegram.visible() if m.from_bot and m.inline][-1]

    async def open(self, data: str) -> None:
        await self.sim._tap([m for m in self.sim.telegram.visible() if m.from_bot][-1], data)

    async def test_the_old_shop_settings_web_button_opens_the_shop_settings(self) -> None:
        await self.open("res:st:hub")
        settings_text = self.shown().text
        await self.sim._tap(self.shown(), "nv:res:ra:res_st_panel")
        self.assertEqual(self.shown().text, settings_text)
        self.assertFalse(_urls_of(self.shown()))

    async def test_the_old_plans_web_hint_opens_the_plan_list(self) -> None:
        await self.open("res:plans")
        plans_text = self.shown().text
        await self.sim._tap(self.shown(), "res:plan:webhint")
        self.assertEqual(self.shown().text, plans_text)


def _urls_of(message) -> list[str]:
    return [data for row in message.inline for _text, data in row if str(data).startswith("http")]
