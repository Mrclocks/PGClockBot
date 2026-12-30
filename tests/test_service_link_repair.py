"""A service saved without a readable link gets the panel's link; every other saved link is left alone."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Base, BotUser, OldServiceLink, UserService
from app.services import service_link_repair
from app.services.pasarguard import PasarGuardError
from app.services.service_link_repair import ensure_saved_link, ensure_saved_links, refresh_saved_link
from app.services.service_live_info import service_info_error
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


class LinkFixture(unittest.IsolatedAsyncioTestCase):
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


class ServiceLinkRepairTests(LinkFixture):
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


class LivePanel(FakePanel):
    """Gives a new token on every read, like PasarGuard, and answers 404 for the tokens in ``dead``."""

    def __init__(self, address: str = "https://old.example/sub", *, dead: tuple[str, ...] = (), **options) -> None:
        super().__init__(**options)
        self.address, self.dead = address, dead
        self.info_error: Exception | None = None
        self.probes: list[str] = []

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict:
        record = await super().get_user_by_id(user_id, use_cache=use_cache)
        return {**record, "subscription_url": f"{self.address}/FRESH{len(self.reads)}"}

    async def subscription_info(self, token: str, *, subscription_url: str | None = None) -> dict:
        self.probes.append(token)
        if self.info_error is not None:
            raise self.info_error
        if token in self.dead or "*" in self.dead:
            raise PasarGuardError("not found", 404)
        return {"status": "active", "expire": 0, "data_limit": 100, "used_traffic": 40}


class RefreshSavedLinkTests(LinkFixture):
    async def refresh(self, panel: LivePanel, service_id: int = 12, *, info: dict | None = None) -> tuple[bool, str | None]:
        async with self.Session() as session:
            service = await session.get(UserService, service_id)
            with (
                patch.object(service_link_repair, "get_pg", return_value=panel),
                patch.object(service_link_repair, "get_pg_for_reseller", AsyncMock(return_value=panel)),
            ):
                changed = await refresh_saved_link(session, service, info=info)
            self.assertEqual(service.subscription_url, (await self._urls())[service_id])
            return changed, service.subscription_url

    async def add_old_link(self) -> None:
        async with self.Session() as session:
            session.add_all([OldServiceLink(token="aaaa1111", service_id=12), OldServiceLink(token="bbbb2222", service_id=13)])
            await session.commit()

    async def old_links(self) -> set[int]:
        async with self.Session() as session:
            return set(await session.scalars(select(OldServiceLink.service_id)))

    async def test_a_link_that_works_stays_the_same_however_often_it_is_shown(self) -> None:
        panel = LivePanel()
        for _ in range(2):
            self.assertEqual(await self.refresh(panel), (False, OLD_URL))

    async def test_a_new_address_is_given_with_the_customers_own_token(self) -> None:
        await self.add_old_link()
        self.assertEqual(await self.refresh(LivePanel("https://sub.example:2096/x")), (True, "https://sub.example:2096/x/OLDTOKEN"))
        self.assertEqual(await self.old_links(), {12, 13})

    async def test_a_link_revoked_on_the_panel_is_replaced_and_its_old_addresses_close(self) -> None:
        await self.add_old_link()
        self.assertEqual(await self.refresh(LivePanel(dead=("OLDTOKEN",))), (True, "https://old.example/sub/FRESH1"))
        self.assertEqual(await self.old_links(), {13})

    async def test_a_revoked_link_at_an_old_address_gets_both_right(self) -> None:
        panel = LivePanel("https://new.example/x", dead=("OLDTOKEN",))
        self.assertEqual(await self.refresh(panel), (True, "https://new.example/x/FRESH1"))

    async def test_a_server_that_serves_no_subscriptions_proves_nothing(self) -> None:
        self.assertEqual(await self.refresh(LivePanel(dead=("*",))), (False, OLD_URL))

    async def test_a_failing_panel_keeps_the_saved_link(self) -> None:
        slow = LivePanel()
        slow.info_error = PasarGuardError("bad gateway", 502)
        for panel in (LivePanel(error=PasarGuardError("down", 502)), LivePanel(error=asyncio.TimeoutError()), slow,
                      LivePanel(username="mallory", address="https://new.example/sub")):
            self.assertEqual(await self.refresh(panel), (False, OLD_URL))

    async def test_an_answer_the_caller_has_saves_the_check(self) -> None:
        panel = LivePanel("https://new.example/sub")
        self.assertEqual(await self.refresh(panel, info={"status": "active"}), (True, "https://new.example/sub/OLDTOKEN"))
        self.assertEqual(panel.probes, [])
        down = LivePanel("https://newer.example/sub")
        self.assertFalse((await self.refresh(down, info=service_info_error("timeout")))[0])
        self.assertEqual(down.reads, [])

    async def test_a_link_changed_while_the_panel_was_read_is_kept(self) -> None:
        async def save_other_link() -> None:
            async with self.Session() as session:
                service = await session.get(UserService, 12)
                service.subscription_url, service.subscription_token = "https://old.example/sub/RESET", "RESET"
                await session.commit()

        await self.add_old_link()
        panel = LivePanel(dead=("OLDTOKEN",), on_read=save_other_link)
        self.assertEqual((await self.refresh(panel))[1], "https://old.example/sub/RESET")
        self.assertEqual(await self.old_links(), {12, 13})

    async def test_the_new_owners_link_is_never_shown_to_the_sender_of_a_transfer(self) -> None:
        async def hand_over() -> None:
            async with self.Session() as session:
                service = await session.get(UserService, 12)
                service.bot_user_id = SHOP
                service.subscription_url, service.subscription_token = "https://new.example/sub/THEIRS", "THEIRS"
                await session.commit()

        panel = LivePanel("https://new.example/sub", on_read=hand_over)
        async with self.Session() as session:
            service = await session.get(UserService, 12)
            with patch.object(service_link_repair, "get_pg", return_value=panel):
                self.assertFalse(await refresh_saved_link(session, service))
            self.assertEqual(service.subscription_url, OLD_URL)
        self.assertEqual((await self._urls())[12], "https://new.example/sub/THEIRS")

    async def test_a_shops_service_is_read_with_the_shops_own_account(self) -> None:
        async with self.Session() as session:
            service = await session.get(UserService, 11)
            service.subscription_url = OLD_URL
            await session.commit()
            owner, shop = LivePanel(), LivePanel("https://shop.example/sub")
            with (
                patch.object(service_link_repair, "get_pg", return_value=owner),
                patch.object(service_link_repair, "get_pg_for_reseller", AsyncMock(return_value=shop)),
            ):
                self.assertTrue(await refresh_saved_link(session, service))
        self.assertEqual((owner.reads, shop.reads), ([], [501]))
        self.assertEqual((await self._urls())[12], OLD_URL)


class HandOutTests(LinkFixture):
    """Every screen that hands a link out shows the refreshed one."""

    async def open(self, handler, module, data: str, **patches) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock(delete=AsyncMock()), bot=MagicMock())
        panel = LivePanel("https://new.example/sub")
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            with patch.object(service_link_repair, "get_pg", return_value=panel), patch.multiple(module, **patches):
                await handler(callback, session, user)
        return callback

    async def view(self, panel: LivePanel) -> tuple[str, AsyncMock]:
        from app.bot.handlers import services

        callback = MagicMock(data="svc:view:12", answer=AsyncMock(), message=MagicMock(), bot=MagicMock())
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            with (
                patch.object(service_link_repair, "get_pg", return_value=panel),
                patch.object(services, "get_pg", return_value=panel),
                patch.object(services, "safe_edit_text", AsyncMock()) as edit,
                patch.object(services, "refresh_service_presence", AsyncMock(return_value=services.ABSENT)) as presence,
            ):
                await services.svc_view(callback, session, user)
        return edit.await_args.args[1], presence

    async def test_the_card_of_a_service_whose_link_was_revoked_opens_with_the_new_link(self) -> None:
        panel = LivePanel(dead=("OLDTOKEN",))
        text, presence = await self.view(panel)
        self.assertNotIn("subscription_not_found", text)
        self.assertEqual((await self._urls())[12], "https://old.example/sub/FRESH1")
        self.assertEqual(panel.probes[-1], "FRESH1")
        presence.assert_not_awaited()

    async def test_the_card_of_a_removed_user_still_says_so_and_is_read_once(self) -> None:
        from app.bot.handlers import services

        panel = LivePanel(dead=("OLDTOKEN",), error=PasarGuardError("not found", 404))
        text, _presence = await self.view(panel)
        self.assertIn(services.STATUS_LABEL, text)
        self.assertEqual(panel.probes, ["OLDTOKEN"])

    async def test_a_working_card_makes_no_extra_panel_call(self) -> None:
        panel = LivePanel()
        await self.view(panel)
        self.assertEqual((panel.reads, panel.probes), ([], ["OLDTOKEN"]))

    async def test_the_link_card_the_wireguard_files_and_the_guide_button(self) -> None:
        from app.bot.handlers import guides, services
        from app.services.delivery import RichDeliveryOutcome
        from app.services.wireguard_delivery import WireGuardFetch

        new_url = "https://new.example/sub/OLDTOKEN"
        card = AsyncMock(return_value=RichDeliveryOutcome.SENT)
        await self.open(services.svc_link, services, "svc:link:12", send_link_card=card)
        self.assertEqual(card.await_args.args[2], new_url)

        async with self.Session() as session:
            (await session.get(UserService, 12)).subscription_url = OLD_URL
            await session.commit()
        fetch = AsyncMock(return_value=WireGuardFetch(files=[], total=0, reason="x"))
        await self.open(services.svc_wireguard, services, "svc:wg:12", fetch_wireguard=fetch)
        self.assertEqual(fetch.await_args.args[0], new_url)

        async with self.Session() as session:
            (await session.get(UserService, 12)).subscription_url = OLD_URL
            await session.commit()
        guide = {"id": "g1", "title": "t", "body": "b", "enabled": True, "deep_link": True}
        edit = AsyncMock()
        await self.open(guides.guide_open_cb, guides, "guide:open:12:g1", safe_edit_text=edit,
                        get_connection_guides=AsyncMock(return_value=[guide]))
        buttons = [b.url for row in edit.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn(new_url, buttons)


if __name__ == "__main__":
    unittest.main()
