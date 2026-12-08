"""A shop's settings, tickets and notices stay inside that shop; the platform never leaks into a shop or back."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import select
from sqlalchemy import update as sa_update

from app.bot.handlers import support
from app.bot.handlers.support import SupportStates
from app.bot.handlers.wallet import WalletStates
from app.db.models import BotUser, ResellerProfile, ResellerSetting, Setting, Ticket
from app.services import users as users_service
from app.services.notifications import _resolve_shop_reseller_id, get_notify_prefs
from app.services.reseller_bots import open_notify_bot_for_reseller
from app.services.resellers import seed_reseller_shop_settings
from app.services.ticket_scope import ticket_shop_clause
from app.services.tickets import create_ticket
from app.services.users import (
    DEFAULT_SETTINGS,
    clear_settings_cache,
    get_all_settings,
    get_setting,
    reset_shop_reseller_id,
    set_setting,
    set_shop_reseller_id,
)
from tests.chat_sim import ChatSim
from tests.postgres_support import PostgresTestCase, add_rows, add_shop_users
from tests.test_bot_support_limits import CUSTOMER as SUPPORT_CUSTOMER
from tests.test_bot_support_limits import SHOP as SUPPORT_SHOP
from tests.test_bot_support_limits import BotSupportCase
from tests.test_payment_limits import CARD
from tests.test_shop_entry import ShopEntryCase

SHOP = 41
OTHER_SHOP = 42
CUSTOMER = 11
PLATFORM_WELCOME = "PLATFORM-ONLY welcome"
PLATFORM_NOTIFY = "notify_panel_update"


class ShopScopeCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11", reseller_id=SHOP),
                Setting(key="welcome_text", value=PLATFORM_WELCOME),
                Setting(key="menu_layout", value="classic"),
                Setting(key=PLATFORM_NOTIFY, value="0"),
                ResellerSetting(reseller_user_id=OTHER_SHOP, key="welcome_text", value="other shop welcome"),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    def in_shop(self, shop_id: int | None) -> None:
        token = set_shop_reseller_id(shop_id)
        self.addCleanup(reset_shop_reseller_id, token)


class ShopSettingsTests(ShopScopeCase):
    async def test_a_shop_sees_defaults_not_the_platforms_live_values(self) -> None:
        async with self.Session() as session:
            shop = await get_all_settings(session, reseller_id=SHOP)
            single = await get_setting(session, "welcome_text", reseller_id=SHOP)
        self.assertEqual(shop["welcome_text"], DEFAULT_SETTINGS["welcome_text"])
        self.assertEqual(single, DEFAULT_SETTINGS["welcome_text"])
        self.assertEqual(shop["menu_layout"], DEFAULT_SETTINGS["menu_layout"])

    async def test_a_shop_sees_its_own_values_and_not_another_shops(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "welcome_text", "shop 41 welcome", reseller_id=SHOP)
            self.assertEqual((await get_all_settings(session, reseller_id=SHOP))["welcome_text"], "shop 41 welcome")
            self.assertEqual((await get_all_settings(session, reseller_id=OTHER_SHOP))["welcome_text"],
                             "other shop welcome")
            self.assertEqual((await get_all_settings(session))["welcome_text"], PLATFORM_WELCOME)

    async def test_a_shop_value_never_reaches_the_platform(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "welcome_text", "shop 41 welcome", reseller_id=SHOP)
            self.assertEqual(await get_setting(session, "welcome_text"), PLATFORM_WELCOME)
            platform_rows = await session.scalars(select(Setting.value).where(Setting.key == "welcome_text"))
            self.assertEqual(list(platform_rows), [PLATFORM_WELCOME])

    async def test_saving_a_platform_value_keeps_the_shops_cached_settings(self) -> None:
        async with self.Session() as session:
            await get_all_settings(session, reseller_id=SHOP)
            await set_setting(session, "welcome_text", "new platform welcome")
        self.assertIn(SHOP, users_service._SETTINGS_CACHE)
        self.assertNotIn(0, users_service._SETTINGS_CACHE)

    async def test_owner_notice_preferences_ignore_the_shop_being_served(self) -> None:
        self.in_shop(SHOP)
        async with self.Session() as session:
            prefs = await get_notify_prefs(session)
        self.assertFalse(prefs[PLATFORM_NOTIFY])


class ShopSeedTests(ShopScopeCase):
    async def seeded(self) -> dict[str, str]:
        async with self.Session() as session:
            rows = await session.execute(select(ResellerSetting.key, ResellerSetting.value)
                                         .where(ResellerSetting.reseller_user_id == SHOP))
            return dict(rows.all())

    async def test_a_new_shop_starts_from_defaults_not_the_platforms_values(self) -> None:
        async with self.Session() as session:
            await seed_reseller_shop_settings(session, SHOP)
            await session.commit()
        seeded = await self.seeded()
        self.assertEqual(seeded["menu_layout"], DEFAULT_SETTINGS["menu_layout"])
        self.assertEqual(seeded["welcome_text"], DEFAULT_SETTINGS["welcome_text"])

    async def test_seeding_again_keeps_what_the_shop_already_chose(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "menu_layout", "classic", reseller_id=SHOP)
            await seed_reseller_shop_settings(session, SHOP)
            await seed_reseller_shop_settings(session, SHOP)
            await session.commit()
        self.assertEqual((await self.seeded())["menu_layout"], "classic")


class TicketScopeTests(ShopScopeCase):
    async def test_a_ticket_opened_on_a_shop_bot_belongs_to_that_shop(self) -> None:
        self.in_shop(SHOP)
        async with self.Session() as session:
            ticket = await create_ticket(session, CUSTOMER, "vpn", "سلام", 7011)
        self.assertEqual(ticket.reseller_id, SHOP)

    async def test_a_ticket_opened_on_the_platform_bot_belongs_to_the_platform(self) -> None:
        self.in_shop(None)
        async with self.Session() as session:
            ticket = await create_ticket(session, CUSTOMER, "vpn", "سلام", 7011)
        self.assertIsNone(ticket.reseller_id)

    async def test_a_platform_ticket_is_not_redirected_to_the_customers_shop(self) -> None:
        async with self.Session() as session:
            explicit_platform = await _resolve_shop_reseller_id(session, ticket_user_id=CUSTOMER,
                                                                ticket_reseller_id=None)
            unknown = await _resolve_shop_reseller_id(session, ticket_user_id=CUSTOMER)
        self.assertIsNone(explicit_platform)
        self.assertEqual(unknown, SHOP)


class ShopNoticeBotTests(ShopScopeCase):
    async def add_profile(self, *, active: bool = True, token: str | None = None) -> None:
        async with self.Session() as session:
            await add_rows(session, [ResellerProfile(user_id=SHOP, is_active=active, bot_token=token)])
            await session.commit()

    async def open_bot(self):
        async with self.Session() as session:
            with patch("app.services.reseller_bots.get_reseller_bot_manager", return_value=None):
                return await open_notify_bot_for_reseller(session, SHOP)

    async def test_a_shop_without_its_own_bot_gets_no_bot_not_the_platforms(self) -> None:
        await self.add_profile()
        with patch("app.bot.create_bot") as create_bot:
            self.assertEqual(await self.open_bot(), (None, False))
        create_bot.assert_not_called()

    async def test_an_inactive_shop_gets_no_bot(self) -> None:
        await self.add_profile(active=False, token="654321:SHOP")
        self.assertEqual(await self.open_bot(), (None, False))

    async def test_a_shop_with_a_token_gets_a_bot_for_that_token(self) -> None:
        await self.add_profile(token="654321:SHOP")
        created = MagicMock()
        with patch("app.bot.create_bot", return_value=created) as create_bot:
            self.assertEqual(await self.open_bot(), (created, True))
        create_bot.assert_called_once_with("654321:SHOP")


class PlatformBotTicketTests(ShopEntryCase):
    """The owner on the platform bot cannot open, answer or close a shop's ticket."""

    async def asyncSetUp(self) -> None:
        self.sim = ChatSim(6301)
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [
                BotUser(id=SHOP, telegram_id=9041, referral_code="s41", role="reseller"),
                BotUser(id=CUSTOMER, telegram_id=7011, referral_code="c11"),
                Ticket(id=1, user_id=CUSTOMER, subject="platform issue", status="open"),
                Ticket(id=2, user_id=CUSTOMER, subject="shop issue", status="open", reseller_id=SHOP),
            ])
            await session.commit()
        await self.sim.type("/start")

    async def status(self, ticket_id: int) -> str:
        async with self.sim.Session() as session:
            return (await session.get(Ticket, ticket_id)).status

    async def test_the_owner_opens_a_platform_ticket(self) -> None:
        await self.sim._tap(self.latest(), "adm:ticket:1")
        self.assertIn("platform issue", self.latest().text)

    async def test_a_shop_ticket_is_refused_to_view_and_to_close(self) -> None:
        await self.sim._tap(self.latest(), "adm:ticket:2")
        self.assertIn("فروشگاه نماینده", self.sim.telegram.alerts[-1])
        self.assertNotIn("shop issue", self.latest().text)
        await self.sim._tap(self.latest(), "adm:ticket:close:2")
        self.assertIn("فروشگاه نماینده", self.sim.telegram.alerts[-1])
        self.assertEqual(await self.status(2), "open")


