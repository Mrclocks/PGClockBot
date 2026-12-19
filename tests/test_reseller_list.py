"""The admin's resellers list sorts every reseller in the database, with its sort buttons in the rich message."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InputRichMessage
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import admin
from app.db import Base
from app.db.models import BotUser, BotUserShop, Order
from app.services.reseller_list import (
    DEFAULT_SORT,
    SORT_CUSTOMERS,
    SORT_NAME,
    SORT_NEWEST,
    SORT_SALES,
    ResellerPage,
    ResellerRow,
    parse_reseller_sort,
    reseller_page,
)
from tests.postgres_support import scoped_async_engine

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def person(user_id: int, name: str | None = None, *, role: str = "user", shop: int | None = None) -> BotUser:
    return BotUser(
        id=user_id, telegram_id=10_000 + user_id, referral_code=f"r{user_id}", full_name=name or f"p{user_id}",
        role=role, reseller_id=shop,
    )


def reseller(user_id: int, name: str | None = None) -> BotUser:
    return person(user_id, name, role="reseller")


def order(order_id: int, shop: int, amount: int, *, status: str = "delivered", days_ago: int = 1) -> Order:
    return Order(
        id=order_id, user_id=1, reseller_id=shop, amount=amount, status=status,
        created_at=NOW - timedelta(days=days_ago),
    )


class ResellerListCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await self.seed(person(1, "buyer"))

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def seed(self, *rows) -> None:
        async with self.Session() as session:
            for row in rows:
                session.add(row)
                await session.flush()
            await session.commit()

    async def listed(self, sort: str, *, page: int = 0, size: int = 50) -> ResellerPage:
        async with self.Session() as session:
            return await reseller_page(session, sort=sort, page=page, size=size, now=NOW)


class SortTests(ResellerListCase):
    async def test_only_resellers_newest_first(self) -> None:
        await self.seed(reseller(10), reseller(11), person(12))
        self.assertEqual([int(r.user.id) for r in (await self.listed(SORT_NEWEST)).rows], [11, 10])

    async def test_customers_count_each_person_once_across_attribution_and_membership(self) -> None:
        await self.seed(
            reseller(10), reseller(11), reseller(12),
            person(20, shop=10), person(21, shop=10), person(22, shop=11), person(23), person(24),
            # Customer 20 is attributed to shop 10 and also recorded as its member: one customer.
            BotUserShop(bot_user_id=20, shop_id=10),
            BotUserShop(bot_user_id=23, shop_id=11), BotUserShop(bot_user_id=24, shop_id=11),
        )
        rows = (await self.listed(SORT_CUSTOMERS)).rows
        self.assertEqual([(int(r.user.id), r.customers) for r in rows], [(11, 3), (10, 2), (12, 0)])

    async def test_sales_count_paid_orders_of_the_last_thirty_days_only(self) -> None:
        await self.seed(
            reseller(10), reseller(11), reseller(12),
            order(1, 10, 500), order(2, 10, 200, status="paid"),
            order(3, 11, 600), order(4, 11, 9_000, status="pending"), order(5, 11, 9_000, days_ago=45),
            order(6, 12, 50, status="delivering"),
        )
        rows = (await self.listed(SORT_SALES)).rows
        self.assertEqual([(int(r.user.id), r.sales) for r in rows], [(10, 700), (11, 600), (12, 50)])

    async def test_names_sort_alphabetically_across_pages(self) -> None:
        await self.seed(reseller(10, "zahra"), reseller(11, "Ali"), reseller(12, "mina"))
        first = await self.listed(SORT_NAME, size=2)
        second = await self.listed(SORT_NAME, page=1, size=2)
        self.assertEqual([int(r.user.id) for r in first.rows + second.rows], [11, 12, 10])
        self.assertEqual((first.count, first.total), (2, 3))

    async def test_a_page_past_the_end_shows_the_last(self) -> None:
        await self.seed(reseller(10), reseller(11), reseller(12))
        page = await self.listed(SORT_NEWEST, page=7, size=2)
        self.assertEqual((page.index, [int(r.user.id) for r in page.rows]), (1, [10]))

    def test_unknown_sort_codes_open_the_default(self) -> None:
        for raw in (None, "", "x", "w", "c;drop"):
            self.assertEqual(parse_reseller_sort(raw), DEFAULT_SORT, raw)
        self.assertEqual(parse_reseller_sort("s"), SORT_SALES)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def open(self, data: str, page: ResellerPage):
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        with (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)),
            patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
            patch.object(admin, "_is_admin", return_value=True),
            patch.object(admin, "get_all_settings", AsyncMock(return_value={})),
            patch.object(admin, "reseller_page", AsyncMock(return_value=page)) as listed,
            patch.object(admin, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await admin.adm_resellers_list(callback, MagicMock(), MagicMock(role="admin"))
        return listed, edit.await_args.kwargs

    async def test_the_tapped_order_and_page_are_listed_with_the_sorted_number_shown(self) -> None:
        row = ResellerRow(user=reseller(10, "Ali"), customers=12, sales=0)
        listed, kwargs = await self.open(
            "adm:resellers:list:c:1", ResellerPage(rows=[row], index=1, count=2, total=11, sort=SORT_CUSTOMERS)
        )
        self.assertEqual((listed.await_args.kwargs["sort"], listed.await_args.kwargs["page"]), (SORT_CUSTOMERS, 1))
        self.assertIsInstance(kwargs["rich_message"], InputRichMessage)
        sorts = [b["callback_data"] for block in kwargs["rich_message"].model_dump(exclude_none=True)["blocks"]
                 if "buttons" in block for b in block["buttons"]]
        self.assertEqual(sorts, ["adm:resellers:list:n:0", "adm:resellers:list:c:0",
                                 "adm:resellers:list:s:0", "adm:resellers:list:a:0"])
        keyboard = [b for line in kwargs["reply_markup"].inline_keyboard for b in line]
        self.assertEqual(keyboard[0].text, "🤝 Ali · 👥۱۲")
        self.assertIn("adm:resellers:list:c:0", [b.callback_data for b in keyboard])  # previous page, same order

    async def test_the_menus_old_first_page_button_still_opens_the_list(self) -> None:
        listed, _kwargs = await self.open("adm:resellers:list:0", ResellerPage(rows=[], index=0, count=1, total=0,
                                                                                sort=DEFAULT_SORT))
        self.assertEqual((listed.await_args.kwargs["sort"], listed.await_args.kwargs["page"]), (DEFAULT_SORT, 0))

    async def test_a_non_admin_gets_no_list(self) -> None:
        callback = MagicMock(data="adm:resellers:list:0", answer=AsyncMock(), message=MagicMock())
        with (
            patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)),
            patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)),
            patch.object(admin, "_is_admin", return_value=False),
            patch.object(admin, "reseller_page", AsyncMock()) as listed,
        ):
            await admin.adm_resellers_list(callback, MagicMock(), MagicMock(role="user"))
        listed.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
