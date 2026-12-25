"""The assistant on panel pages: no trace while off, owner only, escaped answers, and no AI until a message."""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, patch

from app.api.assistant_chat_pages import card_href
from app.db.models import AssistantModel, BotUser
from app.services import assistant_chat, assistant_settings
from app.services.assistant_actions import ALREADY_DECIDED
from app.services.assistant_cards import Card, CardKind
from app.services.secret_box import encrypt_secret
from app.services.users import clear_settings_cache
from tests.assistant_support import API_KEY, FakeProvider, say, use
from tests.test_update_owner_only import (
    OWNER_SESSION, PG_STAFF_SESSION, PRINCIPAL_SESSION, SHOP_SESSION, RoutesHarness,
)

WINDOW = "/assistant/window"
ASK = "/assistant/ask"
CHANGE = "/assistant/change"
CUSTOMER = 501
HOSTILE = "<img src=x onerror=alert(1)>"


class AssistantWindowTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        from app.api import app as app_module

        self.sessions = app_module.SessionLocal
        patcher = patch("app.api.assistant_chat_pages.SessionLocal", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        for clean in (clear_settings_cache, assistant_settings.invalidate_cache, assistant_chat._in_work.clear):
            clean()
            self.addCleanup(clean)
        async with self.sessions() as session:
            session.add(BotUser(id=CUSTOMER, telegram_id=777001, referral_code="zz", full_name=HOSTILE))
            await session.commit()

    async def switch(self, enabled: bool, *, model: bool = True) -> None:
        async with self.sessions() as session:
            if model:
                session.add(AssistantModel(
                    provider="claude", base_url="https://api.anthropic.com/v1", model_name="m-1", role="main",
                    api_key_encrypted=encrypt_secret(API_KEY), tools_ok=True,
                ))
            await assistant_settings.set_enabled(session, enabled)
            await session.commit()

    async def ask(self, provider: FakeProvider, body: object, session: dict = OWNER_SESSION, csrf: str = "token", path: str = ASK):
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": csrf, "origin": "http://panel.test"}
        with provider.patch():
            return await self.client.post(path, json=body, headers=headers)

    async def test_while_off_a_page_has_no_trace_of_it_and_both_routes_refuse(self) -> None:
        page = await self.call(OWNER_SESSION, "GET", "/users")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("asst-", page.text)
        self.assertNotIn("assistant-button", page.text)
        self.assertEqual((await self.call(OWNER_SESSION, "GET", WINDOW)).status_code, 404)
        provider = FakeProvider()
        self.assertIn(assistant_chat.OFF, (await self.ask(provider, {"text": "سلام"})).json()["html"])
        self.assertEqual(provider.requests, [])

    async def test_while_on_a_page_loads_only_the_button(self) -> None:
        await self.switch(True)
        page = await self.call(OWNER_SESSION, "GET", "/users")
        self.assertIn("data-assistant-button", page.text)
        self.assertNotIn('<script src="/static/assistant.js', page.text)
        self.assertNotIn('rel="stylesheet" href="/static/assistant.css', page.text)
        await self.switch(False, model=False)
        self.assertNotIn("data-assistant-button", (await self.call(OWNER_SESSION, "GET", "/users")).text)

    async def test_a_shop_owner_gets_no_button_and_no_route(self) -> None:
        await self.switch(True)
        home = await self.call(SHOP_SESSION, "GET", "/home")
        self.assertNotIn("data-assistant-button", home.text)
        provider = FakeProvider()
        for session in (SHOP_SESSION, PRINCIPAL_SESSION, PG_STAFF_SESSION):
            self.assertEqual((await self.call(session, "GET", WINDOW)).status_code, 303)
            self.assertEqual((await self.ask(provider, {"text": "سلام"}, session)).status_code, 303)
        self.assertEqual(provider.requests, [])

    async def test_opening_asks_nothing_of_a_provider_and_escapes_the_customer(self) -> None:
        await self.switch(True)
        provider = FakeProvider()
        with provider.patch():
            window = await self.call(OWNER_SESSION, "GET", f"{WINDOW}?customer={CUSTOMER}")
        self.assertEqual(provider.requests, [])
        self.assertIn("&lt;img src=x", window.text)
        self.assertNotIn(HOSTILE, window.text)

    async def test_without_a_model_the_window_shows_how_to_start(self) -> None:
        await self.switch(True, model=False)
        self.assertIn("/settings/assistant/models/new", (await self.call(OWNER_SESSION, "GET", WINDOW)).text)
        answer = (await self.ask(FakeProvider(), {"text": "سلام"})).json()
        self.assertIn("/settings/assistant/models/new", answer["html"])

    async def test_an_answer_is_escaped_linked_and_there_on_the_next_page(self) -> None:
        await self.switch(True)
        provider = FakeProvider(use("find_customers", {"query": "onerror"}), say("<script>x</script>"))
        response = await self.ask(provider, {"text": "پیدا کن", "customer": CUSTOMER, "chat_key": "../x"})
        answer = response.json()
        self.assertRegex(answer["chat_key"], r"^[0-9a-f]{16}$")
        for page in (answer["html"], (await self.call(OWNER_SESSION, "GET", WINDOW)).text):
            self.assertIn(f'href="/users/{CUSTOMER}/edit"', page)
            self.assertIn("&lt;script&gt;x", page)
            self.assertNotIn("<script>x", page)
            self.assertNotIn(HOSTILE, page)

    async def prepare_block(self) -> int:
        """A prepared block of the hostile customer; the number is the change's own."""
        await self.switch(True)
        provider = FakeProvider(use("change_customer_block", {"customer_id": CUSTOMER, "state": "blocked"}))
        page = (await self.ask(provider, {"text": "این مشتری را مسدود کن"})).json()["html"]
        self.assertIn("&lt;img", page)
        self.assertNotIn(HOSTILE, page)
        self.assertEqual(page.count("data-assistant-decide"), 2)
        return int(re.search(r'data-assistant-change="(\d+)"', page).group(1))

    async def is_blocked(self) -> bool:
        async with self.sessions() as session:
            return bool((await session.get(BotUser, CUSTOMER)).is_blocked)

    async def test_a_prepared_change_is_applied_by_its_button_once(self) -> None:
        number = await self.prepare_block()
        self.assertFalse(await self.is_blocked())
        with patch("app.services.assistant_changes.notify_account_edit", AsyncMock()) as notified:
            done, again = [
                (await self.ask(FakeProvider(), {"id": number, "approve": True}, path=CHANGE)).json() for _ in range(2)
            ]
        self.assertTrue(await self.is_blocked())
        notified.assert_awaited_once()
        self.assertEqual((done["error"], "انجام شد" in done["html"], "data-assistant-decide" in done["html"]), ("", True, False))
        self.assertEqual((again["error"], "انجام شد" in again["html"]), (ALREADY_DECIDED, True))
        # The chat shows what became of it, not the old buttons.
        window = (await self.call(OWNER_SESSION, "GET", WINDOW)).text
        self.assertIn("انجام شد", window)
        self.assertNotIn("data-assistant-decide", window)

    async def test_the_change_route_is_the_owners_and_checks_its_input(self) -> None:
        number = await self.prepare_block()
        body = {"id": number, "approve": True}
        self.assertEqual((await self.ask(FakeProvider(), body, csrf="wrong", path=CHANGE)).status_code, 403)
        for session in (SHOP_SESSION, PRINCIPAL_SESSION, PG_STAFF_SESSION):
            self.assertEqual((await self.ask(FakeProvider(), body, session, path=CHANGE)).status_code, 303)
        for wrong, status in (
            ({"id": number}, 400), ({"id": number, "approve": "yes"}, 400), ({"id": True, "approve": True}, 400),
            ({"id": number + 1, "approve": True}, 404), ([1], 400),
        ):
            self.assertEqual((await self.ask(FakeProvider(), wrong, path=CHANGE)).status_code, status)
        await self.switch(False, model=False)
        self.assertEqual((await self.ask(FakeProvider(), body, path=CHANGE)).json()["error"], assistant_chat.OFF)
        self.assertFalse(await self.is_blocked())

    async def test_suggestions_follow_the_page_and_the_answer(self) -> None:
        await self.switch(True)
        window = (await self.call(OWNER_SESSION, "GET", f"{WINDOW}?page=plans")).text
        self.assertIn('data-ask="لیست پلن‌ها"', window)
        answer = (await self.ask(FakeProvider(), {"text": "لیست پلن‌ها", "page": "plans"})).json()
        texts = [item["text"] for item in answer["suggestions"]]
        self.assertTrue(texts)
        self.assertNotIn("لیست پلن‌ها", texts)

    async def test_an_empty_chat_starts_with_the_day_and_the_open_page(self) -> None:
        await self.switch(True)

        def offered(html: str) -> list[str]:
            return re.findall(r'data-ask="([^"]+)"', html.split('class="asst-start"')[1].split("data-assistant-chips")[0])

        window = (await self.call(OWNER_SESSION, "GET", WINDOW)).text
        self.assertEqual(offered(window), ["فروش امروز", "سرویس‌های رو به پایان", "رسیدهای منتظر", "تیکت‌های بی‌پاسخ"])
        plans = (await self.call(OWNER_SESSION, "GET", f"{WINDOW}?page=plans")).text
        self.assertEqual(offered(plans)[:2], ["لیست پلن‌ها", "فروش امروز"])
        his = (await self.call(OWNER_SESSION, "GET", f"{WINDOW}?customer={CUSTOMER}")).text
        self.assertEqual(offered(his)[:2], ["سرویس‌های این مشتری", "سفارش‌های این مشتری"])

    async def test_an_answer_can_be_copied_and_only_a_passing_problem_sent_again(self) -> None:
        await self.switch(True)
        answer = (await self.ask(FakeProvider(), {"text": "لیست پلن‌ها"})).json()["html"]
        self.assertIn('data-copy="', answer)
        self.assertNotIn("data-assistant-again", answer)
        too_long = (await self.ask(FakeProvider(), {"text": "س" * 5000})).json()["html"]
        self.assertNotIn("data-assistant-again", too_long)
        with patch("app.api.assistant_chat_pages.ask", side_effect=assistant_chat.AssistantProblem(assistant_chat.Problem.PROVIDER, "x")):
            late = (await self.ask(FakeProvider(), {"text": "سلام"})).json()["html"]
        self.assertIn("data-assistant-again", late)

    async def test_bad_requests_reach_no_provider(self) -> None:
        await self.switch(True)
        provider = FakeProvider()
        self.assertEqual((await self.ask(provider, {"text": "سلام"}, csrf="wrong")).status_code, 403)
        self.assertEqual((await self.ask(provider, ["x"])).status_code, 400)
        self.assertEqual((await self.ask(provider, {"text": {"a": 1}, "customer": True})).status_code, 200)
        self.assertEqual(provider.requests, [])

    async def test_a_crash_gives_a_safe_line(self) -> None:
        await self.switch(True)
        broken = AsyncMock(side_effect=RuntimeError("secret detail"))
        with patch("app.api.assistant_chat_pages.ask", broken), self.assertLogs(level="ERROR"):
            response = await self.ask(FakeProvider(), {"text": "سلام"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("secret detail", response.text)

    def test_only_panel_paths_become_links(self) -> None:
        for target, href in (("/finance", "/finance"), ("//evil.example", ""), ("adm:payments", ""), ("javascript:x", "")):
            for kind in (CardKind.PLACE, CardKind.SETTING):
                self.assertEqual(card_href(Card(kind, "x", target=target)), href)
        self.assertEqual(card_href(Card(CardKind.PLAN, "x", entity_id=5)), "/plans/5/edit")
        self.assertEqual(card_href(Card(CardKind.ACTION, "x", entity_id=5, target="/finance")), "")
