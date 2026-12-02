"""Tickets opened and answered in the bot follow the same limits and desk scope as the Mini App."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import func, select
from sqlalchemy import update as sa_update

from app.bot.handlers import admin_settings, reseller_settings, support
from app.bot.handlers.settings_labels import resolve_sub, support_sub_rows
from app.bot.nav_inline import support_hub_keyboard
from app.bot.handlers.support import SupportStates
from app.db.models import BotUser, Ticket, TicketMessage
from app.services.ticket_rules import BOT_FIELDS as TICKET_RULES_BOT_FIELDS, DEFAULT_RULES, SUBJECT_MAX
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import PostgresTestCase, add_shop_users

BODY_MAX = DEFAULT_RULES.body_max
MESSAGE_RATE_LIMIT = DEFAULT_RULES.rate_limit
OPEN_TICKET_LIMIT = DEFAULT_RULES.open_limit
CHAT = 900
CUSTOMER = 50
SHOP = 2


def _message(text: str | None) -> MagicMock:
    # A real text message has no photo or document; a bare MagicMock would invent both.
    message = MagicMock(text=text, caption=None, photo=None, document=None, chat=MagicMock(id=CHAT), message_id=20)
    message.bot = AsyncMock()
    message.answer = AsyncMock()
    return message


class BotSupportCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, SHOP)
        async with self.Session() as session:
            session.add(BotUser(id=CUSTOMER, telegram_id=CHAT, referral_code="cust"))
            await session.commit()
        self.state = FSMContext(MemoryStorage(), StorageKey(bot_id=77, chat_id=CHAT, user_id=CHAT))
        for target in (
            "app.bot.menu_nav.restore_main_reply",
            "app.bot.nav_input.ask_text",
            "app.bot.nav_input.finish_text_step",
            "app.services.notifications.notify_new_ticket",
            "app.services.notifications.notify_ticket_message",
        ):
            patcher = patch(target, AsyncMock(return_value=1))
            setattr(self, target.rsplit(".", 1)[1], patcher.start())
            self.addCleanup(patcher.stop)

    async def run_step(self, handler, text: str | None, *, shop: int | None = None) -> MagicMock:
        message = _message(text)
        async with self.Session() as session:
            user = await session.get(BotUser, CUSTOMER)
            await handler(message, self.state, session, user, is_reseller_bot=shop is not None, reseller_owner_id=shop)
        return message

    async def open_ticket(self, body: str = "سلام", *, shop: int | None = None) -> MagicMock:
        await self.state.set_state(SupportStates.body)
        await self.state.update_data(subject="اتصال")
        return await self.run_step(support.support_body, body, shop=shop)

    async def tickets(self) -> list[Ticket]:
        async with self.Session() as session:
            return list(await session.scalars(select(Ticket).order_by(Ticket.id)))

    async def message_count(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(TicketMessage)) or 0)



class BotSupportLimitTests(BotSupportCase):
    async def test_ticket_opened_in_a_shop_bot_belongs_to_that_shops_desk(self) -> None:
        await self.open_ticket(shop=SHOP)
        [ticket] = await self.tickets()
        self.assertEqual((ticket.reseller_id, ticket.subject), (SHOP, "اتصال"))
        self.assertIsNone(await self.state.get_state())

    async def test_open_ticket_limit_applies_in_the_bot(self) -> None:
        for _ in range(OPEN_TICKET_LIMIT):
            await self.open_ticket()
        await self.open_ticket()
        self.assertEqual(len(await self.tickets()), OPEN_TICKET_LIMIT)
        self.assertIsNone(await self.state.get_state())
        self.assertIn("تیکت باز", self.restore_main_reply.await_args.kwargs["text"])

    async def test_long_or_empty_message_keeps_the_prompt_and_writes_nothing(self) -> None:
        for text in ("x" * (BODY_MAX + 1), "   ", None):
            with self.subTest(length=len(text or "")):
                message = await self.open_ticket(text)
                message.answer.assert_awaited_once()
                self.assertEqual(await self.state.get_state(), SupportStates.body.state)
        self.assertEqual(await self.tickets(), [])

    async def test_long_subject_keeps_the_subject_prompt(self) -> None:
        await self.state.set_state(SupportStates.subject)
        message = await self.run_step(support.support_subject, "x" * (SUBJECT_MAX + 1))
        message.answer.assert_awaited_once()
        self.assertEqual(await self.state.get_state(), SupportStates.subject.state)
        self.assertNotIn("subject", await self.state.get_data())

    async def test_reply_to_another_desks_ticket_is_refused(self) -> None:
        await self.open_ticket()  # a platform-desk ticket
        [ticket] = await self.tickets()
        await self.state.set_state(SupportStates.reply)
        await self.state.update_data(ticket_id=ticket.id)
        await self.run_step(support.support_reply, "از ربات فروشگاه", shop=SHOP)
        self.assertEqual(await self.message_count(), 1)
        self.assertIn("پیدا نشد", self.restore_main_reply.await_args.kwargs["text"])

    async def test_reply_rate_limit_applies_in_the_bot(self) -> None:
        await self.open_ticket()
        [ticket] = await self.tickets()
        for _ in range(MESSAGE_RATE_LIMIT):
            await self.state.set_state(SupportStates.reply)
            await self.state.update_data(ticket_id=ticket.id)
            await self.run_step(support.support_reply, "باز هم")
        self.assertEqual(await self.message_count(), MESSAGE_RATE_LIMIT)
        self.notify_ticket_message.assert_awaited()


class BotTicketRuleTests(BotSupportCase):
    async def test_reply_reopens_a_ticket_closed_within_the_shops_window(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "ticket_reopen_days", "3")
            await session.commit()
        clear_settings_cache()
        await self.open_ticket()
        [ticket] = await self.tickets()
        async with self.Session() as session:
            await session.execute(sa_update(Ticket).where(Ticket.id == ticket.id).values(status="closed"))
            await session.commit()
        await self.state.set_state(SupportStates.reply)
        await self.state.update_data(ticket_id=ticket.id)
        await self.run_step(support.support_reply, "هنوز وصل نمی‌شود")
        [ticket] = await self.tickets()
        self.assertEqual(ticket.status, "open")
        self.assertEqual(await self.message_count(), 2)

    async def test_reply_to_a_closed_ticket_without_reopening_is_refused(self) -> None:
        await self.open_ticket()
        [ticket] = await self.tickets()
        async with self.Session() as session:
            await session.execute(sa_update(Ticket).where(Ticket.id == ticket.id).values(status="closed"))
            await session.commit()
        await self.state.set_state(SupportStates.reply)
        await self.state.update_data(ticket_id=ticket.id)
        await self.run_step(support.support_reply, "سلام")
        self.assertEqual((await self.tickets())[0].status, "closed")
        self.assertEqual(await self.message_count(), 1)


class SupportSettingsPlacementTests(unittest.TestCase):
    def test_new_ticket_button_follows_the_switch(self) -> None:
        def callbacks(ui: dict) -> list[str]:
            return [b.callback_data for row in support_hub_keyboard(ui).inline_keyboard for b in row]

        self.assertIn("nv:s:new", callbacks({}))
        self.assertNotIn("nv:s:new", callbacks({"tickets_enabled": "0"}))
        self.assertIn("nv:s:list", callbacks({"tickets_enabled": "0"}))

    def test_bot_support_section_holds_the_text_and_the_rules_like_the_web_modal(self) -> None:
        for sections in (admin_settings.SECTIONS, reseller_settings.SECTIONS):
            _section, rules = resolve_sub(sections, "support", "tkrules")
            self.assertEqual([f[0] for f in rules[2]], [f[0] for f in TICKET_RULES_BOT_FIELDS])
            _section, text = resolve_sub(sections, "support", "suptext")
            self.assertEqual([f[0] for f in text[2]], ["support_text", "ticket_reminder_hours"])
            placed = [f[0] for sec in sections.values() for sub in sec.get("subs") or [] if isinstance(sub[2], list)
                      for f in sub[2]]
            self.assertEqual(placed.count("support_text"), 1, "one place for each setting")
        self.assertEqual([b.callback_data for row in support_sub_rows("adm") for b in row],
                         ["adm:st:sub:support:suptext", "adm:st:sub:support:tkrules", "cnd:l", "tcat:l"])
