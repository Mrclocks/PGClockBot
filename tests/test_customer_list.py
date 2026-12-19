"""Customer lists sort across every customer of the shop in the database, and never cross shops."""

from __future__ import annotations

import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, Plan, ShopWallet, UserService
from app.services.customer_list import (
    DEFAULT_SORT,
    SORT_EXPIRY,
    SORT_NAME,
    SORT_NEWEST,
    SORT_WALLET,
    customer_page,
    parse_sort,
)
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SHOP, OTHER_SHOP = 900, 901


def user(user_id: int, name: str | None, *, shop: int | None = None, wallet: int = 0, role: str = "user") -> BotUser:
    return BotUser(
        id=user_id, telegram_id=10_000 + user_id, referral_code=f"r{user_id}", full_name=name,
        reseller_id=shop, wallet_balance=wallet, role=role,
    )


def service(service_id: int, user_id: int, *, shop: int | None = None, expires_in: float | None = None,
            synced: bool = True, cancelled: bool = False, plan_id: int | None = None,
            bought_days_ago: int = 0) -> UserService:
    return UserService(
        id=service_id, bot_user_id=user_id, shop_id=shop, plan_id=plan_id, is_cancelled=cancelled,
        pg_username=f"svc{service_id}",
        quota_synced_at=NOW if synced else None,
        quota_expire_at=NOW + timedelta(days=expires_in) if expires_in is not None else None,
        created_at=NOW - timedelta(days=bought_days_ago),
    )


class CustomerListCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                user(SHOP, "فروشگاه یک", role="reseller"),
                user(OTHER_SHOP, "فروشگاه دو", role="reseller"),
            ])
            await session.flush()
            session.add(Plan(id=1, name="ماهانه", price=100, duration_days=30))
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def seed(self, *rows) -> None:
        async with self.Session() as session:
            for row in rows:
                session.add(row)
                await session.flush()
            await session.commit()

    async def ids(self, *, shop: int | None, sort: str, page: int = 0, size: int = 50) -> list[int]:
        async with self.Session() as session:
            result = await customer_page(session, shop_id=shop, sort=sort, page=page, size=size, now=NOW)
        return [int(u.id) for u in result.users]


class SortTests(CustomerListCase):
    async def test_newest_comes_first(self) -> None:
        await self.seed(user(1, "الف"), user(2, "ب"), user(3, "پ"))
        self.assertEqual(await self.ids(shop=None, sort=SORT_NEWEST), [3, 2, 1])

    async def test_the_richest_customer_leads_across_every_page(self) -> None:
        await self.seed(*(user(i, f"u{i}", wallet=i * 10) for i in range(1, 8)), user(8, "rich", wallet=5))
        # Customer 7 holds the most, though the newest-first page of three would never show them.
        first = await self.ids(shop=None, sort=SORT_WALLET, size=3)
        second = await self.ids(shop=None, sort=SORT_WALLET, page=1, size=3)
        last = await self.ids(shop=None, sort=SORT_WALLET, page=2, size=3)
        self.assertEqual(first + second + last, [7, 6, 5, 4, 3, 2, 1, 8])

    async def test_soonest_upcoming_expiry_first_then_expired_unlimited_and_none(self) -> None:
        await self.seed(
            user(1, "soon"), user(2, "later"), user(3, "expired"), user(4, "unlimited"), user(5, "none"),
            user(6, "estimated"),
            service(11, 1, expires_in=2), service(12, 1, expires_in=40),
            service(21, 2, expires_in=10),
            service(31, 3, expires_in=-1),
            service(41, 4, expires_in=None),
            # Never synced: thirty plan days from a purchase 25 days ago leaves five.
            service(61, 6, synced=False, plan_id=1, bought_days_ago=25),
        )
        self.assertEqual(await self.ids(shop=None, sort=SORT_EXPIRY), [1, 6, 2, 5, 4, 3])

    async def test_a_cancelled_service_does_not_count_as_expiring(self) -> None:
        await self.seed(user(1, "a"), user(2, "b"), service(11, 1, expires_in=1, cancelled=True),
                        service(21, 2, expires_in=5))
        self.assertEqual(await self.ids(shop=None, sort=SORT_EXPIRY), [2, 1])

    async def test_names_sort_alphabetically_and_nameless_customers_last(self) -> None:
        nameless = user(4, None)
        nameless.username = None
        handle_only = user(5, "  ")
        handle_only.username = "Beta"
        await self.seed(user(1, "zahra"), user(2, "Ali"), user(3, "mina"), nameless, handle_only)
        self.assertEqual(await self.ids(shop=None, sort=SORT_NAME), [2, 5, 3, 1, 4])

    async def test_a_page_past_the_end_shows_the_last_page(self) -> None:
        await self.seed(user(1, "a"), user(2, "b"), user(3, "c"))
        async with self.Session() as session:
            result = await customer_page(session, shop_id=None, sort=SORT_NEWEST, page=99, size=2, now=NOW)
        self.assertEqual(([int(u.id) for u in result.users], result.index, result.count, result.total),
                         ([1], 1, 2, 3))

    def test_an_unknown_sort_falls_back_to_the_default(self) -> None:
        for raw in (None, "", "x", "w;drop", 7):
            self.assertEqual(parse_sort(raw), DEFAULT_SORT)
        self.assertEqual(parse_sort("e"), SORT_EXPIRY)


class ShopIsolationTests(CustomerListCase):
    async def test_a_shop_lists_only_its_own_customers(self) -> None:
        await self.seed(user(1, "platform"), user(2, "mine", shop=SHOP), user(3, "theirs", shop=OTHER_SHOP))
        self.assertEqual(await self.ids(shop=SHOP, sort=SORT_NEWEST), [2])
        self.assertEqual(await self.ids(shop=None, sort=SORT_NEWEST), [1])

    async def test_a_shop_sorts_by_its_own_wallet_never_the_platform_or_another_shop(self) -> None:
        await self.seed(
            user(1, "a", shop=SHOP, wallet=9_000), user(2, "b", shop=SHOP, wallet=0),
            ShopWallet(user_id=1, reseller_id=OTHER_SHOP, balance=50_000),
            ShopWallet(user_id=1, reseller_id=SHOP, balance=10),
            ShopWallet(user_id=2, reseller_id=SHOP, balance=20),
        )
        self.assertEqual(await self.ids(shop=SHOP, sort=SORT_WALLET), [2, 1])

    async def test_a_shop_sorts_by_expiry_of_its_own_services_only(self) -> None:
        await self.seed(
            user(1, "a", shop=SHOP), user(2, "b", shop=SHOP),
            service(11, 1, shop=OTHER_SHOP, expires_in=1), service(12, 1, shop=SHOP, expires_in=30),
            service(21, 2, shop=SHOP, expires_in=10),
        )
        self.assertEqual(await self.ids(shop=SHOP, sort=SORT_EXPIRY), [2, 1])


class WalletSortIndexMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_the_customers(self) -> None:
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0177_customer_wallet_sort_index.py"
        spec = importlib.util.spec_from_file_location("customer_wallet_sort_index", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine(tables=False)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY, wallet_balance INTEGER)"))
            conn.execute(text("INSERT INTO bot_users VALUES (1, 500)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                names = {index["name"] for index in sa.inspect(conn).get_indexes("bot_users")}
                self.assertIn(migration.INDEX, names)
                migration.downgrade()
                migration.downgrade()
                names = {index["name"] for index in sa.inspect(conn).get_indexes("bot_users")}
                self.assertNotIn(migration.INDEX, names)
            self.assertEqual(conn.execute(text("SELECT wallet_balance FROM bot_users")).scalar(), 500)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
