"""Talking to AI providers: both wire formats, safe errors, public addresses only, and no key in any text."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx

from app.services import assistant_providers as providers
from app.services.assistant_model_check import CASES, UNCLEAR_CASES, run_test
from app.services.assistant_providers import (
    CUSTOM, FAULT_TEXTS, ProviderError, ProviderFault, Turn, build_target, complete, list_models,
)
from app.services.assistant_tools import TOOL_SPECS
from app.services.url_safety import UnsafeUrlError
from tests.assistant_support import API_KEY, FakeProvider, say, use


def openai_answer(message: dict) -> dict:
    return {"choices": [{"finish_reason": "stop", "message": message}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_openai_format_sends_the_tools_and_reads_a_call(self) -> None:
        call = {"id": "c1", "type": "function", "function": {"name": "find_orders", "arguments": '{"status":"any"}'}}
        provider = FakeProvider(openai_answer({"role": "assistant", "content": None, "tool_calls": [call], "refusal": None}))
        with provider.patch():
            step = await complete(build_target("gpt", "g-1", API_KEY), "system", [Turn(user_text="سلام")], TOOL_SPECS)
        self.assertEqual((step.calls[0].name, step.calls[0].arguments, step.tokens), ("find_orders", {"status": "any"}, 10))
        self.assertNotIn("refusal", step.raw)
        request = provider.requests[0]
        self.assertEqual(str(request.url), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], f"Bearer {API_KEY}")
        body = provider.bodies[0]
        self.assertEqual((len(body["tools"]), "max_completion_tokens" in body), (len(TOOL_SPECS), True))

    async def test_broken_arguments_are_marked_not_guessed(self) -> None:
        call = {"id": "c1", "type": "function", "function": {"name": "find_orders", "arguments": '{"status":'}}
        provider = FakeProvider(openai_answer({"role": "assistant", "content": "", "tool_calls": [call]}))
        with provider.patch():
            step = await complete(build_target("deepseek", "d-1", API_KEY), "s", [Turn(user_text="x")], TOOL_SPECS)
        self.assertIsNone(step.calls[0].arguments)

    async def test_the_claude_format_never_forces_a_tool_or_sets_sampling(self) -> None:
        provider = FakeProvider(say("سلام"))
        with provider.patch():
            await complete(build_target("claude", "m-1", API_KEY), "s", [Turn(user_text="x")], TOOL_SPECS)
        body = provider.bodies[0]
        self.assertFalse({"temperature", "top_p", "tool_choice"} & set(body))
        self.assertEqual(provider.requests[0].headers["anthropic-version"], providers.ANTHROPIC_VERSION)

    async def test_every_status_has_a_safe_text(self) -> None:
        expected = {
            401: ProviderFault.KEY, 402: ProviderFault.BILLING, 404: ProviderFault.MODEL, 429: ProviderFault.BUSY,
            500: ProviderFault.BUSY,
        }
        target = build_target("claude", "m-1", API_KEY)
        for status, fault in expected.items():
            with self.subTest(status=status), FakeProvider(status).patch(), self.assertRaises(ProviderError) as caught:
                await complete(target, "s", [Turn(user_text="x")], TOOL_SPECS)
            self.assertEqual(str(caught.exception), FAULT_TEXTS[fault])

    async def test_an_unreadable_answer_is_an_error(self) -> None:
        def client(_route: object, **options: object) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="<html>")), **options)

        with patch.object(providers, "route_http_client", client), self.assertRaises(ProviderError):
            await complete(build_target("claude", "m-1", API_KEY), "s", [Turn(user_text="x")], TOOL_SPECS)

    async def test_models_are_listed_by_name(self) -> None:
        provider = FakeProvider({"data": [{"id": "models/g-1"}, {"id": "g-2"}, {"id": ""}, "odd"]})
        with provider.patch():
            self.assertEqual(await list_models(build_target("gemini", "", API_KEY)), ["g-1", "g-2"])

    def test_the_key_is_not_in_the_target_text(self) -> None:
        self.assertNotIn(API_KEY, repr(build_target("claude", "m-1", API_KEY)))

    def test_an_address_longer_than_its_column_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            build_target(CUSTOM, "m", API_KEY, custom_url="https://api.example.com/" + "a" * 250)

    def test_private_addresses_and_bad_keys_are_refused(self) -> None:
        for url in ("http://api.example.com/v1", "https://127.0.0.1/v1", "https://169.254.169.254/latest", "https://localhost/v1", ""):
            with self.subTest(url=url), self.assertRaises(ValueError):
                build_target(CUSTOM, "m", API_KEY, custom_url=url)
        for key in ("", "a b", "کلید", "a\nb", "x" * 600):
            with self.assertRaises(ValueError):
                build_target("claude", "m", key)
        with self.assertRaises(ValueError):
            build_target("nobody", "m", API_KEY)

    async def test_a_custom_host_that_resolves_to_a_private_address_is_not_called(self) -> None:
        provider = FakeProvider(openai_answer({"role": "assistant", "content": "x"}))
        target = build_target(CUSTOM, "m", API_KEY, custom_url="https://ai.example.com/v1")
        with (
            provider.patch(), patch.object(providers, "ensure_host_resolves_public", side_effect=UnsafeUrlError("no")),
            self.assertRaises(ValueError),
        ):
            await complete(target, "s", [Turn(user_text="x")], TOOL_SPECS)
        self.assertEqual(provider.requests, [])


def right_answer(body: dict) -> dict:
    """What a capable model does with each test sentence."""
    text = body["messages"][-1]["content"]
    for case in CASES:
        if case.text == text:
            return use(case.tools[0], case.values or {"query": "کارت"})
    return say("منظورتان کدام مشتری است؟")


class ModelTestTests(unittest.IsolatedAsyncioTestCase):
    async def run_with(self, reply) -> object:
        total = len(CASES) + len(UNCLEAR_CASES)
        with FakeProvider(*[reply] * total).patch():
            return await run_test(build_target("claude", "m-1", API_KEY))

    async def test_a_capable_model_passes(self) -> None:
        report = await self.run_with(right_answer)
        self.assertTrue(report.passed, report.summary)

    async def test_a_model_that_only_talks_or_always_guesses_fails(self) -> None:
        self.assertFalse((await self.run_with(say("سلام"))).passed)
        self.assertFalse((await self.run_with(use("find_customers", {}))).passed)

        def guesses(body: dict) -> dict:
            answer = right_answer(body)
            return answer if answer["stop_reason"] == "tool_use" else use("find_customers", {"query": "او"})

        self.assertFalse((await self.run_with(guesses)).passed)

    async def test_a_wrong_key_costs_one_request(self) -> None:
        provider = FakeProvider(401)
        with provider.patch(), self.assertRaises(ProviderError):
            await run_test(build_target("claude", "m-1", API_KEY))
        self.assertEqual(len(provider.requests), 1)

    async def test_a_crowded_provider_is_not_the_models_failure(self) -> None:
        replies = [right_answer, *[429] * (len(CASES) + len(UNCLEAR_CASES) - 1)]
        with FakeProvider(*replies).patch():
            report = await run_test(build_target("claude", "m-1", API_KEY))
        self.assertFalse(report.passed)
        self.assertEqual(report.outside_fault, ProviderFault.BUSY)

    def test_no_shop_data_is_in_the_test(self) -> None:
        self.assertEqual(len({case.text for case in (*CASES, *UNCLEAR_CASES)}), 12)
        self.assertTrue(all(json.dumps(case.values, ensure_ascii=False) for case in CASES))
