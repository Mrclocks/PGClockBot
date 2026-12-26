"""A panel user id that was given to another user never lets a leftover service touch that user."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import selectinload

from app.db import Base
from app.db.models import AccountHold, AccountHoldItem, BotUser, UserService
from app.services import bot_user_admin, service_panel_presence
from app.services.account_hold_runner import _disable_user
from app.services.customer_action_notices import pg_user_targets_for_shop
from app.services.panel_identity import PanelUserReplaced, for_service, is_other_user, mark_replaced_services
from app.services.pasarguard import PasarGuardError, is_pg_not_found
from app.services.service_import import VerifiedService, existing_rows
from app.services.subscription_link_store import LinkScope, PanelLink, save_links
from tests.postgres_support import scoped_async_engine

REUSED_ID = 40


class Panel:
    """The panel after user «alice» was deleted and its id went to «bob»."""

    def __init__(self) -> None:
        self.users = {REUSED_ID: {"id": REUSED_ID, "username": "bob", "status": "active", "expire": None}}
        self.writes: list[tuple[str, int]] = []
        self.reads = 0

    async def get_current_admin(self) -> dict:
        return {"username": "root"}

    async def get_user_by_id(self, user_id: int) -> dict:
        self.reads += 1
        if user_id not in self.users:
            raise PasarGuardError("not found", 404)
        return self.users[user_id]

    async def delete_user_by_id(self, user_id: int) -> None:
        self.writes.append(("delete", user_id))
        self.users.pop(user_id)

    async def set_disabled_by_id(self, user_id: int, disabled: bool) -> dict:
        self.writes.append(("disable", user_id))
        return self.users[user_id]

    async def modify_user_by_id(self, user_id: int, payload: dict) -> dict:
        self.writes.append(("modify", user_id))
        return self.users[user_id]


class ServicePanelTests(unittest.IsolatedAsyncioTestCase):
    def client(self, name: str | None) -> tuple[Panel, object]:
        panel = Panel()
        return panel, for_service(panel, UserService(pg_user_id=REUSED_ID, pg_username=name))

    async def test_another_name_reads_like_a_deleted_user(self) -> None:
        _panel, client = self.client("alice")
        with self.assertRaises(PanelUserReplaced) as caught:
            await client.get_user_by_id(REUSED_ID)
        self.assertTrue(is_pg_not_found(caught.exception))

    async def test_no_write_reaches_another_user(self) -> None:
        panel, client = self.client("alice")
        for call in (
            client.delete_user_by_id(REUSED_ID), client.set_disabled_by_id(REUSED_ID, True),
            client.modify_user_by_id(REUSED_ID, {"data_limit": 1}),
        ):
            with self.assertRaises(PanelUserReplaced):
                await call
        self.assertEqual(panel.writes, [])

    async def test_own_user_is_checked_once_and_changed(self) -> None:
        panel, client = self.client("Bob ")
        await client.modify_user_by_id(REUSED_ID, {"data_limit": 1})
        await client.set_disabled_by_id(REUSED_ID, True)
        self.assertEqual(([w[0] for w in panel.writes], panel.reads), (["modify", "disable"], 1))

    async def test_unreadable_panel_stops_the_write(self) -> None:
        panel, client = self.client("alice")
        panel.get_user_by_id = AsyncMock(side_effect=PasarGuardError("bad gateway", 502))
        with self.assertRaises(PasarGuardError) as caught:
            await client.delete_user_by_id(REUSED_ID)
        self.assertEqual((caught.exception.status_code, panel.writes), (502, []))

    async def test_a_service_without_a_saved_name_is_not_guessed_about(self) -> None:
        panel, client = self.client(None)
        self.assertIs(client, panel)
        self.assertFalse(is_other_user("alice", {"id": REUSED_ID}))


class ReusedIdTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            first, second = BotUser(telegram_id=1, referral_code="r1"), BotUser(telegram_id=2, referral_code="r2")
            session.add_all([first, second])
            await session.flush()
            old = UserService(bot_user_id=first.id, pg_user_id=REUSED_ID, pg_username="alice", subscription_token="old-a")
            new = UserService(bot_user_id=second.id, pg_user_id=REUSED_ID, pg_username="bob", subscription_token="old-b")
            session.add_all([old, new])
            await session.commit()
            self.first, self.second, self.old, self.new = first.id, second.id, old.id, new.id
        self.panel = Panel()
        patcher = patch.object(bot_user_admin, "get_pg", return_value=self.panel)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def service(self, service_id: int) -> UserService | None:
        async with self.Session() as session:
            return await session.get(UserService, service_id)

    async def test_deleting_the_leftover_keeps_the_other_customers_user(self) -> None:
        async with self.Session() as session:
            result = await bot_user_admin.admin_delete_service(session, await session.get(UserService, self.old))
        self.assertTrue(result["pg_already_absent"])
        self.assertIsNone(await self.service(self.old))
        self.assertIsNotNone(await self.service(self.new))
        self.assertEqual((self.panel.writes, list(self.panel.users)), ([], [REUSED_ID]))

    async def test_deleting_the_real_service_still_deletes_its_user(self) -> None:
        async with self.Session() as session:
            await bot_user_admin.admin_delete_service(session, await session.get(UserService, self.new))
        self.assertEqual(self.panel.writes, [("delete", REUSED_ID)])

    async def test_card_does_not_show_the_other_customers_account(self) -> None:
        self.panel.users[REUSED_ID]["subscription_url"] = "https://p.example/sub/secret-of-bob"
        async with self.Session() as session:
            query = select(UserService).where(UserService.id == self.old).options(selectinload(UserService.plan))
            shot = await bot_user_admin.service_snapshot(session, await session.scalar(query))
        self.assertIsNone(shot.pg)
        self.assertNotIn("secret-of-bob", str(shot.subscription_url))

    async def test_scan_marks_only_the_leftover(self) -> None:
        async with self.Session() as session:
            await service_panel_presence.scan_panel_presence(session)
        self.assertIsNotNone((await self.service(self.old)).panel_missing_at)
        self.assertIsNone((await self.service(self.new)).panel_missing_at)

    async def test_wrong_mark_is_undone_when_the_panel_shows_the_user_again(self) -> None:
        async with self.Session() as session:
            await service_panel_presence.scan_panel_presence(session)
            self.panel.users[REUSED_ID]["username"] = "alice"
            await service_panel_presence.scan_panel_presence(session)
        self.assertIsNone((await self.service(self.old)).panel_missing_at)

    async def test_new_user_marks_the_leftover_at_once_and_owns_the_id(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await mark_replaced_services(session, REUSED_ID, "BOB"), 1)
            await session.commit()
            targets = await pg_user_targets_for_shop(session, None, pg_user_id=REUSED_ID)
            await save_links(session, {REUSED_ID: PanelLink("https://p.example/sub/n", "n")}, scope=LinkScope(None))
            await session.commit()
        self.assertEqual([t.service_name for t in targets], ["bob"])
        self.assertEqual((await self.service(self.old)).subscription_token, "old-a")
        self.assertEqual((await self.service(self.new)).subscription_token, "n")

    async def test_leftover_does_not_block_adding_the_new_users_service(self) -> None:
        found = VerifiedService(record=self.panel.users[REUSED_ID], token="t", prefix="", panel_id=REUSED_ID)
        async with self.Session() as session:
            self.assertEqual([row.id for row in await existing_rows(session, found)], [self.new])

    async def test_customer_hold_of_the_leftover_does_not_switch_the_other_user_off(self) -> None:
        async with self.Session() as session:
            hold = AccountHold(
                kind="customer", target_user_id=self.first, scope_shop_id=0, status="applying",
            )
            session.add(hold)
            await session.flush()
            item = AccountHoldItem(hold_id=hold.id, pg_user_id=REUSED_ID, service_id=self.old, state="pending")
            session.add(item)
            await session.commit()
        await _disable_user(self.Session, self.panel, item)
        async with self.Session() as session:
            self.assertEqual((await session.get(AccountHoldItem, item.id)).state, "gone")
        self.assertEqual(self.panel.writes, [])


if __name__ == "__main__":
    unittest.main()
