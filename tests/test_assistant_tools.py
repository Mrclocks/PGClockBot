"""What each assistant tool finds, and what is removed from its result before a model reads it."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from app.db.models import Order
from app.services import assistant_queries as queries
from app.services.assistant_model_check import CASES, UNCLEAR_CASES
from app.services.assistant_privacy import payload_without_secrets, without_secrets
from app.services.assistant_providers import ToolCall
from app.services.assistant_tools import TOOLS, read_call
from scripts.assistant_eval import read_cases
from tests.assistant_support import TOKEN, AssistantCase


class ToolTests(AssistantCase):
    async def run_tool(self, name: str, **arguments: object) -> queries.Found:
        tool, values = read_call(ToolCall("1", name, arguments))
        async with self.Session() as session:
            return await tool.run(session, self.asker.scope, **values)

    async def services(self, state: str, **arguments: object) -> list[str]:
        found = await self.run_tool("find_services", state=state, **arguments)
        return [row["service"] for row in found.data["services"]]

    async def test_services_by_state(self) -> None:
        self.assertEqual(await self.services("expiring"), ["ali_22"])
        self.assertEqual(await self.services("expiring", days=60), ["ali_22", "ali_home"])
        self.assertEqual(await self.services("expired"), ["ali_old"])
        self.assertEqual(await self.services("volume_low"), ["ali_22"])
        self.assertEqual(await self.services("active", query="رضايي"), ["ali_home", "ali_22"])

    async def test_customers_by_state(self) -> None:
        blocked = await self.run_tool("find_customers", state="blocked")
        self.assertEqual([c.entity_id for c in blocked.cards], [4])
        self.assertIn(4, [c.entity_id for c in (await self.run_tool("find_customers", state="no_service")).cards])

    async def test_a_percent_sign_is_not_a_wildcard(self) -> None:
        self.assertEqual((await self.run_tool("find_services", query="%")).data["total"], 0)

    async def test_a_customers_card_has_services_orders_and_wallet(self) -> None:
        found = await self.run_tool("customer_details", customer_id=1)
        self.assertEqual((len(found.data["services"]), found.data["orders_total"]), (3, 2))
        self.assertNotIn(TOKEN, str(found))

    async def test_orders_are_counted_and_summed_beyond_the_shown_rows(self) -> None:
        async with self.Session() as session:
            session.add_all([Order(user_id=1, amount=1000, status="delivered") for _ in range(12)])
            await session.commit()
        found = await self.run_tool("find_orders", status="delivered", period="today")
        self.assertEqual((found.data["total"], len(found.cards)), (13, queries.ROWS_MAX))
        self.assertIn("157", found.data["total_amount"])

    async def test_waiting_payments_are_those_with_a_receipt(self) -> None:
        found = await self.run_tool("find_payments", status="pending")
        self.assertEqual([c.entity_id for c in found.cards], [81])

    async def test_tickets_report_and_places(self) -> None:
        self.assertEqual([c.entity_id for c in (await self.run_tool("find_tickets", status="waiting")).cards], [90])
        self.assertEqual((await self.run_tool("sales_report", period="day")).data["delivered_orders"], 1)
        self.assertEqual((await self.run_tool("find_places", query="کارت")).cards[0].target, "/finance?tab=settings")


class PeriodTests(unittest.TestCase):
    def test_a_day_starts_at_midnight_in_tehran(self) -> None:
        now = datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)  # 00:30 on the 24th in Tehran
        clause = queries.period_clause(Order.created_at, "today", now)
        self.assertEqual(clause.right.value, datetime(2026, 12, 23, 20, 30, tzinfo=timezone.utc))
        self.assertIsNone(queries.period_clause(Order.created_at, "any", now))


class PrivacyTests(unittest.TestCase):
    def test_secrets_are_marked_and_ordinary_text_stays(self) -> None:
        marked = {
            "تلفن +98 912 345 6789": "[شماره]", "IR120570028180010823456701": "[کارت]",
            "۶۰۳۷۹۹۱۱۲۲۳۳۴۴۵۵": "[کارت]", "https://x.example/sub/a": "[لینک]", TOKEN: "[کلید]",
        }
        for text, mark in marked.items():
            with self.subTest(mark=mark):
                self.assertIn(mark, without_secrets(text))
        for text in ("ali_reza_home_22", "145,000 تومان", "customer 123456789", "سفارش 70"):
            self.assertEqual(without_secrets(text), text)

    def test_nested_results_are_cleaned(self) -> None:
        cleaned = payload_without_secrets({"rows": [{"subject": "09123456789", "id": 5}]})
        self.assertEqual(cleaned, {"rows": [{"subject": "[شماره]", "id": 5}]})


class ToolListTests(unittest.TestCase):
    def test_every_schema_is_closed_and_every_test_case_is_answerable(self) -> None:
        for tool in TOOLS:
            self.assertFalse(tool.spec().parameters["additionalProperties"])
        for case in CASES:
            values = dict(case.values) or {"query": "x"}
            for name in case.tools:
                read_call(ToolCall("1", name, values))
        self.assertTrue(all(not case.tools for case in UNCLEAR_CASES))

    async def test_a_customer_search_without_a_word_finds_nobody(self) -> None:
        async with self.Session() as session:
            found = await queries.find_customers(session, self.asker.scope, query="@", state="any")
        self.assertEqual(found.data["total"], 0)

    def test_every_evaluation_sentence_expects_values_the_tools_accept(self) -> None:
        cases = read_cases()
        self.assertGreaterEqual(len(cases), 95)
        self.assertEqual(len({case.text for case in cases}), len(cases))
        by_name = {tool.name: tool for tool in TOOLS}
        for case in cases:
            accepted = 0
            for name in case.tools:
                required = {f: "x" for f, field in by_name[name].fields.items() if field.required and f not in case.values}
                try:
                    read_call(ToolCall("1", name, {**required, **case.values}))
                    accepted += 1
                except ValueError:
                    continue
            self.assertTrue(accepted or not case.tools, case.text)
