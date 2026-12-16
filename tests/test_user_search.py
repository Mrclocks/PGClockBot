"""Staff find users and resellers by numeric id or Telegram @username, inside their own scope only."""

from __future__ import annotations

import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser
from app.services.user_search import clean_handle, find_bot_user, search_bot_users, with_search_matches
from app.services.users_ops import scoped_users_where
from tests.postgres_support import scoped_async_engine

SHOP = 5


class CleanHandleTests(unittest.TestCase):
    def test_the_usual_ways_of_writing_a_username(self) -> None:
        for raw in ("@Ali_Shop", " Ali_Shop ", "t.me/Ali_Shop", "https://t.me/Ali_Shop", "@ Ali_Shop",
                    "https://www.t.me/Ali_Shop"):
            with self.subTest(raw=raw):
                self.assertEqual(clean_handle(raw), "Ali_Shop")
        self.assertEqual(clean_handle(None), "")


class UserSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all([
            BotUser(id=SHOP, telegram_id=5005, referral_code="o5", role="reseller", username="Shop_Owner"),
            BotUser(id=10, telegram_id=1010, referral_code="c10", role="user", username="Ali_Shop"),
            BotUser(id=11, telegram_id=1011, referral_code="c11", role="user", username="other_100%",
                    reseller_id=SHOP),
            BotUser(id=12, telegram_id=1012, referral_code="c12", role="user", username="alishop2"),
        ])
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_a_username_or_numeric_id_finds_one_user(self) -> None:
        platform = BotUser.reseller_id.is_(None)
        for raw in ("@ali_shop", "ALI_SHOP", "t.me/Ali_Shop", "1010"):
            with self.subTest(raw=raw):
                self.assertEqual(int((await find_bot_user(self.session, raw, scope=platform)).id), 10)
        self.assertEqual(int((await find_bot_user(self.session, "@Shop_Owner", scope=platform)).id), SHOP)
        self.assertIsNone(await find_bot_user(self.session, "@ali", scope=platform), "an exact username only")

    async def test_a_user_outside_the_scope_is_never_found(self) -> None:
        platform = BotUser.reseller_id.is_(None)
        for raw in ("@other_100%", "1011"):
            with self.subTest(raw=raw):
                self.assertIsNone(await find_bot_user(self.session, raw, scope=platform))

    async def test_the_list_search_reaches_users_beyond_the_recent_window(self) -> None:
        platform = scoped_users_where(None)
        found = await with_search_matches(self.session, [], platform, "@ALI")
        self.assertEqual([int(u.id) for u in found], [12, 10], "partial, case-insensitive, newest first")
        shop = await with_search_matches(self.session, [], scoped_users_where(SHOP), "ali")
        self.assertEqual(shop, [], "the shop sees only its own customers")

    async def test_like_wildcards_in_the_query_are_literal(self) -> None:
        found = await with_search_matches(self.session, [], scoped_users_where(SHOP), "%")
        self.assertEqual([int(u.id) for u in found], [11])
        self.assertEqual(await with_search_matches(self.session, [], scoped_users_where(None), "_"),
                         [await self.session.get(BotUser, 10)])


class LargeTelegramIdSearchTests(unittest.IsolatedAsyncioTestCase):
    """Telegram ids above the 32-bit range of ``bot_users.id``, as most current ids are."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all([
            BotUser(id=SHOP, telegram_id=7123456789, referral_code="o5", role="reseller", full_name="فروشگاه"),
            BotUser(id=20, telegram_id=6987654321, referral_code="c20", role="user", reseller_id=SHOP,
                    full_name="کاربر۱۲"),
            BotUser(id=21, telegram_id=8000000001, referral_code="c21", role="user"),
        ])
        await self.session.commit()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def _search(self, raw: str, scope) -> list[int]:
        users, _more = await search_bot_users(self.session, raw, scope=scope)
        return [int(u.id) for u in users]

    async def test_a_reseller_is_found_by_a_large_numeric_id(self) -> None:
        resellers = BotUser.role == "reseller"
        for raw in ("7123456789", "۷۱۲۳۴۵۶۷۸۹", "٧١٢٣٤٥٦٧٨٩", "56789"):
            with self.subTest(raw=raw):
                self.assertEqual(await self._search(raw, resellers), [SHOP])
        self.assertEqual(int((await find_bot_user(self.session, "۷۱۲۳۴۵۶۷۸۹", scope=resellers)).id), SHOP)

    async def test_a_customer_is_found_by_a_large_numeric_id_inside_the_shop_only(self) -> None:
        self.assertEqual(await self._search("6987654321", scoped_users_where(SHOP)), [20])
        self.assertEqual(await self._search("6987654321", BotUser.reseller_id.is_(None)), [])
        self.assertEqual(await self._search("8000000001", BotUser.reseller_id.is_(None)), [21])
        found = await with_search_matches(self.session, [], scoped_users_where(SHOP), "6987654321")
        self.assertEqual([int(u.id) for u in found], [20], "the web users list search")

    async def test_a_small_number_still_matches_the_row_id(self) -> None:
        self.assertEqual(await self._search("21", BotUser.reseller_id.is_(None)), [21])

    async def test_persian_digits_inside_a_stored_name_match_any_digits(self) -> None:
        for raw in ("12", "۱۲", "کاربر۱۲"):
            with self.subTest(raw=raw):
                self.assertEqual(await self._search(raw, scoped_users_where(SHOP)), [20])

    async def test_digit_like_symbols_are_text_not_an_id(self) -> None:
        for raw in ("²", "²³⁴⁵", "9" * 30):
            with self.subTest(raw=raw):
                self.assertEqual(await self._search(raw, BotUser.reseller_id.is_(None)), [])
                self.assertIsNone(await find_bot_user(self.session, raw, scope=BotUser.reseller_id.is_(None)))


if __name__ == "__main__":
    unittest.main()
