"""Fewer model steps: known requests need none, one is enough when the results are the answer."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.db.models import ResellerProfile
from app.services import assistant_catalog_queries, assistant_loop
from app.services import assistant_suggestions as suggestions
from app.services.assistant_actions import Asker
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import AssistantProblem, Problem, ask, suggestions_for
from app.services.assistant_loop import only_promises
from app.services.assistant_model_check import connect_model, retest_model
from app.services.assistant_models import list_rows, load_targets
from app.services.assistant_providers import CUSTOM, build_target
from app.services.assistant_shortcuts import _PHRASES, bare_phrase, find_shortcut
from app.services.assistant_tools import TOOLS
from app.services.pasarguard import PasarGuardError
from tests.assistant_support import API_KEY, SHOP, AssistantCase, FakeProvider, say, use
from tests.test_assistant_providers import openai_answer, right_answer


class ShortcutPhraseTests(unittest.TestCase):
    def test_people_ask_the_same_thing_in_many_ways(self) -> None:
        for text, tool in {
            "لیست پلن های منو بیار": "find_plans", "پلن‌هام رو نشون بده": "find_plans", "پلن ها": "find_plans",
            "کاربران پاسارگارد من چندتاس": "panel_status", "كاربران پاسارگارد چند تا هستند؟": "panel_status",
            "فروش این هفته": "sales_report", "فروش امروز چقدر بوده؟": "sales_report", "رسیدهای منتظر": "find_payments",
            "سرویس‌های رو به پایان": "find_services", "تیکت‌های بی‌پاسخ": "find_tickets",
        }.items():
            with self.subTest(text=text):
                self.assertEqual(find_shortcut(text).tool, tool)

    def test_a_word_more_goes_to_the_model(self) -> None:
        for text in (
            "قیمت پلن یک ماهه رو ۲۰۰ کن", "پلن‌های بالای ۵۰ گیگ", "فروش امروز علی", "سلام", "", "بیار", "چرا فروش امروز کمه؟",
            "پلن را حذف کن", "سرویس‌های فعال علی",
        ):
            with self.subTest(text=text):
                self.assertIsNone(find_shortcut(text))

    def test_every_phrase_means_one_thing_and_its_tool_takes_it(self) -> None:
        tools = {tool.name: tool for tool in TOOLS}
        seen: dict[str, object] = {}
        for shortcut, phrases in _PHRASES:
            self.assertIsNotNone(tools[shortcut.tool].run)
            tools[shortcut.tool].read({**shortcut.arguments, **({"customer_id": 1} if shortcut.for_customer else {})})
            for phrase in phrases:
                self.assertIs(seen.setdefault(bare_phrase(phrase), shortcut), shortcut, phrase)

    def test_every_suggestion_is_answered_without_a_model(self) -> None:
        texts = {v for k, v in vars(suggestions).items() if k.isupper() and isinstance(v, str)}
        for group in (suggestions._GENERAL, *suggestions._BY_PAGE.values(), *suggestions._AFTER.values()):
            texts.update(group)
        self.assertGreater(len(texts), 12)
        for text in texts:
            self.assertIsNotNone(find_shortcut(text), text)


class PromiseTests(unittest.TestCase):
    def test_announced_work_is_not_an_answer(self) -> None:
        for text in ("", "درخواست گزارش فروش هفتگی رو بررسی می‌کنم.", "چند لحظه صبر کنید", "الان لیست را می‌آورم"):
            self.assertTrue(only_promises(text), text)
        for text in ("سلام، چه کمکی از من برمی‌آید؟", "کدام علی را بررسی می‌کنم؟", "۳ سرویس رو به پایان است."):
            self.assertFalse(only_promises(text), text)


class FastAnswerTests(AssistantCase):
    async def said(self, question: str, *replies: object, asker: Asker | None = None, **options: object):
        self.provider = FakeProvider(*replies)
        with self.provider.patch():
            return await ask(self.Session, asker or self.asker, question, **options)

    def panel(self, stats: object) -> MagicMock:
        nodes = [{"name": "آلمان", "status": "connected"}, {"name": "ترکیه", "status": "error"}]
        pg = MagicMock(get_system_stats=AsyncMock(side_effect=[stats]), get_nodes=AsyncMock(return_value=nodes))
        patcher = patch.object(assistant_catalog_queries, "get_pg", return_value=pg)
        patcher.start()
        self.addCleanup(patcher.stop)
        return pg

    async def test_plans_are_listed_without_a_model(self) -> None:
        await self.switch(True)
        answer = await self.said("لیست پلن های منو بیار")
        self.assertEqual([c.title for c in answer.cards], ["یک ماهه ۳۰ گیگ", "پلن قدیمی"])
        self.assertIn("۱۵۰٬۰۰۰ تومان", answer.cards[0].subtitle)
        self.assertEqual((answer.text, self.provider.requests), ("۲ پلن دارید.", []))

    async def test_pasarguard_users_are_counted_and_an_outage_is_said(self) -> None:
        await self.switch(True)
        self.panel({"total_user": 230, "online_users": 41, "active_users": 180, "expired_users": 20, "limited_users": 10,
                    "disabled_users": 5, "on_hold_users": 15})
        answer = await self.said("کاربران پاسارگارد من چندتاس")
        self.assertIn("۲۳۰ کاربر", answer.text)
        self.assertIn("ترکیه", answer.text)
        self.panel(PasarGuardError("internal detail"))
        with self.assertRaises(AssistantProblem) as caught, self.assertLogs(assistant_catalog_queries.logger, "WARNING"):
            await self.said("وضعیت پاسارگارد")
        self.assertEqual(str(caught.exception), assistant_catalog_queries.PANEL_SILENT)

    async def test_a_shop_gets_its_own_plans_and_nothing_of_the_platform(self) -> None:
        await self.switch(True)
        answer = await self.said("لیست پلن‌ها", asker=self.shop_asker)
        self.assertEqual([c.title for c in answer.cards], ["پلن آریا"])
        for question in ("کاربران پاسارگارد", "نماینده‌ها", "تنظیمات روشن"):
            with self.assertRaises(AssistantProblem) as caught:
                await self.said(question, asker=self.shop_asker)
            self.assertEqual(str(caught.exception), assistant_catalog_queries.OWNER_ONLY)

    async def test_this_customer_is_the_open_page_or_the_last_answer(self) -> None:
        await self.switch(True)
        answer = await self.said("سرویس‌های این مشتری", customer_id=1)
        self.assertEqual(len([c for c in answer.cards if c.kind is CardKind.SERVICE]), 3)
        found = await self.said("@ali_r")
        orders = await self.said("سفارش‌های این مشتری", chat_key=found.chat_key)
        self.assertEqual({c.entity_id for c in orders.cards}, {70, 71})
        with self.assertRaises(AssistantProblem) as caught:
            await self.said("سفارش‌های این مشتری")
        self.assertEqual(caught.exception.kind, Problem.SETUP)
        with self.assertRaises(AssistantProblem):
            await self.said("سرویس‌های این مشتری", customer_id=3)

    async def test_resellers_and_best_sellers(self) -> None:
        await self.switch(True)
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=SHOP))
            await session.commit()
        self.assertEqual([(c.entity_id, c.subtitle) for c in (await self.said("نماینده‌ها")).cards], [(SHOP, "۱ مشتری")])
        best = await self.said("بهترین مشتریان")
        self.assertEqual([c.entity_id for c in best.cards], [1])
        self.assertIn("۱۴۵٬۰۰۰", best.text)

    async def test_results_that_are_the_answer_end_after_one_step(self) -> None:
        await self.connect()
        answer = await self.said("فروش هفته چطوره", use("sales_report", {"period": "week", "finish": True}))
        self.assertIn("۱۴۵٬۰۰۰", answer.text)
        self.assertEqual(len(self.provider.requests), 1)
        # Nothing found: the model gets a chance to look another way.
        answer = await self.said("نوید", use("find_customers", {"query": "نوید", "finish": True}), say("نبود"))
        self.assertEqual((answer.text, len(self.provider.requests)), ("نبود", 2))

    async def test_a_promise_is_answered_with_one_reminder(self) -> None:
        await self.connect()
        promise = say("درخواست گزارش فروش هفتگی رو بررسی می‌کنم.")
        answer = await self.said("فروش چطوره", promise, use("sales_report", {"period": "week", "finish": True}))
        self.assertIn("فروش", answer.text)
        self.assertEqual(self.provider.bodies[1]["messages"][-1]["content"], assistant_loop.DO_IT_NOW)
        again = await self.said("فروش چطوره", promise, promise)
        self.assertEqual((again.text, len(self.provider.requests)), ("درخواست گزارش فروش هفتگی رو بررسی می‌کنم.", 2))

    async def test_low_effort_is_asked_for_and_dropped_for_a_model_that_refuses_it(self) -> None:
        await self.connect()
        await self.said("سلام", 400, say("سلام"))
        self.assertEqual([b.get("output_config") for b in self.provider.bodies], [{"effort": "low"}, None])
        await self.said("سلام", say("سلام"))
        self.assertNotIn("output_config", self.provider.bodies[0])

    async def test_one_question_opens_one_connection(self) -> None:
        await self.connect()
        provider = FakeProvider(use("find_orders", {}), say("بفرمایید"))
        with provider.patch(), patch.object(
            assistant_loop, "provider_connection", wraps=assistant_loop.provider_connection
        ) as opened:
            await ask(self.Session, self.asker, "سفارش‌ها")
        self.assertEqual((opened.call_count, len(provider.requests)), (1, 2))


class CustomClaudeTests(AssistantCase):
    """A reseller of Claude models may answer in Claude's own format, which is faster."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch("app.services.assistant_providers.ensure_host_resolves_public")
        patcher.start()
        self.addCleanup(patcher.stop)

    def service(self, native_path: str) -> FakeProvider:
        """Claude's format at ``native_path`` only; the OpenAI one everywhere."""
        provider = FakeProvider()

        def reply(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            provider.requests.append(request)
            if request.url.path == native_path:
                return httpx.Response(200, json=right_answer(body))
            if request.url.path.endswith("/chat/completions"):
                block = right_answer({"messages": [body["messages"][-1]]})["content"][-1]
                message = {"content": block.get("text")}
                if block["type"] == "tool_use":
                    called = {"name": block["name"], "arguments": json.dumps(block["input"])}
                    message["tool_calls"] = [{"id": "c", "type": "function", "function": called}]
                return httpx.Response(200, json=openai_answer({"role": "assistant", **message}))
            return httpx.Response(404)

        provider._answer = reply
        return provider

    async def connect_custom(self, native_path: str, model: str = "claude-x") -> tuple[str, str]:
        target = build_target(CUSTOM, model, API_KEY, custom_url="https://ai.example.com/")
        with self.service(native_path).patch():
            await connect_model(self.Session, target, shop_id=None)
        async with self.Session() as session:
            [target] = await load_targets(session, shop_id=None)
        return target.preset.key, target.base_url

    async def test_the_own_format_is_found_and_kept(self) -> None:
        self.assertEqual(await self.connect_custom("/v1/messages"), ("custom-claude", "https://ai.example.com/v1"))
        async with self.Session() as session:
            self.assertEqual([row.provider_label for row in await list_rows(session, shop_id=None)], ["سرویس دیگر"])

    async def test_without_it_the_common_format_stays(self) -> None:
        self.assertEqual(await self.connect_custom("/none"), (CUSTOM, "https://ai.example.com"))

    async def test_another_model_is_not_probed(self) -> None:
        self.assertEqual(await self.connect_custom("/v1/messages", "gpt-x"), (CUSTOM, "https://ai.example.com"))

    async def test_a_retest_moves_an_older_model_to_it(self) -> None:
        model_id = await self.connect(provider=CUSTOM, base_url="https://ai.example.com", model_name="claude-x")
        with self.service("/v1/messages").patch():
            await retest_model(self.Session, model_id, shop_id=None)
        async with self.Session() as session:
            [target] = await load_targets(session, shop_id=None)
        self.assertEqual((target.preset.key, target.base_url), ("custom-claude", "https://ai.example.com/v1"))


class SuggestionTests(AssistantCase):
    async def offered(self, *, page: str = "", customer_id: int = 0, chat_key: str = "", asker: Asker | None = None) -> list[str]:
        async with self.Session() as session:
            found = await suggestions_for(
                session, asker or self.asker, chat_key=chat_key, page=page, customer_id=customer_id
            )
        self.assertLessEqual(len(found), suggestions.SHOWN)
        self.assertEqual(len({item.text for item in found}), len(found))
        return [item.label for item in found]

    async def test_waiting_work_comes_with_its_count(self) -> None:
        labels = await self.offered()
        self.assertIn("۱ رسید منتظر", labels)
        self.assertIn("۱ تیکت بی‌پاسخ", labels)

    async def test_the_open_page_leads(self) -> None:
        self.assertEqual((await self.offered(page="plans"))[0], suggestions.PLANS)
        self.assertEqual((await self.offered(customer_id=1))[0], suggestions.HIS_SERVICES)
        self.assertNotEqual(await self.offered(page="plans"), await self.offered(page="finance"))

    async def test_what_was_just_asked_is_not_offered_again(self) -> None:
        await self.switch(True)
        with FakeProvider().patch():
            answer = await ask(self.Session, self.asker, "لیست پلن های منو بیار")
        labels = await self.offered(page="plans", chat_key=answer.chat_key)
        self.assertNotIn(suggestions.PLANS, labels)
        self.assertIn(suggestions.TOP_PLANS, labels)

    async def test_the_general_ones_take_turns(self) -> None:
        async def at(hour: int) -> list[str]:
            moment = datetime(2026, 12, 1, hour, tzinfo=timezone.utc)
            with patch.object(suggestions, "datetime", MagicMock(now=lambda _tz: moment)):
                return await self.offered(asker=Asker("x", self.shop_asker.scope))

        self.assertNotEqual(await at(10), await at(12))

    def test_one_customer_is_in_focus_not_several(self) -> None:
        ali, mina = Card(CardKind.CUSTOMER, "ع", entity_id=1), Card(CardKind.CUSTOMER, "م", entity_id=4)
        service = Card(CardKind.SERVICE, "س", entity_id=1)
        for cards, focus in (((ali, service), 1), ((ali, mina), 0), ((service,), 0), ((), 0)):
            self.assertEqual(suggestions.focused_customer(cards), focus)
