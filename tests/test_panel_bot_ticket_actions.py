"""Staff answer and close bot tickets from the web panel, only inside their own shop."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Ticket, TicketMessage
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

SHOP_STAFF = {**SHOP_SESSION, "permissions": ["dashboard", "tickets"]}


class BotTicketActionsCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1001, referral_code="c1"))
            await session.flush()
            session.add(Ticket(id=5, user_id=1, subject="vpn", status="open"))
            await session.flush()
            session.add(TicketMessage(ticket_id=5, sender_id=1001, body="سلام"))
            await session.commit()
        self.notify = AsyncMock()
        patcher = patch("app.api.panel_tickets_pages._notify_bot_ticket_staff_reply", self.notify)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def post(self, session_payload: dict, path: str, form: dict | None = None, *,
                   origin: str | None = "http://panel.test"):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token"}
        if origin:
            headers["origin"] = origin
        return await self.client.post(path, headers=headers, data={**(form or {}), "csrf_token": "token"})

    async def staff_replies(self) -> list[str]:
        async with self.Session() as session:
            rows = await session.scalars(select(TicketMessage.body).where(TicketMessage.is_staff.is_(True)))
            return list(rows)

    async def status(self) -> str:
        async with self.Session() as session:
            return (await session.get(Ticket, 5)).status


class BotTicketReplyTests(BotTicketActionsCase):
    async def test_the_owner_answers_and_the_customer_is_told(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "درست شد"})
        self.assertIn("ok=tg_replied", response.headers["location"])
        self.assertEqual(await self.staff_replies(), ["درست شد"])
        self.notify.assert_awaited_once()
        self.assertEqual(self.notify.await_args.args[2], "درست شد")

    async def test_an_empty_answer_is_refused(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "   "})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()

    async def test_a_failed_notice_keeps_the_saved_answer(self) -> None:
        self.notify.side_effect = RuntimeError("telegram down")
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "درست شد"})
        self.assertIn("ok=tg_replied", response.headers["location"])
        self.assertEqual(await self.staff_replies(), ["درست شد"])

    async def test_a_closed_ticket_cannot_be_answered(self) -> None:
        async with self.Session() as session:
            (await session.get(Ticket, 5)).status = "closed"
            await session.commit()
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "درست شد"})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()

    async def test_a_post_from_an_unknown_page_is_refused(self) -> None:
        for origin in (None, "http://evil.test"):
            with self.subTest(origin=origin):
                response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "x"}, origin=origin)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()

    async def test_a_shop_cannot_answer_a_platform_ticket(self) -> None:
        response = await self.post(SHOP_STAFF, "/tickets/bot/5/reply", {"body": "x"})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()


class BotTicketCloseTests(BotTicketActionsCase):
    async def test_the_owner_closes_a_ticket(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/close")
        self.assertIn("ok=tg_closed", response.headers["location"])
        self.assertEqual(await self.status(), "closed")

    async def test_a_shop_cannot_close_a_platform_ticket(self) -> None:
        response = await self.post(SHOP_STAFF, "/tickets/bot/5/close")
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.status(), "open")
