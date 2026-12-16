"""Staff find a customer by the phone they verified, only inside their own shop, without a stored phone."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db import Base
from app.db.models import BotUser, BotUserShop, PurchaseContact, Role
from app.services.contact_search import phone_match_ids, phone_owner_clause, typed_phone_hash
from app.services.trial_contact import hash_trial_phone
from app.services.user_search import customer_extra_clause, search_bot_users
from app.services.users_ops import scoped_users_where
from tests.postgres_support import scoped_async_engine, scoped_sync_engine
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

PHONE = "+989121234567"
OTHER_PHONE = "+989351112233"
SHOP = 5
OTHER_SHOP = 6
MIGRATION = Path(__file__).resolve().parents[1] / "alembic/versions/0173_purchase_contact_phone_index.py"


def stored_hash(phone: str) -> str:
    return hash_trial_phone(phone, secret=get_settings().web_secret, require_iran=False)


async def seed(session, *, with_shop: bool = True) -> None:
    if with_shop:
        session.add(BotUser(id=SHOP, telegram_id=105, referral_code="shop5", role=Role.RESELLER.value))
    session.add_all([
        BotUser(id=OTHER_SHOP, telegram_id=106, referral_code="shop6", role=Role.RESELLER.value),
        BotUser(id=10, telegram_id=1010, referral_code="p10", role=Role.USER.value, full_name="Platform buyer"),
        BotUser(id=11, telegram_id=1011, referral_code="s11", role=Role.USER.value, full_name="Shop buyer", reseller_id=SHOP),
        BotUser(id=12, telegram_id=1012, referral_code="o12", role=Role.USER.value, full_name="Other buyer",
                reseller_id=OTHER_SHOP),
        BotUser(id=13, telegram_id=1013, referral_code="t13", role=Role.USER.value, full_name="Handed over",
                reseller_id=SHOP),
    ])
    await session.flush()
    session.add(BotUserShop(bot_user_id=11, shop_id=SHOP))
    session.add_all([
        PurchaseContact(user_id=10, shop_key=0, telegram_id=1010, phone_hash=stored_hash(PHONE)),
        PurchaseContact(user_id=11, shop_key=SHOP, telegram_id=1011, phone_hash=stored_hash(PHONE)),
        PurchaseContact(user_id=12, shop_key=OTHER_SHOP, telegram_id=1012, phone_hash=stored_hash(PHONE)),
        # Verified by the account's earlier owner: the Telegram id no longer matches.
        PurchaseContact(user_id=13, shop_key=SHOP, telegram_id=999, phone_hash=stored_hash(OTHER_PHONE)),
    ])
    await session.commit()


class TypedPhoneTests(unittest.TestCase):
    def test_every_common_form_of_one_number_gives_the_stored_hash(self) -> None:
        expected = stored_hash(PHONE)
        for typed in ("09121234567", "+98 912 123 4567", "00989121234567", "989121234567", "9121234567",
                      "۰۹۱۲۱۲۳۴۵۶۷", "0912-123-4567"):
            self.assertEqual(typed_phone_hash(typed), expected, typed)

    def test_text_short_numbers_and_long_numbers_are_not_phones(self) -> None:
        for typed in ("", "Ali", "@ali", "12345", "0912abc4567", "1" * 16, None):
            self.assertIsNone(typed_phone_hash(typed), typed)
            self.assertIsNone(phone_owner_clause(typed, shop_id=None))


class PhoneLookupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await seed(session)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_a_number_finds_only_the_customer_who_verified_it_in_that_shop(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await phone_match_ids(session, "09121234567", shop_id=None), {10})
            self.assertEqual(await phone_match_ids(session, "09121234567", shop_id=SHOP), {11})
            self.assertEqual(await phone_match_ids(session, "09121234567", shop_id=OTHER_SHOP), {12})
            self.assertEqual(await phone_match_ids(session, "09129999999", shop_id=SHOP), set())

    async def test_a_contact_of_the_accounts_earlier_owner_is_not_found(self) -> None:
        async with self.Session() as session:
            self.assertEqual(await phone_match_ids(session, OTHER_PHONE, shop_id=SHOP), set())

    async def test_the_bot_search_finds_the_shop_customer_by_phone_and_nobody_else(self) -> None:
        async with self.Session() as session:
            for shop_id, scope, expected in (
                (SHOP, scoped_users_where(SHOP), [11]),
                (None, BotUser.reseller_id.is_(None), [10]),
            ):
                users, _more = await search_bot_users(
                    session, "0912 123 4567", scope=scope, also=customer_extra_clause("0912 123 4567", shop_id=shop_id),
                )
                self.assertEqual([int(u.id) for u in users], expected, shop_id)

    async def test_the_lookup_uses_the_shop_and_hash_index(self) -> None:
        async with self.Session() as session:
            await session.execute(sa.text("SET LOCAL enable_seqscan = off"))
            plan = "\n".join(
                row[0] for row in (await session.execute(sa.text(
                    "EXPLAIN SELECT user_id FROM purchase_contacts WHERE shop_key = 5 AND phone_hash = 'x'"
                ))).all()
            )
        self.assertIn("ix_purchase_contacts_shop_phone", plan)


class UserListPhoneSearchTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with Session() as session:
            await seed(session, with_shop=False)

    async def test_the_owner_list_finds_the_platform_customer_by_phone(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/users?q=09121234567")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Platform buyer", response.text)
        self.assertNotIn("Shop buyer", response.text)
        self.assertNotIn("Other buyer", response.text)

    async def test_the_shop_list_finds_only_its_own_customer_by_phone(self) -> None:
        response = await self.call(SHOP_SESSION, "GET", "/users?q=%2B98%20912%20123%204567")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Shop buyer", response.text)
        self.assertNotIn("Platform buyer", response.text)
        self.assertNotIn("Other buyer", response.text)


class PhoneIndexMigrationTests(unittest.TestCase):
    def test_upgrade_twice_then_downgrade_keeps_the_contacts(self) -> None:
        spec = importlib.util.spec_from_file_location("contact_phone_index_migration", MIGRATION)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as connection:
            connection.execute(sa.text(
                "CREATE TABLE purchase_contacts (user_id INTEGER, shop_key INTEGER, telegram_id BIGINT, "
                "phone_hash VARCHAR(64), PRIMARY KEY (user_id, shop_key))"
            ))
            connection.execute(sa.text("INSERT INTO purchase_contacts VALUES (1, 0, 1001, :h)"), {"h": "a" * 64})
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                migration.upgrade()
                names = {index["name"] for index in sa.inspect(connection).get_indexes("purchase_contacts")}
                self.assertIn(migration.INDEX, names)
                migration.downgrade()
                migration.downgrade()
                names = {index["name"] for index in sa.inspect(connection).get_indexes("purchase_contacts")}
                self.assertNotIn(migration.INDEX, names)
            self.assertEqual(connection.execute(sa.text("SELECT count(*) FROM purchase_contacts")).scalar(), 1)
        engine.dispose()

    def test_the_revision_follows_the_previous_head(self) -> None:
        spec = importlib.util.spec_from_file_location("contact_phone_index_migration_head", MIGRATION)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        self.assertEqual(migration.down_revision, "0172_button_color_defaults")


if __name__ == "__main__":
    unittest.main()
