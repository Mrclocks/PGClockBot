"""The reseller access card («res:creds») shows login details only to the shop's owner."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import update

from app.bot.keyboards import main_menu
from app.db.models import BotUser, ResellerProfile
from app.services import bot_feedback_texts as feedback
from tests.chat_sim import ChatSim
from tests.postgres_support import add_rows

WEB_LOGIN = "shop-web-login"


def menu_callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class AccessCardButtonTests(unittest.TestCase):
    def test_a_reseller_on_the_platform_bot_gets_the_access_card_button(self) -> None:
        self.assertIn("res:creds", menu_callbacks(main_menu("user", show_reseller_creds=True)))

    def test_a_plain_customer_gets_no_access_card_button(self) -> None:
        self.assertNotIn("res:creds", menu_callbacks(main_menu("user")))


class AccessCardCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def open_card(self, sim: ChatSim) -> str:
        await sim.type("/start")
        anchor = [shown for shown in sim.telegram.visible() if shown.from_bot][-1]
        await sim._tap(anchor, "res:creds")
        return " ".join(shown.text for shown in sim.telegram.visible() if shown.from_bot)


class ShopBotAccessCardTests(AccessCardCase):
    async def start_shop(self, *, staff: bool, assistant: bool = False) -> ChatSim:
        sim = ChatSim(6611, name="Shop chat")
        await sim.start_shop(staff=staff)
        self.addAsyncCleanup(sim.stop)
        async with sim.Session() as session:
            values = {"web_username": WEB_LOGIN}
            if assistant:
                values["bot_admin_ids"] = str(sim.telegram_id)
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == 90).values(**values))
            await session.commit()
        return sim

    async def test_the_shop_owner_sees_the_access_card(self) -> None:
        sim = await self.start_shop(staff=True)
        self.assertIn(WEB_LOGIN, await self.open_card(sim))

    async def test_a_shop_assistant_is_refused_the_access_card(self) -> None:
        sim = await self.start_shop(staff=False, assistant=True)
        shown = await self.open_card(sim)
        self.assertNotIn(WEB_LOGIN, shown)
        self.assertIn(feedback.RESELLERS_ONLY, sim.telegram.alerts)

    async def test_a_shop_customer_is_refused_the_access_card(self) -> None:
        sim = await self.start_shop(staff=False)
        shown = await self.open_card(sim)
        self.assertNotIn(WEB_LOGIN, shown)
        self.assertIn(feedback.RESELLERS_ONLY, sim.telegram.alerts)


class PlatformBotAccessCardTests(AccessCardCase):
    async def start_platform(self, *, role: str, active: bool = True) -> ChatSim:
        sim = ChatSim(6612, name="Platform chat")
        await sim.start(owner=False)
        self.addAsyncCleanup(sim.stop)
        async with sim.Session() as session:
            await add_rows(session, [
                BotUser(id=70, telegram_id=sim.telegram_id, referral_code="r70", role=role),
                ResellerProfile(id=71, user_id=70, is_active=active, web_username=WEB_LOGIN),
            ])
            await session.commit()
        return sim

    async def test_an_active_reseller_sees_the_access_card(self) -> None:
        sim = await self.start_platform(role="reseller")
        self.assertIn(WEB_LOGIN, await self.open_card(sim))

    async def test_a_customer_with_a_leftover_profile_is_refused(self) -> None:
        sim = await self.start_platform(role="user")
        self.assertNotIn(WEB_LOGIN, await self.open_card(sim))
        self.assertIn(feedback.RESELLERS_ONLY, sim.telegram.alerts)

    async def test_an_inactive_reseller_is_refused(self) -> None:
        sim = await self.start_platform(role="reseller", active=False)
        self.assertNotIn(WEB_LOGIN, await self.open_card(sim))
        self.assertTrue(sim.telegram.alerts)
