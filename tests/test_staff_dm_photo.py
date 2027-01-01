"""A photo in a message to one customer: what is accepted, how it is sent, and what its ticket keeps."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.exceptions import TelegramForbiddenError
from fastapi import FastAPI, Request
from sqlalchemy import func, select

from app.api.message_photo_form import MAX_BODY_BYTES, form_size_ok, photo_of
from app.db.models import BotUser, TicketMessage
from app.services.staff_dm_photo import CAPTION_TEXT_MAX, NOT_A_PHOTO, TEXT_TOO_LONG, checked_photo
from app.services.ticket_web_answers import UPLOAD_MAX
from app.services.users_quick import send_staff_dm
from tests.test_group_message_tags import SHOP_A, TagCase

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


class PhotoCase(TagCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sender = AsyncMock()
        opened = patch("app.services.reseller_bots.open_notify_bot_for_user", AsyncMock(return_value=(self.sender, False)))
        opened.start()
        self.addCleanup(opened.stop)
        self.customer = await self.session.get(BotUser, 3)

    async def send(self, text: str, photo: bytes = JPEG) -> None:
        await send_staff_dm(
            self.session, self.customer, text, shop_id=SHOP_A, sender_tg=1, photo=checked_photo(photo, name="../a.jpg")
        )


class PhotoMessageTests(PhotoCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sender.send_photo.return_value = NS(message_id=77, photo=[NS(file_id="small", file_size=1), NS(file_id="big", file_size=9)])

    async def test_the_photo_carries_the_message_and_the_ticket_keeps_both(self) -> None:
        await self.send("<b>سلام</b>")
        sent = self.sender.send_photo.await_args
        self.assertEqual(sent.args[1].data, JPEG)
        self.assertTrue(sent.kwargs["caption"].endswith("<b>سلام</b>"))
        self.assertIsNotNone(sent.kwargs["reply_markup"])
        self.sender.send_message.assert_not_awaited()
        saved = await self.session.scalar(select(TicketMessage).execution_options(populate_existing=True))
        self.assertEqual(
            (saved.body, saved.attachment_file_id, saved.attachment_kind, saved.attachment_name, saved.customer_message_id),
            ("سلام", "big", "photo", "a.jpg", 77),
        )

    async def test_a_text_longer_than_a_caption_or_empty_opens_no_ticket(self) -> None:
        # Telegram counts an emoji as two characters.
        for text in ("x" * (CAPTION_TEXT_MAX + 1), "😀" * (CAPTION_TEXT_MAX // 2 + 1)):
            with self.assertRaisesRegex(ValueError, TEXT_TOO_LONG):
                await self.send(text)
        with self.assertRaises(ValueError):
            await self.send(" ")
        self.assertEqual(await self.session.scalar(select(func.count()).select_from(TicketMessage)), 0)
        self.sender.send_photo.assert_not_awaited()

    async def test_the_longest_text_and_sender_still_fit_the_caption(self) -> None:
        await send_staff_dm(
            self.session, self.customer, "x" * CAPTION_TEXT_MAX, shop_id=SHOP_A, actor="a" * 200, photo=checked_photo(JPEG, name=None)
        )
        caption = self.sender.send_photo.await_args.kwargs["caption"]
        self.assertLessEqual(len(caption), 1024)
        self.assertIn("x" * CAPTION_TEXT_MAX, caption)

    async def test_a_photo_that_was_not_delivered_is_not_kept_as_an_attachment(self) -> None:
        self.sender.send_photo = AsyncMock(side_effect=TelegramForbiddenError(method=None, message="blocked"))
        with self.assertRaises(TelegramForbiddenError):
            await self.send("سلام")
        saved = await self.session.scalar(select(TicketMessage).execution_options(populate_existing=True))
        self.assertIsNone(saved.attachment_file_id)


class PhotoFormTests(unittest.IsolatedAsyncioTestCase):
    async def post(self, data: bytes | None, **headers: str) -> httpx.Response:
        app = FastAPI()

        @app.post("/")
        async def read(request: Request) -> dict:
            if not form_size_ok(request):
                return {"error": "size"}
            try:
                photo = await photo_of(await request.form())
            except ValueError as exc:
                return {"error": str(exc)}
            return {"kind": photo.kind if photo else None}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as client:
            files = {"photo": ("x.jpg", data, "image/jpeg")} if data is not None else {"body": (None, "x")}
            return (await client.post("/", files=files, headers=headers)).json()

    async def test_only_a_real_photo_within_the_limit_is_taken(self) -> None:
        self.assertEqual(await self.post(JPEG), {"kind": "photo"})
        self.assertEqual(await self.post(None), {"kind": None})
        for data in (b"%PDF-1.7", b"<svg onload=x>", b"", JPEG + b"0" * UPLOAD_MAX):
            with self.subTest(data[:8]):
                self.assertEqual(await self.post(data), {"error": NOT_A_PHOTO})

    async def test_a_body_over_the_limit_is_refused_before_it_is_read(self) -> None:
        self.assertEqual(await self.post(JPEG, **{"content-length": str(MAX_BODY_BYTES + 1)}), {"error": "size"})


if __name__ == "__main__":
    unittest.main()
