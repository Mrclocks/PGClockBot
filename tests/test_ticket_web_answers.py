"""Staff answers from a browser: the marks that become Telegram formatting, and the files that may be sent."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram.types import BufferedInputFile

from app.services.ticket_answer_message import AnswerUpload, StaffAnswer, send_staff_answer, sent_attachment
from app.services.ticket_web_answers import UPLOAD_MAX, WebAnswer, answer_upload, light_markup, staff_answer_of

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


class LightMarkupTests(unittest.TestCase):
    def test_marks_become_tags_and_the_plain_text_loses_them(self) -> None:
        plain, marked = light_markup("**a** __b__ `c` [d](https://e.io/x?y=1&z=2)")
        self.assertEqual(plain, "a b c d (https://e.io/x?y=1&z=2)")
        self.assertEqual(marked, '<b>a</b> <i>b</i> <code>c</code> <a href="https://e.io/x?y=1&amp;z=2">d</a>')

    def test_text_without_marks_is_left_plain(self) -> None:
        self.assertEqual(light_markup("hi <b>x</b>"), ("hi <b>x</b>", None))

    def test_written_html_is_escaped_inside_marks(self) -> None:
        _plain, marked = light_markup('**<img src=x onerror="y">**')
        self.assertEqual(marked, "<b>&lt;img src=x onerror=&quot;y&quot;&gt;</b>")

    def test_only_web_links_become_links(self) -> None:
        for text in ("[x](javascript:alert(1))", "[x](tg://resolve)", '[x](https://a.io" onclick="y)'):
            with self.subTest(text=text):
                self.assertNotIn("<a ", light_markup(text)[1] or "")

    def test_marks_that_would_not_nest_fall_back_to_plain_text(self) -> None:
        self.assertEqual(light_markup("**a [b** c](https://x.io)")[1], None)


class AnswerUploadTests(unittest.TestCase):
    def test_a_photo_is_known_by_its_bytes_and_its_name_cannot_climb_folders(self) -> None:
        upload = answer_upload(PNG, name="../../etc/shot.png")
        self.assertEqual((upload.kind, upload.name), ("photo", "shot.png"))

    def test_pdf_and_text_files_go_as_documents(self) -> None:
        self.assertEqual(answer_upload(b"%PDF-1.7 ...", name="a.pdf").kind, "document")
        self.assertEqual(answer_upload("سلام".encode(), name="a.txt").kind, "document")

    def test_other_files_empty_files_and_large_files_are_refused(self) -> None:
        for data in (b"MZ\x90\x00\xff\xfe", b"", b"%PDF-" + b"0" * UPLOAD_MAX, b"text\x00with nul"):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                answer_upload(data, name="x.png")

    def test_a_browser_answer_with_only_a_file_still_has_a_file(self) -> None:
        answer = staff_answer_of(WebAnswer("", PNG, "a.png"))
        self.assertTrue(answer.needs_message)
        self.assertEqual(answer.upload.kind, "photo")


class UploadSendingTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_uploaded_photo_is_sent_as_a_photo_with_the_answer_as_caption(self) -> None:
        bot = MagicMock(send_photo=AsyncMock(return_value="sent"), send_document=AsyncMock())
        answer = StaffAnswer("see <this>", upload=AnswerUpload(PNG, "a.png", "photo"))
        await send_staff_answer(bot, 5, ticket_id=3, subject="s", answer=answer, markup=None)
        file = bot.send_photo.await_args.args[1]
        self.assertIsInstance(file, BufferedInputFile)
        self.assertEqual(file.filename, "a.png")
        self.assertIn("see &lt;this&gt;", bot.send_photo.await_args.kwargs["caption"])
        bot.send_document.assert_not_awaited()

    def test_the_ticket_keeps_the_file_id_telegram_gave_the_sent_file(self) -> None:
        sent = SimpleNamespace(photo=[SimpleNamespace(file_id="small", file_size=1),
                                      SimpleNamespace(file_id="big", file_size=9)], document=None)
        kept = sent_attachment(sent, AnswerUpload(PNG, "a.png", "photo"))
        self.assertEqual((kept.file_id, kept.kind, kept.name, kept.size), ("big", "photo", "a.png", 9))
