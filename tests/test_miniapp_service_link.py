"""The Mini App gives out a service's link at the panel's current address, and only the customer's own."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api import miniapp_pages
from app.db.models import BotUser, UserService
from app.services import service_link_repair
from app.services.pasarguard import PasarGuardError
from tests.postgres_support import PostgresTestCase

SAVED = "https://old.example/sub/MINE"


class Panel:
    """PasarGuard: a new token on every read; the tokens in ``dead`` were revoked there."""

    def __init__(self, address: str, *, dead: tuple[str, ...] = (), down: bool = False) -> None:
        self.address, self.dead, self.down = address, dead, down
        self.reads: list[int] = []

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict:
        self.reads.append(user_id)
        return {"id": user_id, "username": f"u{user_id}", "subscription_url": f"{self.address}/FRESH"}

    async def subscription_info(self, token: str, *, subscription_url: str | None = None) -> dict:
        if self.down:
            raise PasarGuardError("bad gateway", 502)
        if token in self.dead:
            raise PasarGuardError("not found", 404)
        return {"id": 110, "status": "active", "expire": 0, "data_limit": 100, "used_traffic": 40}


class MiniAppServiceLinkTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([BotUser(id=i, telegram_id=100 + i, referral_code=f"u{i}") for i in (1, 2)])
            await session.flush()
            session.add_all([
                UserService(id=10 * i, bot_user_id=i, pg_user_id=100 + 10 * i, pg_username=f"u{100 + 10 * i}",
                            subscription_url=SAVED, subscription_token="MINE")
                for i in (1, 2)
            ])
            await session.commit()
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        async def load_user(session, _request):
            return await session.get(BotUser, 1)

        miniapp_pages.register_miniapp_pages(app, render=lambda *_args: "", get_db=get_db)
        patcher = patch.object(miniapp_pages, "load_mini_user", AsyncMock(side_effect=load_user))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def get(self, path: str, panel: Panel) -> httpx.Response:
        with patch.object(service_link_repair, "get_pg", return_value=panel), patch.object(
            miniapp_pages, "get_pg", return_value=panel
        ):
            return await self.client.get(path)

    async def saved_url(self, service_id: int) -> str | None:
        async with self.Session() as session:
            return (await session.get(UserService, service_id)).subscription_url

    async def test_the_service_page_and_the_qr_give_the_new_address(self) -> None:
        moved = "https://sub.example:2096/x"
        page = await self.get("/api/mini/service/10", Panel(moved))
        self.assertEqual(page.json()["service"]["subscription_url"], f"{moved}/MINE")
        qr = await self.get("/api/mini/service/10/qr", Panel("https://newer.example/sub"))
        self.assertEqual(qr.json()["url"], "https://newer.example/sub/MINE")

    async def test_another_customers_service_is_neither_read_nor_changed(self) -> None:
        panel = Panel("https://new.example/sub")
        for path in ("/api/mini/service/20", "/api/mini/service/20/qr"):
            self.assertEqual((await self.get(path, panel)).status_code, 404)
        self.assertEqual((panel.reads, await self.saved_url(20)), ([], SAVED))

    async def test_a_panel_that_is_down_is_not_asked_again(self) -> None:
        panel = Panel("https://new.example/sub", down=True)
        page = await self.get("/api/mini/service/10", panel)
        self.assertEqual((page.status_code, page.json()["service"]["subscription_url"]), (200, SAVED))
        self.assertEqual(panel.reads, [])

    async def test_a_link_revoked_on_the_panel_still_shows_the_service(self) -> None:
        page = await self.get("/api/mini/service/10", Panel("https://old.example/sub", dead=("MINE",)))
        row = page.json()["service"]
        self.assertEqual((row["error"], row["status"], row["traffic_pct"]), (None, "active", 40))
        self.assertEqual(row["subscription_url"], "https://old.example/sub/FRESH")
