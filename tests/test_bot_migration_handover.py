"""A moved representative after approval: their customers' panel users change owner once and are never charged again."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import BotUser, PaygPanelSnapshot, ResellerApplication, ResellerCharge, ResellerProfile, Setting
from app.services.bot_migration import shop_handover
from app.services.bot_migration.shop_handover import run_shop_handover
from app.services.bot_migration.writer import HANDOVER_KEY, write_plan
from app.services.pasarguard import PasarGuardError
from app.services.payg_reconcile import run_payg_reconcile
from app.services.resellers import approve_application
from tests.bot_migration_support import REP, SHOP_BUYER, FakePanel
from tests.pg_role_fakes import as_owner_account, plain_role
from tests.postgres_support import PostgresTestCase
from tests.test_bot_migration_import import SECRET, plan_for, source


class AdminPanel(FakePanel):
    """The fake panel with admins, as the approval and the billing check use it."""

    def __init__(self, *usernames: str) -> None:
        super().__init__(*usernames)
        self.admins: dict[str, dict[str, Any]] = {}
        as_owner_account(self)
        self.get_admin_roles_with_limits = AsyncMock(return_value=[{**plain_role(5), "limits": {}}])

    async def create_admin(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.admins[payload["username"]] = {"id": len(self.admins) + 1, "username": payload["username"]}
        return self.admins[payload["username"]]

    async def get_admin(self, username: str) -> dict[str, Any]:
        return dict(self.admins.get(username) or {})

    async def modify_admin(self, username: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {**self.admins[username], **payload}

    async def get_users(self, *, limit: int, offset: int, admin: str | None = None, **_params: Any) -> dict[str, Any]:
        users = [user for user in self.users if admin is None or self.owners.get(user["id"]) == admin]
        return {"users": users[offset : offset + limit], "total": len(users)}


class HandoverCase(PostgresTestCase):
    should_import = True

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        shop_handover._retry_at.clear()
        self.panel = AdminPanel("buyer_1", "shop_1", "gone_1")
        if not self.should_import:
            return
        async with self.Session() as session:
            await write_plan(session, await plan_for(source(), self.panel), phone_secret=SECRET)
            self.rep_id = await session.scalar(select(BotUser.id).where(BotUser.telegram_id == REP))

    async def approve(self) -> str:
        async with self.Session() as session:
            application = await session.scalar(select(ResellerApplication).where(ResellerApplication.user_id == self.rep_id))
            url = AsyncMock(return_value="https://panel.example")
            with (
                patch("app.services.pasarguard.get_pg", return_value=self.panel),
                patch("app.services.billing_suspend._set_admin_enabled", AsyncMock()),
                patch("app.services.resellers.get_reseller_panel_base_url", url),
                patch("app.services.resellers.get_reseller_pg_panel_base_url", url),
            ):
                await approve_application(session, application, reviewer_tg=1)
            return str(await session.scalar(select(ResellerProfile.pg_admin_username).where(ResellerProfile.user_id == self.rep_id)))


class HandoverTests(HandoverCase):
    async def waiting(self) -> dict[str, list[int]]:
        async with self.Session() as session:
            return json.loads(await session.scalar(select(Setting.value).where(Setting.key == HANDOVER_KEY)))

    async def test_nothing_moves_before_the_owner_approves(self) -> None:
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 0)
        self.assertEqual((self.panel.owners, await self.waiting()), ({}, {str(self.rep_id): [12]}))

    async def test_only_the_shops_own_customers_move_and_only_once(self) -> None:
        admin = await self.approve()
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 1)
        self.assertEqual(self.panel.owners, {12: admin})
        self.assertEqual(await self.waiting(), {})
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 0)

    async def test_the_representative_keeps_the_balance_and_is_not_charged_for_moved_users(self) -> None:
        await self.approve()
        async with self.Session() as session:
            row = await session.get(Setting, await session.scalar(select(Setting.id).where(Setting.key == HANDOVER_KEY)))
            # 13 stands for a panel user the bot knows nothing else about.
            row.value = json.dumps({str(self.rep_id): [12, 13]})
            await session.commit()
        await run_shop_handover(self.Session, self.panel)
        self.assertEqual(sorted(self.panel.owners), [12, 13])
        now = datetime.now(timezone.utc)
        for day in range(2):
            async with self.Session() as session:
                stats = await run_payg_reconcile(session, self.panel, now=now + timedelta(days=day))
            self.assertEqual((stats.shops, stats.errors, stats.charged), (1, 0, 0))
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(BotUser.wallet_balance).where(BotUser.id == self.rep_id)), 700000)
            self.assertEqual(await session.scalar(select(func.count(ResellerCharge.id))), 0)

    async def test_a_user_the_panel_removed_does_not_hold_up_the_rest(self) -> None:
        await self.approve()
        self.panel.users = [user for user in self.panel.users if user["id"] != 12]
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 1)
        self.assertEqual((await self.waiting(), self.panel.owners), ({}, {}))

    async def test_a_panel_failure_keeps_the_user_waiting_and_a_repeat_changes_nothing_else(self) -> None:
        admin = await self.approve()
        with patch.object(self.panel, "set_owner_by_id", AsyncMock(side_effect=PasarGuardError("down", status_code=502))):
            self.assertEqual(await run_shop_handover(self.Session, self.panel), 0)
        self.assertEqual(await self.waiting(), {str(self.rep_id): [12]})
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 0, "waits before asking the panel again")
        shop_handover._retry_at.clear()
        self.assertEqual(await run_shop_handover(self.Session, self.panel), 1)
        self.assertEqual(self.panel.owners, {12: admin})
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(PaygPanelSnapshot.id))), 1)

    async def test_users_the_panel_refuses_do_not_hold_up_the_rest(self) -> None:
        admin = await self.approve()
        async with self.Session() as session:
            row = await session.get(Setting, await session.scalar(select(Setting.id).where(Setting.key == HANDOVER_KEY)))
            row.value = json.dumps({str(self.rep_id): [12, 13]})
            await session.commit()
        move = self.panel.set_owner_by_id

        async def refuse_the_first(user_id: int, name: str) -> dict[str, Any]:
            if user_id == 12:
                raise PasarGuardError("odd user", status_code=422)
            return await move(user_id, name)

        with patch.object(self.panel, "set_owner_by_id", refuse_the_first), patch.object(shop_handover, "USERS_PER_RUN", 1):
            self.assertEqual(await run_shop_handover(self.Session, self.panel), 0)
            self.assertEqual(await self.waiting(), {str(self.rep_id): [13, 12]}, "a refused user goes to the end")
            shop_handover._retry_at.clear()
            self.assertEqual(await run_shop_handover(self.Session, self.panel), 1)
        self.assertEqual((self.panel.owners, await self.waiting()), ({13: admin}, {str(self.rep_id): [12]}))

    async def test_a_panel_that_answers_with_other_users_loses_nobody(self) -> None:
        await self.approve()
        others = {"users": [self.panel.users[0]], "total": 1}
        with patch.object(self.panel, "list_users_by_ids", AsyncMock(return_value=others)):
            await run_shop_handover(self.Session, self.panel)
        self.assertEqual(sorted(self.panel.owners), [12])

    async def test_the_customers_of_the_shop_stay_its_customers(self) -> None:
        await self.approve()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(BotUser.reseller_id).where(BotUser.telegram_id == SHOP_BUYER)), self.rep_id)


if __name__ == "__main__":
    unittest.main()