class ShopMenuLayoutTests(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(6401, name="Shop owner")
        await self.sim.start_shop(staff=True)
        self.addAsyncCleanup(self.sim.stop)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await self.sim.type("/start")

    async def layouts(self) -> tuple[str | None, str | None]:
        async with self.sim.Session() as session:
            shop = await session.scalar(select(ResellerSetting.value).where(
                ResellerSetting.reseller_user_id == self.sim.shop_owner_id, ResellerSetting.key == "menu_layout"))
            platform = await session.scalar(select(Setting.value).where(Setting.key == "menu_layout"))
        return shop, platform

    async def test_the_layout_toggle_saves_for_this_shop_only(self) -> None:
        await self.sim._tap(self.latest(), "res:st:menu:layout")
        self.assertEqual(await self.layouts(), ("classic", None))
        await self.sim._tap(self.latest(), "res:st:menu:layout")
        self.assertEqual(await self.layouts(), ("compact", None))


class TopupReceiptCancelTests(ShopEntryCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            await set_setting(session, "pay_card_enabled", "1")
            await set_setting(session, "payment_cards", json.dumps([CARD]))
            await set_setting(session, "wallet_topup_presets", "50000,100000")
            await session.commit()
        clear_settings_cache()
        wallet = next(label for row in self.menu for label in row if "کیف پول" in label)
        await self.sim.type(wallet)
        await self.sim.tap("شارژ")
        await self.sim.tap(self.latest().inline[0][0][0])
        await self.sim.tap("کارت")

    def conversation(self):
        return self.sim.dispatcher.fsm.get_context(self.sim.bot, self.sim.telegram_id, self.sim.telegram_id)

    async def test_text_while_waiting_asks_for_the_receipt_again(self) -> None:
        await self.sim.type("hello")
        self.assertIn("عکس رسید", self.latest().text)
        self.assertIsNotNone(await self.conversation().get_state())

    async def test_cancel_ends_the_wait_and_keeps_the_menu(self) -> None:
        self.assertEqual(await self.conversation().get_state(), WalletStates.waiting_receipt.state)
        await self.sim.type("انصراف")
        self.assertNotEqual(await self.conversation().get_state(), WalletStates.waiting_receipt.state)
        self.assertEqual(self.sim.telegram.keyboard, self.menu)
        self.assertEqual(len(self.sim.telegram.keyboard_carriers()), 1, self.sim.screen())


class SupportNoticeScopeTests(BotSupportCase):
    """A customer attributed to a shop who writes on the platform bot is the platform's ticket."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            await session.execute(sa_update(BotUser).where(BotUser.id == SUPPORT_CUSTOMER).values(reseller_id=SUPPORT_SHOP))
            await session.commit()

    async def test_opening_a_platform_ticket_notifies_the_platform_desk(self) -> None:
        await self.open_ticket()
        self.assertIsNone(self.notify_new_ticket.await_args.kwargs["ticket_reseller_id"])

    async def test_answering_a_platform_ticket_notifies_the_platform_desk(self) -> None:
        await self.open_ticket()
        [ticket] = await self.tickets()
        await self.state.set_state(SupportStates.reply)
        await self.state.update_data(ticket_id=ticket.id)
        await self.run_step(support.support_reply, "باز هم")
        self.assertIsNone(self.notify_ticket_message.await_args.kwargs["ticket_reseller_id"])

    async def test_a_shop_ticket_notifies_that_shop(self) -> None:
        await self.open_ticket(shop=SUPPORT_SHOP)
        self.assertEqual(self.notify_new_ticket.await_args.kwargs["ticket_reseller_id"], SUPPORT_SHOP)


class TicketShopClauseTests(unittest.TestCase):
    def test_the_platform_desk_filters_to_platform_tickets_and_a_shop_to_its_own(self) -> None:
        self.assertIn("tickets.reseller_id IS NULL", str(ticket_shop_clause(None)))
        self.assertIn("tickets.reseller_id =", str(ticket_shop_clause(5)))
