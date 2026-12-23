"""The assistant: silent while off, exact finds without AI, one shop only, and no private data sent out."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import func, select, update

from app.db.models import AssistantMessage, AssistantModel, AssistantUsage
from app.services import assistant_chat as chat
from app.services import assistant_loop, assistant_settings
from app.services.assistant_cards import CardKind
from app.services.assistant_chat import AssistantProblem, Problem, ask
from app.services.assistant_model_check import retest_model
from app.services.assistant_providers import ProviderError
from app.services.assistant_usage import current_month
from tests.assistant_support import (
    API_KEY, BACKUP_KEY, SHOP, TOKEN, AssistantCase, FakeProvider, say, use,
)

LINK = f"https://sub.example.com/sub/{TOKEN}"


class ChatTests(AssistantCase):
    async def refused(self, provider: FakeProvider, question: str = "سلام", **options: object) -> AssistantProblem:
        with provider.patch(), self.assertRaises(AssistantProblem) as caught:
            await ask(self.Session, self.asker, question, **options)
        return caught.exception

    async def answer(self, provider: FakeProvider, question: str, asker=None, **options: object) -> chat.Answer:
        with provider.patch():
            return await ask(self.Session, asker or self.asker, question, **options)

    async def count(self, model: type) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(model)))

    async def test_a_new_install_is_off_and_does_nothing(self) -> None:
        provider = FakeProvider()
        for question in ("علی رضایی رو پیدا کن", "#70"):
            problem = await self.refused(provider, question)
            self.assertEqual((problem.kind, str(problem)), (Problem.OFF, chat.OFF))
        self.assertEqual((provider.requests, await self.count(AssistantMessage), await self.count(AssistantUsage)), ([], 0, 0))

    async def test_switching_off_stops_the_next_message_but_keeps_the_models(self) -> None:
        await self.connect()
        await self.switch(False)
        provider = FakeProvider()
        self.assertEqual((await self.refused(provider)).kind, Problem.OFF)
        self.assertEqual(provider.requests, [])
        await self.switch(True)
        self.assertEqual((await self.answer(FakeProvider(say("سلام")), "سلام")).text, "سلام")

    async def test_exact_requests_are_found_without_a_model(self) -> None:
        await self.switch(True)
        expected = {
            "#70": (CardKind.ORDER, 70), "سفارش ۷۰": (CardKind.ORDER, 70), "۱۰۰۰۰۱": (CardKind.CUSTOMER, 1),
            "@ali_r": (CardKind.CUSTOMER, 1), LINK: (CardKind.CUSTOMER, 1),
        }
        provider = FakeProvider()
        for question, found in expected.items():
            with self.subTest(question=question[:12]):
                answer = await self.answer(provider, question)
                self.assertEqual([(c.kind, c.entity_id) for c in answer.cards], [found])
        self.assertEqual(provider.requests, [])
        self.assertEqual(await self.count(AssistantUsage), 0)

    async def test_a_subscription_link_is_never_stored(self) -> None:
        await self.switch(True)
        await self.answer(FakeProvider(), LINK)
        async with self.Session() as session:
            stored = " ".join(await session.scalars(select(AssistantMessage.body)))
        self.assertNotIn(TOKEN, stored)

    async def test_a_name_is_looked_up_with_the_tool_and_shown_as_a_card(self) -> None:
        await self.connect()
        provider = FakeProvider(use("find_customers", {"query": "علی رضایی"}), say("پیدا شد."))
        answer = await self.answer(provider, "علی رضایی رو پیدا کن")
        self.assertEqual((answer.text, [c.title for c in answer.cards]), ("پیدا شد.", ["علی رضایی"]))
        steps = provider.bodies[1]["messages"]
        # The model's own step goes back untouched, its thinking block included.
        self.assertEqual(steps[1]["content"][0]["signature"], "signed")
        result = json.loads(steps[2]["content"][0]["content"])
        self.assertEqual((result["total"], result["customers"][0]["customer_id"]), (1, 1))
        self.assertEqual(provider.requests[0].headers["x-api-key"], API_KEY)
        async with self.Session() as session:
            usage = (await session.execute(select(AssistantUsage.tokens, AssistantUsage.requests, AssistantUsage.month))).one()
        self.assertEqual(tuple(usage), (250, 2, current_month()))

    async def test_a_shop_never_sees_another_shops_records(self) -> None:
        await self.connect(shop_id=SHOP)
        calls = {
            "find_customers": {"query": "علی"}, "find_services": {"state": "expiring"}, "find_orders": {},
            "find_payments": {}, "find_tickets": {},
        }
        found = {}
        for name, arguments in calls.items():
            answer = await self.answer(FakeProvider(use(name, arguments), say("x")), "نشان بده", self.shop_asker)
            found[name] = [c.entity_id for c in answer.cards]
        self.assertEqual(found, {
            "find_customers": [3], "find_services": [3], "find_orders": [72], "find_payments": [82], "find_tickets": [91],
        })
        provider = FakeProvider(use("customer_details", {"customer_id": 1}), say("نبود"))
        answer = await self.answer(provider, "مشتری ۱", self.shop_asker)
        self.assertEqual(answer.cards, ())
        self.assertNotIn("رضایی", json.dumps(provider.bodies[1], ensure_ascii=False))

    async def test_a_shop_cannot_use_the_platforms_key(self) -> None:
        await self.connect()
        provider = FakeProvider()
        with provider.patch(), self.assertRaises(AssistantProblem) as caught:
            await ask(self.Session, self.shop_asker, "سلام")
        self.assertEqual((caught.exception.kind, provider.requests), (Problem.SETUP, []))

    async def test_another_customers_page_is_not_a_context(self) -> None:
        await self.connect()
        for customer_id, named in ((1, True), (3, False)):
            provider = FakeProvider(say("باشه"))
            await self.answer(provider, "این مشتری کیه؟", customer_id=customer_id)
            self.assertEqual("صفحهٔ باز" in provider.bodies[0]["messages"][-1]["content"], named)

    async def test_private_data_is_removed_before_it_leaves(self) -> None:
        await self.connect()
        provider = FakeProvider(say("باشه"))
        await self.answer(provider, "به ۰۹۱۲۳۴۵۶۷۸۹ یا کارت 6037-9911-2233-4455 پول داده، ببین vless://abc@host:443")
        sent = json.dumps(provider.bodies[0], ensure_ascii=False)
        for secret in ("9123456789", "6037", "vless://"):
            self.assertNotIn(secret, sent)

    async def test_earlier_messages_of_this_chat_only_are_sent(self) -> None:
        await self.connect()
        first = await self.answer(FakeProvider(say("جواب اول")), "سؤال اول")
        provider = FakeProvider(say("جواب دوم"))
        await self.answer(provider, "سؤال دوم", chat_key=first.chat_key)
        first_line, answer, question = [m["content"] for m in provider.bodies[0]["messages"]]
        self.assertEqual((first_line, answer), ("سؤال اول", "جواب اول"))
        # Only the new question carries the present time.
        self.assertRegex(question, r"^\[الان: .+ به وقت تهران\]\nسؤال دوم$")
        other = FakeProvider(say("سلام"))
        await self.connect(shop_id=SHOP)
        await self.answer(other, "سلام", self.shop_asker, chat_key=first.chat_key)
        self.assertEqual(len(other.bodies[0]["messages"]), 1)

    async def test_the_backup_answers_when_the_main_model_fails(self) -> None:
        await self.connect()
        await self.connect(role="backup", key=BACKUP_KEY)
        provider = FakeProvider(use("find_orders", {}), 529, say("از بکاپ"))
        answer = await self.answer(provider, "سفارش‌ها")
        self.assertEqual(answer.text, "از بکاپ")
        self.assertIn("بکاپ جواب داد", answer.notice)
        self.assertNotIn("provider detail", answer.notice)
        self.assertEqual(provider.requests[2].headers["x-api-key"], BACKUP_KEY)
        # The backup starts over: another model cannot read the main model's own steps.
        self.assertEqual(len(provider.bodies[2]["messages"]), 1)

    async def test_an_outage_gives_a_safe_message(self) -> None:
        await self.connect()
        problem = await self.refused(FakeProvider(500))
        self.assertEqual(problem.kind, Problem.PROVIDER)
        self.assertNotIn("provider detail", str(problem))

    async def test_a_redirect_is_not_followed(self) -> None:
        await self.connect()
        provider = FakeProvider(302)
        self.assertEqual((await self.refused(provider)).kind, Problem.PROVIDER)
        self.assertEqual(len(provider.requests), 1)

    async def test_the_monthly_limit_warns_then_stops(self) -> None:
        await self.connect()
        async with self.Session() as session:
            await assistant_settings.set_monthly_tokens(session, 500_000)
            session.add(AssistantUsage(shop_key=0, month=current_month(), tokens=400_000, requests=9))
            session.add(AssistantUsage(shop_key=SHOP, month=current_month(), tokens=900_000, requests=9))
            await session.commit()
        self.assertIn("۸۰٪", (await self.answer(FakeProvider(say("سلام")), "سلام")).notice)
        async with self.Session() as session:
            await session.execute(update(AssistantUsage).values(tokens=500_000))
            await session.commit()
        provider = FakeProvider()
        self.assertEqual((await self.refused(provider)).kind, Problem.LIMIT)
        self.assertEqual(provider.requests, [])
        self.assertEqual(len((await self.answer(provider, "#70")).cards), 1)

    async def test_every_service_of_a_customer_is_listed(self) -> None:
        await self.connect()
        answer = await self.answer(FakeProvider(use("customer_details", {"customer_id": 1}), say("بفرمایید")), "سرویس‌هاش")
        titles = [card.title for card in answer.cards if card.kind == "service"]
        self.assertEqual(sorted(titles), ["ali_22", "ali_home", "ali_old"])

    async def test_a_chat_erased_while_answering_stays_erased(self) -> None:
        await self.connect()
        provider = FakeProvider(say("جواب"))
        real = assistant_loop.complete

        async def erase_then_answer(*args: object) -> object:
            async with self.Session() as session:
                await assistant_settings.erase_everything(session, shop_id=None)
            return await real(*args)

        with patch.object(assistant_loop, "complete", erase_then_answer):
            await self.answer(provider, "سلام")
        async with self.Session() as session:
            self.assertEqual(list(await session.scalars(select(AssistantMessage))), [])

    async def test_a_retest_in_a_crowded_minute_keeps_the_role(self) -> None:
        model_id = await self.connect()
        provider = FakeProvider(use("find_customers", {"query": "علی رضایی"}), *[429] * 11)
        with provider.patch(), self.assertRaises(ProviderError):
            await retest_model(self.Session, model_id, shop_id=None)
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(AssistantModel.role)), "main")
            self.assertEqual(await session.scalar(select(AssistantUsage.requests)), 12)

    async def test_one_person_has_one_question_in_work(self) -> None:
        await self.connect()
        with FakeProvider(say("یک"), say("دو")).patch():
            results = await asyncio.gather(
                *(ask(self.Session, self.asker, "سلام") for _ in range(2)), return_exceptions=True
            )
        kinds = [getattr(r, "kind", "answer") for r in results]
        self.assertEqual(sorted(map(str, kinds)), ["answer", "busy"])
        self.assertEqual(chat._in_work, set())

    async def test_unknown_tools_and_bad_values_are_refused_not_run(self) -> None:
        await self.connect()
        bad = [
            use("delete_customer", {"customer_id": 1}), use("find_orders", {"status": "all; drop"}),
            use("customer_details", {"customer_id": True}), use("customer_details", {}),
            use("find_orders", {"shop_id": SHOP}), say("نشد"),
        ]
        provider = FakeProvider(*bad)
        answer = await self.answer(provider, "یک کار عجیب")
        self.assertEqual(answer.cards, ())
        results = [body["messages"][-1]["content"][0] for body in provider.bodies[1:]]
        self.assertTrue(all(result["is_error"] for result in results))

    async def test_a_model_that_never_answers_is_stopped(self) -> None:
        await self.connect()
        provider = FakeProvider(*[use("find_orders", {}) for _ in range(20)])
        answer = await self.answer(provider, "سفارش‌ها")
        self.assertEqual((answer.text, len(provider.requests)), (assistant_loop.NO_ANSWER, assistant_loop.ROUNDS_MAX))

    async def test_lines_older_than_thirty_days_go_with_the_next_use(self) -> None:
        await self.switch(True)
        await self.answer(FakeProvider(), "#70")
        async with self.Session() as session:
            old = datetime.now(timezone.utc) - timedelta(days=31)
            await session.execute(update(AssistantMessage).values(created_at=old))
            await session.commit()
        await self.answer(FakeProvider(), "#71")
        self.assertEqual(await self.count(AssistantMessage), 2)

    async def test_too_long_and_empty_messages_cost_nothing(self) -> None:
        await self.connect()
        provider = FakeProvider()
        for question in (" ", "ا" * (chat.QUESTION_MAX + 1)):
            self.assertEqual((await self.refused(provider, question)).kind, Problem.INPUT)
        self.assertEqual(provider.requests, [])
