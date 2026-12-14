"""Staff answer and close bot tickets from the web panel, only inside their own shop."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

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
        # The customer's copy of the answer: a photo when one was uploaded.
        self.notify = AsyncMock(return_value=SimpleNamespace(
            message_id=70, photo=[SimpleNamespace(file_id="tg-photo", file_size=4)], document=None))
        bot = MagicMock()
        bot.session.close = AsyncMock()
        for target, value in (("app.services.ticket_answers.notify_ticket_message", self.notify),
                              ("app.bot.create_bot", MagicMock(return_value=bot))):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def post(self, session_payload: dict, path: str, form: dict | None = None, *,
                   origin: str | None = "http://panel.test", files: dict | None = None):
        cookie = f"session={self.signer.dumps(session_payload)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token"}
        if origin:
            headers["origin"] = origin
        return await self.client.post(path, headers=headers, data={**(form or {}), "csrf_token": "token"},
                                      files=files)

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
        self.assertEqual(self.notify.await_args.kwargs["body"], "درست شد")

    async def test_marks_become_telegram_formatting_and_the_panel_keeps_plain_text(self) -> None:
        await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "**done** <script>"})
        self.assertEqual(await self.staff_replies(), ["done <script>"])
        answer = self.notify.await_args.kwargs["answer"]
        self.assertEqual(answer.body_html, "<b>done</b> &lt;script&gt;")

    async def test_an_uploaded_photo_goes_to_the_customer_and_stays_on_the_ticket(self) -> None:
        photo = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": ""},
                                   files={"attachment": ("../../shot.png", photo, "image/png")})
        self.assertIn("ok=tg_replied", response.headers["location"])
        upload = self.notify.await_args.kwargs["answer"].upload
        self.assertEqual((upload.name, upload.kind, upload.data), ("shot.png", "photo", photo))
        async with self.Session() as session:
            saved = await session.scalar(select(TicketMessage).where(TicketMessage.is_staff.is_(True)))
        self.assertEqual((saved.attachment_file_id, saved.customer_message_id), ("tg-photo", 70))

    async def test_a_file_of_another_kind_is_refused_before_anything_is_saved(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "see"},
                                   files={"attachment": ("x.png", b"MZ\x90\x00binary", "image/png")})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()

    async def test_an_empty_answer_is_refused(self) -> None:
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "   "})
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(await self.staff_replies(), [])
        self.notify.assert_not_awaited()

    async def test_an_undelivered_answer_is_kept_and_staff_are_told(self) -> None:
        self.notify.return_value = None
        response = await self.post(OWNER_SESSION, "/tickets/bot/5/reply", {"body": "درست شد"})
        self.assertIn("err=", response.headers["location"])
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
