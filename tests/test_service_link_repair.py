"""A service saved without a readable link gets the panel's link; every other saved link is left alone."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Base, BotUser, UserService
from app.services import service_link_repair
from app.services.pasarguard import PasarGuardError
from app.services.service_link_repair import ensure_saved_link, ensure_saved_links
from tests.postgres_support import scoped_async_engine

SHOP = 7
OLD_URL = "https://old.example/sub/OLDTOKEN"
LOOSE_URL = "https://old.example//sub/LOOSETOKEN"


class FakePanel:
    def __init__(self, *, username: str = "alice", error: Exception | None = None, on_read=None) -> None:
        self.username, self.error, self.on_read = username, error, on_read
        self.reads: list[int] = []

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict:
        self.reads.append(user_id)
        if self.on_read is not None:
            await self.on_read()
        if self.error is not None:
            raise self.error
        return {"id": user_id, "username": self.username, "subscription_url": f"https://new.example/sub/T{user_id}"}


class ServiceLinkRepairTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=1001, referral_code="c1"),
                BotUser(id=SHOP, telegram_id=1007, referral_code="a", role="reseller"),
            ])
            await session.flush()
            session.add_all([
                UserService(id=10, bot_user_id=1, pg_user_id=500, pg_username="Alice"),
                UserService(id=11, bot_user_id=1, pg_user_id=501, pg_username="alice", shop_id=SHOP),
                UserService(id=12, bot_user_id=1, pg_user_id=502, pg_username="alice", subscription_url=OLD_URL),
                UserService(id=13, bot_user_id=1, pg_user_id=503, pg_username="alice", subscription_url=LOOSE_URL),
                UserService(id=14, bot_user_id=1, pg_user_id=None, pg_username="alice"),
                UserService(id=15, bot_user_id=1, pg_user_id=505, pg_username="alice", shop_needs_review=True),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _repair(self, *ids: int, owner: FakePanel, shop: FakePanel | None = None) -> None:
        async with self.Session() as session:
            services = [await session.get(UserService, service_id) for service_id in ids]
            with (
                patch.object(service_link_repair, "get_pg", return_value=owner),
                patch.object(service_link_repair, "get_pg_for_reseller", AsyncMock(return_value=shop)),
            ):
                await ensure_saved_links(session, services)

    async def _urls(self) -> dict[int, str | None]:
        async with self.Session() as session:
            rows = await session.execute(select(UserService.id, UserService.subscription_url))
            return {int(service_id): url for service_id, url in rows}

    async def test_only_services_without_a_link_are_read_and_changed(self) -> None:
        before = await self._urls()
        owner, shop = FakePanel(), FakePanel()
        await self._repair(10, 11, 12, 13, 14, 15, owner=owner, shop=shop)
        # A shop's service is read with that shop's own panel account.
        self.assertEqual((owner.reads, shop.reads), ([500], [501]))
        self.assertEqual(await self._urls(), {
            **before, 10: "https://new.example/sub/T500", 11: "https://new.example/sub/T501",
        })

    async def test_the_repaired_link_is_usable_at_once_and_read_only_once(self) -> None:
        panel = FakePanel()
        async with self.Session() as session:
            service = await session.get(UserService, 10)
            with patch.object(service_link_repair, "get_pg", return_value=panel):
                await ensure_saved_link(session, service)
                await ensure_saved_link(session, service)
            self.assertEqual((service.subscription_url, service.subscription_token), ("https://new.example/sub/T500", "T500"))
        self.assertEqual(panel.reads, [500])

    async def test_another_users_link_is_never_saved(self) -> None:
        await self._repair(10, owner=FakePanel(username="mallory"))
        self.assertIsNone((await self._urls())[10])

    async def test_a_panel_failure_leaves_the_service_as_it_is(self) -> None:
        for error in (PasarGuardError("down", 502), asyncio.TimeoutError()):
            with self.subTest(error=type(error).__name__):
                await self._repair(10, owner=FakePanel(error=error))
                self.assertIsNone((await self._urls())[10])

    async def test_a_link_saved_meanwhile_is_not_overwritten(self) -> None:
        async def save_other_link() -> None:
            async with self.Session() as session:
                service = await session.get(UserService, 10)
                service.subscription_url, service.subscription_token = OLD_URL, "OLDTOKEN"
                await session.commit()

        await self._repair(10, owner=FakePanel(on_read=save_other_link))
        self.assertEqual((await self._urls())[10], OLD_URL)


if __name__ == "__main__":
    unittest.main()
