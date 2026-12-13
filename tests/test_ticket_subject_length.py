"""A ticket subject is a short title: at most 30 characters in the bot, the Mini App and the web panel.

A longer one is refused with a message asking for a shorter subject; nothing is cut silently and no
ticket is written.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from app.bot.handlers import support
from app.bot.handlers.support import SupportStates
from app.db.models import Ticket
from app.services import panel_tickets
from app.services.customer_support import SUBJECT_PROMPT, SupportError, clean_subject, short_subject
from app.services.ticket_rules import SUBJECT_HINT, SUBJECT_MAX, SUBJECT_TOO_LONG
from tests.test_bot_support_limits import BotSupportCase
from tests.test_delete_reason_browser_e2e import _launch
from tests.test_message_variables_entry import _page
from tests.test_miniapp_support import MiniAppSupportTestCase
from tests.test_psp_gateway_fields_browser_e2e import _serve

RESELLER = {"role": "reseller", "bot_user_id": 9, "username": "shop"}
LONGEST = "ب" * SUBJECT_MAX
TOO_LONG = "ب" * (SUBJECT_MAX + 1)


class SubjectRuleTests(unittest.TestCase):
    def test_the_limit_is_thirty_characters(self) -> None:
        self.assertEqual(SUBJECT_MAX, 30)

    def test_a_subject_up_to_the_limit_is_kept_as_written(self) -> None:
        self.assertEqual(clean_subject(f"  {LONGEST}  "), LONGEST)

    def test_a_longer_subject_asks_for_a_shorter_one(self) -> None:
        with self.assertRaises(SupportError) as caught:
            clean_subject(TOO_LONG)
        self.assertEqual(str(caught.exception), SUBJECT_TOO_LONG)
        self.assertIn("کوتاه‌تر بنویسید", SUBJECT_TOO_LONG)
        self.assertIn("۳۰", SUBJECT_TOO_LONG)

    def test_the_prompt_tells_the_customer_to_keep_it_short(self) -> None:
        self.assertIn(SUBJECT_HINT, SUBJECT_PROMPT)
        self.assertIn("کوتاه", SUBJECT_HINT)
        self.assertIn("۳۰", SUBJECT_HINT)

    def test_a_subject_the_bot_writes_itself_fits_the_limit(self) -> None:
        question = "❓ چرا بعد از تمدید سرویس، اتصال من هنوز برقرار نمی‌شود؟"
        subject = short_subject(question)
        self.assertLessEqual(len(subject), SUBJECT_MAX)
        self.assertTrue(subject.endswith("…"))
        self.assertEqual(clean_subject(subject), subject)
        self.assertEqual(short_subject("❓ قیمت"), "❓ قیمت")


class BotSubjectTests(BotSupportCase):
    async def test_a_long_subject_is_refused_with_a_message_and_the_prompt_stays(self) -> None:
        await self.state.set_state(SupportStates.subject)
        message = await self.run_step(support.support_subject, TOO_LONG)
        message.answer.assert_awaited_once_with(SUBJECT_TOO_LONG)
        self.assertEqual(await self.state.get_state(), SupportStates.subject.state)
        self.assertNotIn("subject", await self.state.get_data())

    async def test_a_subject_at_the_limit_moves_on_to_the_message(self) -> None:
        await self.state.set_state(SupportStates.subject)
        message = await self.run_step(support.support_subject, LONGEST)
        message.answer.assert_not_awaited()
        self.assertEqual((await self.state.get_data())["subject"], LONGEST)
        self.assertEqual(self.ask_text.await_args.kwargs["fsm_state"], SupportStates.body)

    async def test_the_subject_prompt_says_to_keep_it_short(self) -> None:
        async with self.Session() as session:
            await support.ask_category_or_subject(MagicMock(), session, self.state, edit=False)
        self.assertEqual(self.ask_text.await_args.kwargs["prompt"], SUBJECT_PROMPT)


class MiniAppSubjectTests(MiniAppSupportTestCase):
    async def test_a_long_subject_is_refused_with_the_shorter_subject_message(self) -> None:
        refused = await self.open_ticket(subject=TOO_LONG)
        self.assertEqual(refused.status_code, 400)
        self.assertIn(SUBJECT_TOO_LONG, refused.text)
        self.assertEqual(await self.count(Ticket), 0)
        self.notify_new.assert_not_awaited()

    async def test_a_subject_at_the_limit_opens_the_ticket(self) -> None:
        opened = await self.open_ticket(subject=LONGEST)
        self.assertEqual(opened.status_code, 200, opened.text)
        ticket = await self.session.get(Ticket, opened.json()["ticket_id"])
        self.assertEqual(ticket.subject, LONGEST)

    async def test_the_support_page_sends_the_limit_and_the_hint(self) -> None:
        overview = (await self.client.get("/api/mini/support")).json()
        self.assertEqual((overview["subject_max"], overview["subject_hint"]), (SUBJECT_MAX, SUBJECT_HINT))


def _new_ticket_page() -> str:
    return _page("tickets.html", "/tickets", RESELLER, can_create=True, open_new=True, panel_tickets=[],
                 tg_tickets=[], tg_rows=[], show_tg=False, priority_labels=panel_tickets.PRIORITY_LABELS,
                 status_labels={}, status_badge={}, priority_badge={}, support_tabs=[],
                 subject_max=SUBJECT_MAX, subject_hint=SUBJECT_HINT, subject_too_long=SUBJECT_TOO_LONG)


class PanelSubjectTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _session() -> MagicMock:
        session = MagicMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
        return session

    async def test_a_long_subject_is_refused_before_anything_is_written(self) -> None:
        session = self._session()
        with self.assertRaises(ValueError) as caught:
            await panel_tickets.create_ticket(session, RESELLER, subject=TOO_LONG, body="متن")
        self.assertEqual(str(caught.exception), SUBJECT_TOO_LONG)
        session.add.assert_not_called()
        session.commit.assert_not_awaited()

    async def test_a_subject_at_the_limit_is_saved_whole(self) -> None:
        session = self._session()
        ticket = await panel_tickets.create_ticket(session, RESELLER, subject=f" {LONGEST} ", body="متن")
        self.assertEqual(ticket.subject, LONGEST)
        session.commit.assert_awaited_once()

    def test_the_new_ticket_form_says_to_keep_it_short_and_checks_the_length(self) -> None:
        form = _new_ticket_page().split('action="/tickets/panel/create"', 1)[1].split("</form>", 1)[0]
        self.assertIn(f'pattern=".{{3,{SUBJECT_MAX}}}"', form)
        self.assertIn(f'title="{SUBJECT_TOO_LONG}"', form)
        self.assertIn(SUBJECT_HINT, form)
        self.assertNotIn('maxlength="255"', form)


class PanelSubjectBrowserTests(unittest.TestCase):
    def test_a_long_subject_shows_the_shorter_subject_message_and_is_not_sent(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server, port = _serve(_new_ticket_page())
        try:
            with sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport={"width": 390, "height": 844})
                    posts: list[str] = []
                    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
                    page.goto(f"http://127.0.0.1:{port}/settings")
                    modal = page.locator("#modal-ticket-new")
                    modal.locator('input[name="subject"]').fill(TOO_LONG)
                    modal.locator('textarea[name="body"]').fill("متن")
                    modal.locator('button[type="submit"]').click()
                    page.wait_for_timeout(300)
                    errors = modal.locator(".field-error").all_inner_texts()
                finally:
                    browser.close()
        finally:
            server.should_exit = True
        self.assertIn(SUBJECT_TOO_LONG, [text.strip() for text in errors])
        self.assertEqual(posts, [])


if __name__ == "__main__":
    unittest.main()
