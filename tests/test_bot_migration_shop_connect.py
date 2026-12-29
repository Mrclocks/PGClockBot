"""Representatives after the import: approved only when asked, and their old bots connected once, without a trace of the token."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import ResellerApplication, ResellerProfile, Setting
from app.services.bot_migration import shop_connect
from app.services.bot_migration.planning import Choices
from app.services.bot_migration.shop_connect import approve_moved_representatives, connect_moved_bot
from app.services.bot_migration.writer import APPROVE_KEY, BOTS_KEY, write_plan
from app.services.secret_box import reveal_bot_token
from tests.bot_migration_support import CREDIT_REP, SHOP_TOKEN, mirza_tables
from tests.test_bot_migration_handover import HandoverCase
from tests.test_bot_migration_import import SECRET, plan_for, source

ME = {"ok": True, "id": 222222222, "username": "RepShopBot"}


class ShopBotTests(HandoverCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        shop_connect._retry_at.clear()
        started = patch.object(shop_connect, "start_reseller_bot_for_profile", AsyncMock(return_value=True))
        self.started = started.start()
        self.addCleanup(started.stop)

    async def saved(self, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(select(Setting.value).where(Setting.key == key))

    async def shop(self) -> ResellerProfile:
        async with self.Session() as session:
            return await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == self.rep_id))

    async def test_the_old_bot_is_connected_after_approval_and_its_token_is_forgotten(self) -> None:
        identify = AsyncMock(return_value=ME)
        self.assertNotIn(SHOP_TOKEN, await self.saved(BOTS_KEY) or "")
        self.assertFalse(await connect_moved_bot(self.Session, identify), "nobody approved the representative yet")
        identify.assert_not_awaited()
        await self.approve()
        self.assertTrue(await connect_moved_bot(self.Session, identify))
        shop = await self.shop()
        self.assertEqual((reveal_bot_token(shop.bot_token), shop.bot_username), (SHOP_TOKEN, "RepShopBot"))
        self.started.assert_awaited_once_with(shop.id)
        self.assertIsNone(await self.saved(BOTS_KEY))
        self.assertFalse(await connect_moved_bot(self.Session, identify))

    async def test_an_answer_that_never_came_keeps_the_token_and_a_refused_one_drops_it(self) -> None:
        await self.approve()
        silent = AsyncMock(return_value={"ok": False, "fault": "timeout"})
        self.assertFalse(await connect_moved_bot(self.Session, silent))
        self.assertFalse(await connect_moved_bot(self.Session, silent))
        silent.assert_awaited_once()
        self.assertIsNotNone(await self.saved(BOTS_KEY))
        shop_connect._retry_at.clear()
        self.assertFalse(await connect_moved_bot(self.Session, AsyncMock(return_value={"ok": False, "fault": "login"})))
        self.assertIsNone(await self.saved(BOTS_KEY))
        self.assertIsNone((await self.shop()).bot_token)

    async def test_a_bot_the_representative_connected_meanwhile_stays(self) -> None:
        await self.approve()
        async with self.Session() as session:
            shop = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == self.rep_id))
            shop.bot_token = "sealed-by-the-representative"
            await session.commit()
        self.assertFalse(await connect_moved_bot(self.Session, AsyncMock(return_value=ME)))
        self.assertEqual((await self.shop()).bot_token, "sealed-by-the-representative")
        self.assertIsNone(await self.saved(BOTS_KEY))

    async def test_nobody_is_approved_unless_the_owner_asked(self) -> None:
        self.assertIsNone(await self.saved(APPROVE_KEY))
        with patch.object(shop_connect, "bulk_reseller_app_action", AsyncMock()) as approve:
            self.assertEqual(await approve_moved_representatives(self.Session), 0)
        approve.assert_not_awaited()


class ApprovalTests(HandoverCase):
    should_import = False

    async def test_each_is_tried_once_and_one_on_hold_waits_for_the_owner(self) -> None:
        tables: dict[str, Any] = mirza_tables()
        for user in tables["user"]:
            user["expire"] = 1700000000 if user["id"] == CREDIT_REP else None
        choices = Choices(gb_price=2000, approve_representatives=True)
        async with self.Session() as session:
            await write_plan(session, await plan_for(source(tables), self.panel, choices), phone_secret=SECRET)
            applications = list(await session.scalars(select(ResellerApplication).order_by(ResellerApplication.id)))
            waiting = json.loads(await session.scalar(select(Setting.value).where(Setting.key == APPROVE_KEY)))
        ready = [app.id for app in applications if "تمام شده" not in app.note]
        self.assertEqual((len(applications), waiting), (2, ready))
        with patch.object(shop_connect, "bulk_reseller_app_action", AsyncMock(return_value=(0, 1))) as approve:
            for _ in range(2):
                self.assertEqual(await approve_moved_representatives(self.Session), 0)
        self.assertEqual([call.args[2:] for call in approve.await_args_list], [(ready, "approve")])


del HandoverCase  # its own module runs it

if __name__ == "__main__":
    unittest.main()
