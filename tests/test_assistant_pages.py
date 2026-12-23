"""The assistant's settings pages: owner only, keys sealed and never shown, and erasing removes everything."""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import func, select

from app.db.models import AssistantMessage, AssistantModel, AssistantUsage
from app.services import assistant_settings
from app.services.assistant_model_check import CASES, UNCLEAR_CASES
from app.services.users import clear_settings_cache, set_setting
from tests.assistant_support import API_KEY, FakeProvider, say
from tests.test_assistant_providers import right_answer
from tests.test_update_owner_only import (
    OWNER_SESSION, PG_STAFF_SESSION, PRINCIPAL_SESSION, SHOP_SESSION, RoutesHarness,
)

PAGE = "/settings/assistant"
TEST_REQUESTS = len(CASES) + len(UNCLEAR_CASES)


class AssistantPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        assistant_settings.invalidate_cache()
        self.addCleanup(clear_settings_cache)
        self.addCleanup(assistant_settings.invalidate_cache)
        # RoutesHarness patches the panel's own session factory; the page's long requests use the same one.
        from app.api import app as app_module

        patcher = patch("app.api.assistant_pages.SessionLocal", app_module.SessionLocal)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sessions = app_module.SessionLocal

    async def post_json(self, path: str, body: dict, session: dict = OWNER_SESSION, token: str = "token"):
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": token, "origin": "http://panel.test"}
        return await self.client.post(path, json=body, headers=headers)

    async def add(self, reply=right_answer):
        with FakeProvider(*[reply] * TEST_REQUESTS).patch():
            return await self.post_json(f"{PAGE}/models", {"provider": "claude", "model_name": "m-1", "api_key": API_KEY})

    async def counts(self) -> list[int]:
        async with self.sessions() as session:
            models = (AssistantModel, AssistantMessage, AssistantUsage)
            return [int(await session.scalar(select(func.count()).select_from(m))) for m in models]

    async def test_only_the_owner_reaches_any_of_it(self) -> None:
        routes = [("GET", PAGE), ("GET", f"{PAGE}/models/new")]
        routes += [("POST", f"{PAGE}/{p}") for p in ("switch", "limit", "erase", "models", "models/list", "models/1/test", "models/1/role", "models/1/delete")]
        for session in (SHOP_SESSION, PRINCIPAL_SESSION, PG_STAFF_SESSION):
            for method, path in routes:
                self.assertEqual((await self.call(session, method, path)).status_code, 303, (session["role"], path))
        self.assertEqual(await self.counts(), [0, 0, 0])

    async def test_a_request_without_the_csrf_token_is_refused(self) -> None:
        response = await self.post_json(f"{PAGE}/models", {"provider": "claude"}, token="wrong")
        self.assertEqual(response.status_code, 403)

    async def test_a_tested_model_becomes_the_main_one_and_its_key_is_sealed(self) -> None:
        response = await self.add()
        self.assertEqual(response.status_code, 200, response.text)
        async with self.sessions() as session:
            model = await session.scalar(select(AssistantModel))
        self.assertEqual((model.role, model.tools_ok), ("main", True))
        self.assertNotIn(API_KEY, model.api_key_encrypted)
        page = await self.call(OWNER_SESSION, "GET", PAGE)
        self.assertEqual(page.status_code, 200)
        self.assertIn("m-1", page.text)
        self.assertNotIn(API_KEY, page.text)
        self.assertNotIn(model.api_key_encrypted, page.text)
        await self.add()
        async with self.sessions() as session:
            self.assertEqual(sorted(await session.scalars(select(AssistantModel.role))), ["backup", "main"])

    async def test_a_model_that_fails_the_test_gets_no_role(self) -> None:
        self.assertEqual((await self.add(say("سلام"))).status_code, 200)
        async with self.sessions() as session:
            model = await session.scalar(select(AssistantModel))
        self.assertEqual((model.role, model.tools_ok), (None, False))
        response = await self.call(OWNER_SESSION, "POST", f"{PAGE}/models/{model.id}/role", data={"role": "main"})
        self.assertIn("err=", response.headers["location"])

    async def test_a_wrong_key_is_reported_and_not_saved(self) -> None:
        with FakeProvider(401).patch():
            response = await self.post_json(f"{PAGE}/models", {"provider": "claude", "model_name": "m-1", "api_key": API_KEY})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("provider detail", response.text)
        self.assertEqual(await self.counts(), [0, 0, 0])

    async def test_roles_move_and_a_backup_replaces_a_deleted_main(self) -> None:
        await self.add()
        await self.add()
        async with self.sessions() as session:
            first, second = await session.scalars(select(AssistantModel.id).order_by(AssistantModel.id))
        await self.call(OWNER_SESSION, "POST", f"{PAGE}/models/{second}/role", data={"role": "main"})
        await self.call(OWNER_SESSION, "POST", f"{PAGE}/models/{first}/role", data={"role": "backup"})
        await self.call(OWNER_SESSION, "POST", f"{PAGE}/models/{second}/delete", data={})
        async with self.sessions() as session:
            rows = (await session.execute(select(AssistantModel.id, AssistantModel.role))).all()
        self.assertEqual([tuple(row) for row in rows], [(first, "main")])

    async def test_erasing_removes_keys_chats_and_usage_and_switches_off(self) -> None:
        await self.add()
        await self.call(OWNER_SESSION, "POST", f"{PAGE}/switch", data={"enabled": "1"})
        async with self.sessions() as session:
            self.assertTrue((await assistant_settings.load_config(session)).enabled)
            session.add(AssistantMessage(actor_key="web:1", chat_key="a", is_answer=False, body="x"))
            await session.commit()
        self.assertEqual(await self.counts(), [1, 1, 1])
        await self.call(OWNER_SESSION, "POST", f"{PAGE}/erase", data={})
        self.assertEqual(await self.counts(), [0, 0, 0])
        async with self.sessions() as session:
            self.assertFalse((await assistant_settings.load_config(session)).enabled)

    async def test_an_unknown_limit_is_refused(self) -> None:
        for value, ok in (("5000000", True), ("7", False)):
            response = await self.call(OWNER_SESSION, "POST", f"{PAGE}/limit", data={"monthly_tokens": value})
            self.assertEqual("ok=" in response.headers["location"], ok)

    async def test_a_strange_stored_limit_falls_back_to_the_default(self) -> None:
        async with self.sessions() as session:
            await set_setting(session, assistant_settings.MONTHLY_TOKENS_KEY, "abc")
            config = await assistant_settings.load_config(session)
        self.assertEqual(config.monthly_tokens, assistant_settings.DEFAULT_MONTHLY_TOKENS)
