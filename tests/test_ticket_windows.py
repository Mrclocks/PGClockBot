"""The two ticket windows of the panel: they open, they show the ticket, and reading one does not count as news."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, PanelTicket, PanelTicketMessage, Ticket
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SENT_AT = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)


class TicketWindowTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(PanelTicket(
                id=1, subject="سقف مصرف", status="open", priority="high", opener_role="reseller", opener_label="فروشگاه",
                opener_reseller_user_id=5, owner_unread=True, answered_unread=False, updated_at=SENT_AT,
            ))
            session.add(BotUser(id=7, telegram_id=107, referral_code="u7", full_name="<b>زهرا</b>", username="zahra"))
            await session.flush()
            session.add(PanelTicketMessage(ticket_id=1, sender_role="reseller", sender_label="فروشگاه", body="بیشتر کنید"))
            session.add_all([
                Ticket(id=11, user_id=7, subject="تمدید نشد", status="open", reseller_id=None),
                Ticket(id=12, user_id=7, subject="وصل شد", status="closed", reseller_id=None),
            ])
            await session.commit()

    async def window(self, path: str) -> str:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_owner_opens_a_new_ticket_and_reading_it_keeps_its_time(self) -> None:
        page = await self.window("/tickets?view=1")
        self.assertIn('id="modal-ticket-view"', page)
        self.assertIn("سقف مصرف", page)
        async with self.sessions() as session:
            ticket = await session.get(PanelTicket, 1)
        self.assertFalse(ticket.owner_unread)
        self.assertEqual(ticket.updated_at, SENT_AT)

    async def test_an_open_ticket_is_answered_noted_and_closed_from_its_window(self) -> None:
        page = await self.window("/tickets?tg=11")
        window = page.split('id="modal-tg-ticket-view"')[1]
        for action in ("reply", "note", "close"):
            self.assertIn(f'action="/tickets/bot/11/{action}"', window)
        self.assertIn('form="tg-ticket-reply"', window)
        self.assertNotIn("<b>زهرا</b>", window)
        self.assertIn("&lt;b&gt;زهرا&lt;/b&gt;", window)

    async def test_a_closed_ticket_offers_no_answer(self) -> None:
        window = (await self.window("/tickets?tg=12")).split('id="modal-tg-ticket-view"')[1]
        self.assertIn("این تیکت بسته شده است.", window)
        for action in ("reply", "note", "close"):
            self.assertNotIn(f'action="/tickets/bot/12/{action}"', window)
