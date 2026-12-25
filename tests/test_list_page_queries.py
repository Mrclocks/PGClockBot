"""The finance, customer and campaign lists read each thing once, and still find the same rows."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import event, select

from app.db.models import BotUser, Order, Payment, Plan, UserService
from app.services.customer_list import FILTER_KEYS
from app.services.order_search import order_search_clause, payment_search_clause
from app.services.receipt_matching import receipt_matches, receipt_matches_for_page
from app.services.users_page import UsersPageQuery, load_users_page
from tests.postgres_support import PostgresTestCase

SHOP = 2
NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)


class ListCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=5551, referral_code="a", username="Ali_1", full_name="علی"),
                BotUser(id=SHOP, telegram_id=5552, referral_code="b", username="shop", role="reseller"),
                BotUser(id=3, telegram_id=5553, referral_code="c", username="aliX1", full_name="100%"),
                Plan(id=1, name="ماهانه Gold", price=1000),
                Plan(id=4, name="other", price=1000),
            ])
            await session.commit()

    @contextmanager
    def statements(self) -> Iterator[list[str]]:
        seen: list[str] = []

        def note(_conn, _cursor, statement, *_rest) -> None:
            if statement.lstrip().upper().startswith("SELECT"):
                seen.append(statement)

        event.listen(self.engine.sync_engine, "before_cursor_execute", note)
        try:
            yield seen
        finally:
            event.remove(self.engine.sync_engine, "before_cursor_execute", note)


class ReceiptMatchTests(ListCase):
    async def add_payments(self, *rows: tuple[int, int, int], **fields: object) -> None:
        """Pending top-ups as (id, amount, minutes after ``NOW``)."""
        async with self.Session() as session:
            session.add_all([
                Payment(**{"id": number, "user_id": 1, "amount": amount, "status": "pending", "is_wallet_topup": True,
                           "receipt_file_id": "f", "created_at": NOW + timedelta(minutes=minutes), **fields})
                for number, amount, minutes in rows
            ])
            await session.commit()

    async def test_each_payment_gets_its_own_newest_matches_in_one_query(self) -> None:
        await self.add_payments(*((n, 100, n) for n in range(10, 18)), (30, 200, 0), (31, 200, 50), (32, 200, 200), (40, 300, 0))
        await self.add_payments((50, 200, 1), status="approved")
        async with self.Session() as session:
            with self.statements() as seen:
                found = await receipt_matches(session, [10, 12, 30, 40], window_minutes=60, shop_id=None)
        self.assertEqual(len(seen), 1)
        self.assertEqual({key: [m["id"] for m in rows] for key, rows in found.items()},
                         {10: [17, 16, 15, 14, 13], 12: [17, 16, 15, 14, 13], 30: [31]})

    async def test_the_page_asks_only_for_waiting_receipts_and_respects_the_switch(self) -> None:
        await self.add_payments((1, 100, 0), (2, 100, 1))
        await self.add_payments((3, 100, 2), receipt_file_id=None)
        async with self.Session() as session:
            payments = list(await session.scalars(select(Payment)))
            found = await receipt_matches_for_page(session, payments, {"receipt_match_window_minutes": "x"}, shop_id=None)
            self.assertEqual(sorted(found), [1, 2])
            off = {"receipt_auto_match_enabled": "0"}
            self.assertEqual(await receipt_matches_for_page(session, payments, off, shop_id=None), {})


class SearchTests(ListCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                Order(id=901, user_id=1, plan_id=1, amount=70_500, status="delivered", payment_method="card"),
                Order(id=902, user_id=3, plan_id=4, amount=80_000, status="pending", note="Renew:7"),
                Order(id=903, user_id=3, plan_id=None, amount=90_000, status="rejected", payment_method="wallet"),
            ])
            await session.flush()
            session.add_all([
                Payment(id=801, order_id=901, user_id=1, amount=70_500, method="card", status="approved"),
                Payment(id=802, order_id=None, user_id=3, amount=80_000, method="online", status="pending",
                        is_wallet_topup=True, review_note="Bank X"),
            ])
            await session.commit()

    async def orders(self, search: str) -> list[int]:
        async with self.Session() as session:
            return list(await session.scalars(select(Order.id).where(order_search_clause(search)).order_by(Order.id)))

    async def payments(self, search: str) -> list[int]:
        async with self.Session() as session:
            return list(await session.scalars(select(Payment.id).where(payment_search_clause(search)).order_by(Payment.id)))

    async def test_an_order_is_found_by_every_column(self) -> None:
        for search, expected in {
            "901": [901], "7050": [901], "5553": [902, 903], "DELIVER": [901], "renew:7": [902], "wallet": [903],
            "علی": [901], "gold": [901], "ali": [901, 902, 903], "nothing": [], "-1": [],
        }.items():
            with self.subTest(search):
                self.assertEqual(await self.orders(search), expected)

    async def test_a_payment_is_found_by_every_column(self) -> None:
        for search, expected in {
            "801": [801], "901": [801], "8000": [802], "5551": [801], "bank": [802], "Online": [802], "approved": [801],
            "علی": [801], "شارژ": [802], "خرید": [801], "nothing": [],
        }.items():
            with self.subTest(search):
                self.assertEqual(await self.payments(search), expected)

    async def test_wildcards_and_quotes_are_plain_text(self) -> None:
        self.assertEqual(await self.orders("ali_1"), [901])
        self.assertEqual(await self.orders("100%"), [902, 903])
        self.assertEqual(await self.orders("%"), [902, 903])
        self.assertEqual(await self.orders("' or 1=1 --"), [])


class UsersPageTests(ListCase):
    async def test_services_are_added_up_twice_at_most_and_totals_match(self) -> None:
        async with self.Session() as session:
            session.add_all([
                UserService(bot_user_id=1, pg_user_id=11, pg_username="s1", notified_traffic=True),
                UserService(bot_user_id=3, pg_user_id=12, pg_username="s2"),
            ])
            await session.commit()
            for key in ("all", *FILTER_KEYS):
                with self.subTest(key), self.statements() as seen:
                    page = await load_users_page(session, UsersPageQuery(shop_id=None, filter_key=key))
                    self.assertEqual(page.total, page.counts["total" if key == "all" else key])
                    self.assertEqual(page.total, len(page.rows))
                    self.assertLessEqual(sum("bool_or" in statement for statement in seen), 2)
            with self.statements() as seen:
                await load_users_page(session, UsersPageQuery(shop_id=None, sort="n"))
            self.assertEqual(sum("bool_or" in statement for statement in seen), 1)
