"""Quota load/enforce must use the actor's own PG client — never Owner get_pg()."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, ResellerProfile
from app.services.pg_quota import (
    PgQuotaError,
    assert_can_create_user,
    assert_reseller_can_deliver,
    load_staff_limit_snapshot,
)
from app.services.provision_gate import assert_provision_create, assert_provision_renew
from tests.postgres_support import add_rows, scoped_async_engine

GB = 1024**3


def _own_client(admin: dict, role: dict | None = None):
    client = AsyncMock()
    client.get_current_admin = AsyncMock(return_value=admin)
    client.get_admin = AsyncMock(return_value=admin)
    client.get_admin_role = AsyncMock(return_value=role or {"limits": {}})
    return client


class QuotaOwnClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_reseller_create_does_not_call_owner_get_pg(self):
        admin = {
            "username": "shop1",
            "status": "active",
            "total_users": 1,
            "permission_overrides": {"max_users": 10},
        }
        client = _own_client(admin)
        with patch("app.services.pasarguard.get_pg") as get_pg:
            await assert_can_create_user(
                {"role": "reseller", "pg_admin_username": "shop1", "bot_user_id": 9},
                from_template=True,
                client=client,
            )
            get_pg.assert_not_called()

    async def test_reseller_without_client_fails_closed_without_owner(self):
        with patch("app.services.pasarguard.get_pg") as get_pg:
            with self.assertRaises(PgQuotaError) as ctx:
                await assert_can_create_user(
                    {
                        "role": "reseller",
                        "pg_admin_username": "shop1",
                        "bot_user_id": 9,
                    },
                    from_template=True,
                )
            get_pg.assert_not_called()
        self.assertTrue(ctx.exception.message)

    async def test_rejects_client_authenticated_as_someone_else(self):
        client = AsyncMock()
        client.get_current_admin = AsyncMock(
            return_value={"username": "owner", "status": "active"}
        )
        with patch("app.services.pasarguard.get_pg") as get_pg:
            with self.assertRaises(PgQuotaError) as ctx:
                await assert_can_create_user(
                    {"role": "reseller", "pg_admin_username": "shop1"},
                    from_template=True,
                    client=client,
                )
            get_pg.assert_not_called()
        self.assertIn("shop1", ctx.exception.message)
        self.assertIn("owner", ctx.exception.message)

    async def test_deliver_uses_shop_client_not_owner(self):
        admin = {
            "username": "shop1",
            "status": "active",
            "total_users": 0,
            "permission_overrides": {"max_users": 5},
        }
        shop_client = _own_client(admin)
        session = MagicMock()
        with patch("app.services.pasarguard.get_pg") as get_pg:
            with patch(
                "app.services.pasarguard.get_pg_for_reseller",
                new=AsyncMock(return_value=shop_client),
            ) as for_shop:
                await assert_reseller_can_deliver(
                    pg_admin_username="shop1",
                    from_template=True,
                    session=session,
                    reseller_user_id=44,
                )
            get_pg.assert_not_called()
            for_shop.assert_awaited_once_with(session, 44)

    async def test_snapshot_uses_injected_client(self):
        admin = {
            "username": "shop1",
            "status": "active",
            "total_users": 2,
            "data_limit": 10 * GB,
            "used_traffic": 1 * GB,
        }
        client = _own_client(admin, {"limits": {"max_users": 8}})
        with patch("app.services.pasarguard.get_pg") as get_pg:
            snap = await load_staff_limit_snapshot(
                {"role": "reseller", "pg_admin_username": "shop1"},
                client=client,
            )
            get_pg.assert_not_called()
        self.assertTrue(snap["restricted"])
        self.assertEqual(snap["current_users"], 2)


class NamedAdminClientTests(unittest.IsolatedAsyncioTestCase):
    """A delivery named only by its panel admin reads the quota with that admin's own client."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=44, telegram_id=4044, referral_code="s44", role="reseller"),
                ResellerProfile(user_id=44, is_active=True, pg_admin_username="Shop1"),
            ])
            await session.commit()

    async def deliver_as(self, username: str, check=None) -> tuple[AsyncMock, AsyncMock]:
        own = _own_client({"username": username, "status": "active", "total_users": 0,
                           "permission_overrides": {"max_users": 5}})
        for_shop, for_staff = AsyncMock(return_value=own), AsyncMock(return_value=own)
        async with self.Session() as session:
            with patch("app.services.pasarguard.get_pg") as get_pg, \
                    patch("app.services.pasarguard.get_pg_for_reseller", for_shop), \
                    patch("app.services.pasarguard.get_pg_for_staff", for_staff), \
                    patch("app.services.provision_gate.assert_billing_allows_provision", AsyncMock()):
                if check is None:
                    await assert_reseller_can_deliver(pg_admin_username=username, from_template=True, session=session)
                else:
                    await check(session, reseller_user_id=44, pg_admin_username=username, from_template=True)
            get_pg.assert_not_called()
        return for_shop, for_staff

    async def test_the_shop_gates_read_the_quota_with_the_shops_client(self) -> None:
        for gate in (assert_provision_create, assert_provision_renew):
            with self.subTest(gate=gate.__name__):
                for_shop, _for_staff = await self.deliver_as("shop1", gate)
                self.assertEqual(for_shop.await_args.args[1], 44)

    async def test_a_shops_admin_reads_through_the_shops_client(self) -> None:
        for_shop, for_staff = await self.deliver_as("shop1")
        self.assertEqual(for_shop.await_args.args[1], 44)
        for_staff.assert_not_awaited()

    async def test_a_staff_admin_reads_through_the_staff_client(self) -> None:
        for_shop, for_staff = await self.deliver_as("staff1")
        for_shop.assert_not_awaited()
        self.assertEqual(for_staff.await_args.kwargs["pg_username"], "staff1")


if __name__ == "__main__":
    unittest.main()
