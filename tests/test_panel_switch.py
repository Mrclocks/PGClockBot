"""New PasarGuard connection fields are saved only when they lead to the panel the services live on."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import config
from app.db.models import BotUser, UserService
from app.services.panel_switch import OtherPanel, check_same_panel, checked_pg_username
from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.pg_connection_form import PgCredentials
from app.services.restore_decisions import ask_again_on_new_panel
from app.services.restore_review import read_review, save_review
from tests.postgres_support import PostgresTestCase
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

OLD, NEW = "https://203.0.113.10:8000", "https://203.0.113.20:8000"
LOGIN = PgCredentials("root", "pw", "")
PROBE = "app.services.pg_access.resolve_platform_pg_capabilities"


class PanelAnswers:
    """What the panel at the new address answers, put under the real client."""

    def __init__(self, users: dict[int, str]) -> None:
        self.users = users
        self.is_down = False
        self.bases: list[str] = []

    async def request(self, client: PasarGuardClient, _method: str, path: str, **options) -> object:
        self.bases.append(client.base_url)
        if self.is_down:
            raise PasarGuardError("down", 502)
        if path == "/api/admin":
            return {"username": "root", "role": {"id": 1, "is_owner": True}}
        if path == "/api/users":
            return {"users": [{"id": i, "username": self.users[i]} for i in options["params"]["ids"] if i in self.users]}
        raise PasarGuardError("not found", 404)

    def installed(self):
        answers = self

        async def request(self, method, path, **options):
            return await answers.request(self, method, path, **options)

        return patch.object(PasarGuardClient, "request", request)


async def add_services(sessions, count: int) -> None:
    async with sessions() as session:
        for number in range(1, count + 1):
            customer = BotUser(telegram_id=7000 + number, role="user", referral_code=f"p{number}")
            session.add(customer)
            await session.flush()
            session.add(UserService(bot_user_id=customer.id, pg_user_id=number, pg_username=f"cust{number}"))
        await session.commit()


class SamePanelTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_services(self.Session, 3)

    async def check(self, panel: PanelAnswers, *, allow: object = None) -> None:
        async with self.Session() as session:
            with panel.installed():
                await check_same_panel(session, LOGIN, base_url=NEW, allow_other_panel=allow)

    async def test_the_same_panel_on_a_new_address_passes_and_only_that_address_is_asked(self) -> None:
        panel = PanelAnswers({1: "cust1", 2: "cust2", 3: "cust3"})
        await self.check(panel)
        assert set(panel.bases) == {NEW}

    async def test_an_empty_panel_is_refused_with_the_numbers_and_the_way_out(self) -> None:
        with pytest.raises(OtherPanel) as caught:
            await self.check(PanelAnswers({}))
        assert caught.value.confirm == "other_panel"
        assert "از ۳ سرویس فعال ربات، ۰ تا" in str(caught.value)
        assert "بکاپ خود پاسارگارد" in str(caught.value)

    async def test_the_operator_may_accept_another_panel(self) -> None:
        panel = PanelAnswers({})
        await self.check(panel, allow="1")
        assert panel.bases == []

    async def test_a_panel_that_does_not_answer_is_not_called_another_one(self) -> None:
        panel = PanelAnswers({})
        panel.is_down = True
        with pytest.raises(OtherPanel, match="معلوم نیست همان پنل قبلی باشد"):
            await self.check(panel)

    async def test_an_unchanged_connection_asks_the_panel_nothing(self) -> None:
        panel, saved = PanelAnswers({}), {"PG_BASE_URL": NEW, "PG_USERNAME": "root", "PG_PASSWORD": "pw"}
        async with self.Session() as session:
            with panel.installed():
                name = await checked_pg_username(session, LOGIN, base_url=NEW, saved=saved, allow_other_panel=None)
        assert name == "root" and panel.bases == []


class SettingsPageTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_services(async_sessionmaker(self.engine, expire_on_commit=False), 3)
        saved = {
            "BOT_TOKEN": "123456:abcdefghijklmnopqrstuvwxyzABCDEFGHI", "BOT_USERNAME": "shop_bot", "ADMIN_IDS": "1",
            "PG_BASE_URL": OLD, "PG_SUBSCRIPTION_PATH": "/sub", "PG_USERNAME": "root", "PG_PASSWORD": "pw",
            "WEB_PORT": "9000", "BOT_UPDATE_MODE": "polling",
        }
        self.enterContext(patch("app.services.setup_wizard.current_setup_values", return_value=saved))
        self.enterContext(patch(PROBE, AsyncMock(return_value={"ok": True, "username": "root", "pg_is_owner": True})))
        self.written = self.enterContext(patch("app.api.platform_settings_pages.update_env_keys"))

    async def save(self, panel: PanelAnswers, **extra: str) -> dict:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        form = {
            "BOT_USERNAME": "shop_bot", "ADMIN_IDS": "1", "PG_BASE_URL": NEW, "PG_AUTH_METHOD": "password",
            "PG_USERNAME": "root", "ajax": "1", "preview": "1", **extra,
        }
        with panel.installed():
            response = await self.client.post("/settings?tab=bot", headers=headers, data=form)
        return response.json()

    async def test_the_address_of_an_empty_panel_is_not_saved_and_asks_for_confirmation(self) -> None:
        answer = await self.save(PanelAnswers({}))
        self.assertEqual((answer["ok"], answer["confirm"]), (False, "other_panel"))
        self.assertIn("پنل قبلی نیست", answer["error"])
        self.written.assert_not_called()

    async def test_confirming_or_the_same_panel_goes_on(self) -> None:
        self.assertTrue((await self.save(PanelAnswers({}), allow_other_panel="1"))["ok"])
        self.assertTrue((await self.save(PanelAnswers({1: "cust1", 2: "cust2", 3: "cust3"})))["ok"])

    async def test_the_old_panel_page_checks_it_too(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        form = {"PG_BASE_URL": NEW, "PG_AUTH_METHOD": "password", "PG_USERNAME": "root", "ajax": "1", "action": "save"}
        with PanelAnswers({}).installed():
            response = await self.client.post("/settings?tab=pasarguard", headers=headers, data=form)
        self.assertEqual(response.status_code, 400)
        self.written.assert_not_called()

    async def test_the_old_panel_page_saves_an_unchanged_connection_without_comparing(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        form = {"PG_BASE_URL": OLD, "PG_AUTH_METHOD": "password", "PG_USERNAME": "root", "ajax": "1", "action": "save"}
        panel = PanelAnswers({})
        with panel.installed():
            response = await self.client.post("/settings?tab=pasarguard", headers=headers, data=form)
        self.assertEqual((response.status_code, panel.bases), (200, []))


@pytest.mark.parametrize(("new", "answered"), [(NEW, []), (OLD, ["panel:"])])
def test_answers_about_the_old_panel_do_not_count_for_a_new_address(tmp_path, monkeypatch, new, answered):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    save_review({"facts": {"version": 1}, "carried": {}, "answered": ["panel:"], "begun": ["panel:"], "questions": []})
    asyncio.run(ask_again_on_new_panel(old_address=OLD, new_address=new))
    review = read_review()
    assert review["answered"] == answered
    assert review["facts"] == {"version": 1}
