"""A non-owner panel account lists and acts only on the admins this platform manages.

PasarGuard shows every admin to any account that may read admins and records no
creator. PGClockBot narrows the list, and every action on one admin, to the admins
it created or manages when the bot's panel account is not the panel owner.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, OrgPrincipal, PgAdminCreation, PgStaffAccess, ResellerProfile
from app.services.pg_admin_visibility import (
    ADMIN_OUT_OF_SCOPE,
    AdminScope,
    admin_in_scope,
    admins_visible_to_client,
    load_admin_scope,
    record_admin_creation,
    visible_admins,
)
from tests.pg_role_fakes import OWNER_ADMIN, PARENT_ADMIN
from tests.postgres_support import add_rows, scoped_async_engine, scoped_sync_engine
from tests.test_pg_admin_shop_grant import OWNER_SESSION, ShopGrantCase
from tests.test_pg_write_routes_authz import RecordingPanel

ROOT = Path(__file__).resolve().parents[1]
LISTED = [
    {"username": "parent"},
    {"username": "Shop_One"},
    {"username": "staffer"},
    {"username": "rep"},
    {"username": "made_here"},
    {"username": "stranger"},
    {"username": "other_owner_admin"},
]


class Account:
    """A panel client that answers ``GET /api/admin`` as ``admin`` (or fails)."""

    def __init__(self, admin: dict[str, Any] | None) -> None:
        self.admin = admin

    async def get_current_admin(self) -> dict[str, Any]:
        if self.admin is None:
            raise RuntimeError("panel down")
        return dict(self.admin)


class VisibilityCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=5, telegram_id=55, referral_code="u5", role="reseller", wallet_balance=0),
                ResellerProfile(id=1, user_id=5, pg_admin_username="shop_one"),
                PgStaffAccess(pg_username="staffer", web_username="staffer", web_password_hash="x"),
                OrgPrincipal(depth=1, status="active", pg_username="rep"),
            ])
            await record_admin_creation(session, pg_username="made_here", created_by="parent")
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def names(self, scope: AdminScope) -> list[str]:
        async with self.Session() as session:
            return [admin["username"] for admin in await visible_admins(session, scope, LISTED)]

    async def test_the_panel_owner_sees_every_admin(self) -> None:
        scope = await load_admin_scope(Account(OWNER_ADMIN))
        self.assertTrue(scope.sees_every_admin)
        self.assertEqual(len(await self.names(scope)), len(LISTED))

    async def test_a_limited_account_sees_only_managed_admins_and_itself(self) -> None:
        scope = await load_admin_scope(Account(PARENT_ADMIN))
        self.assertFalse(scope.sees_every_admin)
        self.assertEqual(await self.names(scope), ["parent", "Shop_One", "staffer", "rep", "made_here"])

    async def test_an_unreadable_account_sees_only_managed_admins(self) -> None:
        scope = await load_admin_scope(Account(None))
        self.assertEqual(await self.names(scope), ["Shop_One", "staffer", "rep", "made_here"])

    async def test_a_managed_admin_stays_reachable_for_a_limited_account(self) -> None:
        async with self.Session() as session:
            self.assertTrue(await admin_in_scope(session, AdminScope(sees_every_admin=False), "made_here"))

    async def test_actions_are_scoped_like_the_list(self) -> None:
        scope = await load_admin_scope(Account(PARENT_ADMIN))
        async with self.Session() as session:
            self.assertTrue(await admin_in_scope(session, scope, "SHOP_ONE"))
            self.assertTrue(await admin_in_scope(session, scope, "parent"))
            self.assertFalse(await admin_in_scope(session, scope, "stranger"))
            self.assertFalse(await admin_in_scope(session, scope, " "))
            self.assertTrue(await admin_in_scope(session, AdminScope(sees_every_admin=True), "stranger"))

    async def test_without_a_session_a_limited_account_sees_only_itself(self) -> None:
        own = await admins_visible_to_client(None, Account(PARENT_ADMIN), LISTED)
        self.assertEqual([admin["username"] for admin in own], ["parent"])
        everything = await admins_visible_to_client(None, Account(OWNER_ADMIN), LISTED)
        self.assertEqual(len(everything), len(LISTED))

    async def test_recording_the_same_admin_twice_keeps_one_row(self) -> None:
        async with self.Session() as session:
            await record_admin_creation(session, pg_username="MADE_HERE", created_by=None)
            await record_admin_creation(session, pg_username="made_here", created_by="x")
            await session.commit()
            count = await session.scalar(select(func.count()).select_from(PgAdminCreation))
        self.assertEqual(count, 1)


class LimitedPanel(RecordingPanel):
    """The bot's panel account is a limited admin that may still read every admin."""

    async def get_current_admin(self) -> dict[str, Any]:
        return dict(PARENT_ADMIN)

    async def get_admins(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [dict(admin) for admin in LISTED]


class AdminActionScopeTests(ShopGrantCase):
    async def post(self, username: str, action: str, form: dict[str, str]) -> tuple[dict[str, list[str]], LimitedPanel]:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = LimitedPanel()
        with patch("app.api.pg_admin_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel):
            response = await self.client.post(
                f"/pg/admins/{username}/{action}",
                headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
                data={"csrf_token": "token", **form},
            )
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query), panel

    async def test_a_limited_account_cannot_delete_an_admin_it_does_not_manage(self) -> None:
        query, panel = await self.post("stranger", "delete", {"reason": "not mine at all"})
        self.assertEqual(query.get("err"), [ADMIN_OUT_OF_SCOPE])
        self.assertEqual(panel.writes, [])

    async def test_a_limited_account_cannot_grant_web_access_to_a_foreign_admin(self) -> None:
        query, panel = await self.post("stranger", "web-access/staff", {"web_password": "Strong-PASS-12"})
        self.assertEqual(query.get("err"), [ADMIN_OUT_OF_SCOPE])
        self.assertEqual(panel.writes, [])
        self.assertEqual(self.provision.await_count + self.convert.await_count, 0)

    async def test_a_limited_account_still_acts_on_an_admin_it_created(self) -> None:
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            await record_admin_creation(session, pg_username="made_here", created_by="parent")
            await session.commit()
        query, _panel = await self.post("made_here", "delete", {"reason": "created by us"})
        self.assertNotEqual(query.get("err"), [ADMIN_OUT_OF_SCOPE])

    async def test_a_deleted_admins_name_is_out_of_scope_once_reused_elsewhere(self) -> None:
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            await record_admin_creation(session, pg_username="Made_Here", created_by="parent")
            await session.commit()
        with patch("app.api.pg_admin_pages.staff_may_delete_pg_admin", return_value=True):
            query, panel = await self.post("made_here", "delete", {"reason": "created by us"})
        self.assertIn("ok", query)
        self.assertTrue(panel.writes)
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            self.assertFalse(await admin_in_scope(session, AdminScope(sees_every_admin=False), "made_here"))
        query, _panel = await self.post("made_here", "delete", {"reason": "same name, someone else"})
        self.assertEqual(query.get("err"), [ADMIN_OUT_OF_SCOPE])

    async def test_a_failed_panel_delete_keeps_the_admin_in_scope(self) -> None:
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            await record_admin_creation(session, pg_username="made_here", created_by="parent")
            await session.commit()
        failing = AsyncMock(side_effect=RuntimeError("panel down"))
        with patch("app.api.pg_admin_pages.staff_may_delete_pg_admin", return_value=True), \
                patch.object(LimitedPanel, "delete_admin", failing, create=True):
            query, _panel = await self.post("made_here", "delete", {"reason": "created by us"})
        self.assertIn("err", query)
        async with async_sessionmaker(self.engine, expire_on_commit=False)() as session:
            self.assertTrue(await admin_in_scope(session, AdminScope(sees_every_admin=False), "made_here"))

    async def test_the_list_hides_foreign_admins_from_a_limited_account(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        panel = LimitedPanel()
        with patch("app.api.pg_admin_pages.get_pg", return_value=panel), \
                patch("app.services.pasarguard.get_pg", return_value=panel):
            page = await self.client.get("/pg/admins", headers={"cookie": cookie})
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("stranger", page.text)
        self.assertNotIn("other_owner_admin", page.text)


class PgAdminCreationMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade(self) -> None:
        path = ROOT / "alembic/versions/0176_pg_admin_creations.py"
        spec = importlib.util.spec_from_file_location("pg_admin_creations_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE pg_staff_access (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO pg_staff_access VALUES (1, 'kept')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                indexes = {i["name"] for i in sa.inspect(conn).get_indexes("pg_admin_creations")}
                self.assertIn("uq_pg_admin_creations_username", indexes)
                migration.downgrade()
                self.assertNotIn("pg_admin_creations", sa.inspect(conn).get_table_names())
                self.assertEqual(conn.execute(text("SELECT pg_username FROM pg_staff_access")).scalar(), "kept")
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
