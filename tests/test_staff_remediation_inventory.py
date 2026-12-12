"""The staff remediation inventory script lists who needs a fix without printing secrets or changing rows."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, PgStaffAccess
from app.services.secret_box import encrypt_secret
from scripts import list_pg_staff_remediation
from tests.postgres_support import scoped_async_engine

PASSWORD_HASH = "pbkdf2$stored-web-hash"
PANEL_PASSWORD = "panel-password-1"


class StaffRemediationInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.panel_secret = encrypt_secret(PANEL_PASSWORD)
        async with self.Session() as session:
            session.add_all([
                PgStaffAccess(pg_username="ready", web_username="ready", web_password_hash=PASSWORD_HASH,
                              pg_admin_password_enc=self.panel_secret, is_active=True),
                PgStaffAccess(pg_username="renamed", web_username="old-login", web_password_hash=PASSWORD_HASH,
                              is_active=True),
            ])
            await session.commit()

    async def run_script(self, *, needs_only: bool) -> str:
        output = io.StringIO()
        with patch("app.db.session.SessionLocal", self.Session), contextlib.redirect_stdout(output):
            await list_pg_staff_remediation._run(needs_only=needs_only, as_json=True)
        return output.getvalue()

    async def stored_rows(self) -> list[tuple]:
        async with self.Session() as session:
            return [tuple(row) for row in await session.execute(
                select(PgStaffAccess.web_username, PgStaffAccess.web_password_hash, PgStaffAccess.pg_admin_password_enc)
                .order_by(PgStaffAccess.id))]

    async def test_only_the_rows_that_need_a_fix_are_listed(self) -> None:
        rows = json.loads(await self.run_script(needs_only=True))
        self.assertEqual([row["pg_username"] for row in rows], ["renamed"])
        self.assertFalse(rows[0]["username_aligned"])

    async def test_no_secret_is_printed_and_nothing_changes(self) -> None:
        before = await self.stored_rows()
        printed = await self.run_script(needs_only=False)
        for secret in (PASSWORD_HASH, PANEL_PASSWORD, self.panel_secret):
            self.assertNotIn(secret, printed)
        self.assertEqual(len(json.loads(printed)), 2)
        self.assertEqual(await self.stored_rows(), before)
