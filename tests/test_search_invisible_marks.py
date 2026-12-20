"""An id or @username copied from a Persian (right-to-left) Telegram client is still found.

Such a client wraps a copied number or handle in invisible direction marks (U+200F, U+2066…U+2069).
The query then was not a number, so a person without a @username could not be found by their id.
"""

from __future__ import annotations

import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers.subscription_lookup import staff_user_search
from app.db import Base
from app.db.models import BotUser
from app.services.command_data_search import DataKind, DataScope, search_data
from app.services.list_query import fold_search_text
from app.services.shop_membership import shop_member_clause
from app.services.user_search import clean_handle, find_bot_user, search_bot_users
from app.services.users_ops import scoped_users_where
from tests.postgres_support import scoped_async_engine

NO_HANDLE_ID = 411114812
COPIED_IDS = (
    "411114812\u200f",  # right-to-left mark
    "\u200e411114812",  # left-to-right mark
    "\u2066411114812\u2069",  # left-to-right isolate
    "\u2068۴۱۱۱۱۴۸۱۲\u2069",  # first-strong isolate around Persian digits
    "\u202a411114812\u202c",  # embedding
    "\ufeff411114812\u200b",  # byte-order mark and zero-width space
)
OWNER_SCOPE = DataScope(shop_id=None, customers=True, resellers=True, orders=True)


class FoldTests(unittest.TestCase):
    def test_direction_marks_are_dropped_and_the_half_space_still_folds(self) -> None:
        for raw in COPIED_IDS:
            self.assertEqual(fold_search_text(raw), "411114812", repr(raw))
        self.assertEqual(clean_handle("\u2066@Sara_Shop\u2069"), "Sara_Shop")
        self.assertEqual(fold_search_text("نیم\u200cفاصله\u200f"), "نیم فاصله")


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import app.db.models  # noqa: F401  (registers every table)

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=NO_HANDLE_ID, referral_code="r1", username=None, full_name=None),
                BotUser(id=2, telegram_id=411000002, referral_code="r2", username="Sara_Shop", full_name="Sara"),
                # A name stored with a direction mark is found by the plain name too.
                BotUser(id=3, telegram_id=411000003, referral_code="r3", full_name="\u200fمهسا"),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_every_search_finds_the_person_without_a_username_by_a_copied_id(self) -> None:
        async with self.Session() as session:
            for raw in COPIED_IDS:
                with self.subTest(raw=repr(raw)):
                    found = await find_bot_user(session, raw, scope=shop_member_clause(None))
                    self.assertEqual(found and found.id, 1)
                    users, _more = await search_bot_users(session, raw, scope=scoped_users_where(None))
                    self.assertEqual([u.id for u in users], [1])
                    hits = await search_data(session, raw, OWNER_SCOPE)
                    self.assertIn((DataKind.CUSTOMER, 1), {(h.kind, h.entity_id) for h in hits})
                    _text, markup = await staff_user_search(session, raw, shop_id=None)
                    targets = {b.callback_data for row in markup.inline_keyboard for b in row}
                    self.assertIn("adm:users:view:1", targets)

    async def test_a_copied_username_and_a_marked_stored_name_are_found(self) -> None:
        async with self.Session() as session:
            found = await find_bot_user(session, "\u2066@sara_shop\u2069", scope=shop_member_clause(None))
            self.assertEqual(found and found.id, 2)
            users, _more = await search_bot_users(session, "مهسا", scope=scoped_users_where(None))
            self.assertEqual([u.id for u in users], [3])

    async def test_marks_alone_are_not_a_query(self) -> None:
        async with self.Session() as session:
            users, _more = await search_bot_users(session, "\u200f\u2066\u2069", scope=scoped_users_where(None))
        self.assertEqual(users, [])


if __name__ == "__main__":
    unittest.main()
