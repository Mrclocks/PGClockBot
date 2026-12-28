"""The web users page filters, counts, sorts and pages every customer of the shop in the database."""

from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, CustomerTrustEvent, Plan, ResellerProfile, UserService
from app.services.customer_list import FILTER_KEYS, SORT_NAME, SORT_URGENT, WEB_DEFAULT_SORT, WEB_SORT_OPTIONS, customer_counts
from app.services.users_ops import build_users_ops_page, users_list_href
from app.services.users_page import (
    PAGE_SIZE,
    UsersPageQuery,
    bulk_message_targets,
    load_users_page,
    parse_page,
    parse_web_sort,
)
from tests.postgres_support import scoped_async_engine

SHOP, OTHER_SHOP = 900, 901


def now() -> datetime:
    return datetime.now(timezone.utc)


def user(user_id: int, name: str | None = None, *, shop: int | None = None, blocked: bool = False,
         role: str = "user") -> BotUser:
    return BotUser(
        id=user_id, telegram_id=10_000 + user_id, referral_code=f"r{user_id}", full_name=name or f"u{user_id}",
        reseller_id=shop, is_blocked=blocked, role=role,
    )


def service(service_id: int, user_id: int, *, shop: int | None = None, expires_in: float | None = None,
            synced: bool = True, low: bool = False, notified_expire: bool = False,
            plan_id: int | None = None, bought_days_ago: int = 0) -> UserService:
    return UserService(
        id=service_id, bot_user_id=user_id, shop_id=shop, plan_id=plan_id, pg_username=f"svc{service_id}",
        quota_synced_at=now() if synced else None,
        quota_expire_at=now() + timedelta(days=expires_in) if expires_in is not None else None,
        notified_traffic=low, notified_expire=notified_expire,
        created_at=now() - timedelta(days=bought_days_ago),
    )


class UsersPageCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await self.seed(user(SHOP, "shop one", role="reseller"), user(OTHER_SHOP, "shop two", role="reseller"),
                        Plan(id=1, name="ماهانه", price=100, duration_days=30))

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def seed(self, *rows) -> None:
        async with self.Session() as session:
            for row in rows:
                session.add(row)
                await session.flush()
            await session.commit()

    async def page(self, **kwargs):
        kwargs.setdefault("shop_id", None)
        async with self.Session() as session:
            return await load_users_page(session, UsersPageQuery(**kwargs))

    async def mixed_customers(self) -> None:
        """Every combination the urgency score weighs, for the platform."""
        await self.seed(
            user(1), user(2), user(3, blocked=True), user(4), user(5), user(6), user(7), user(8),
            service(11, 1, expires_in=1.5), service(12, 1, expires_in=60),
            service(21, 2, expires_in=2.5, low=True),
            service(41, 4, expires_in=20, low=True),
            service(51, 5, expires_in=-2, notified_expire=True),
            service(61, 6, synced=False, plan_id=1, bought_days_ago=28),
            service(71, 7, expires_in=None),
            service(81, 8, expires_in=40, notified_expire=True),
        )


class ParityTests(UsersPageCase):
    """The database agrees with the row flags the page shows for each customer."""

    async def test_counts_match_the_rows_flags(self) -> None:
        await self.mixed_customers()
        async with self.Session() as session:
            customers = [await session.get(BotUser, i) for i in range(1, 9)]
            _rows, expected, _key = await build_users_ops_page(session, customers, shop_id=None)
            counted = await customer_counts(session, shop_id=None)
        self.assertEqual({key: counted[key] for key in ("total", *FILTER_KEYS)}, expected)

    async def test_urgent_order_matches_the_rows_urgency(self) -> None:
        await self.mixed_customers()
        page = await self.page(sort=SORT_URGENT)
        async with self.Session() as session:
            customers = [await session.get(BotUser, i) for i in range(1, 9)]
            expected, _counts, _key = await build_users_ops_page(session, customers, shop_id=None)
        self.assertEqual([int(r.user.id) for r in page.rows], [int(r.user.id) for r in expected])
        # Equal scores keep the newest first; a customer without a service scores 0, as its row does.
        self.assertEqual([int(r.user.id) for r in page.rows][:5], [2, 6, 1, 4, 5])

    async def test_each_filter_lists_exactly_the_flagged_customers(self) -> None:
        await self.mixed_customers()
        expected = {
            "expiring": {1, 2, 6},
            "low_volume": {2, 4},
            "no_service": {3},
            "blocked": {3},
            "alerts": {1, 2, 4, 5, 6},
        }
        for key, ids in expected.items():
            with self.subTest(key=key):
                page = await self.page(filter_key=key)
                self.assertEqual({int(r.user.id) for r in page.rows}, ids)
                self.assertEqual(page.total, len(ids))


class WholeListTests(UsersPageCase):
    async def test_a_filter_finds_customers_beyond_the_newest_two_hundred(self) -> None:
        await self.seed(*(user(i) for i in range(1, 231)), service(1, 1, expires_in=1))
        page = await self.page(filter_key="expiring")
        self.assertEqual([int(r.user.id) for r in page.rows], [1])
        everyone = await self.page()
        self.assertEqual(everyone.counts["total"], 230)
        self.assertEqual(everyone.counts["expiring"], 1)

    async def test_pages_split_every_customer_without_repeats(self) -> None:
        await self.seed(*(user(i) for i in range(1, PAGE_SIZE + 6)))
        first = await self.page(sort=SORT_NAME)
        second = await self.page(sort=SORT_NAME, page=2)
        past_end = await self.page(sort=SORT_NAME, page=9)
        ids = [int(r.user.id) for r in first.rows + second.rows]
        self.assertEqual(len(ids), PAGE_SIZE + 5)
        self.assertEqual(len(set(ids)), PAGE_SIZE + 5)
        self.assertEqual((first.page, first.pages, first.has_prev, first.has_next), (1, 2, False, True))
        self.assertEqual((past_end.page, past_end.has_next), (2, False))

    async def test_a_search_is_sorted_and_counted_within_its_matches(self) -> None:
        await self.seed(user(1, "Sara"), user(2, "sam"), user(3, "Reza"), service(21, 2, expires_in=1))
        page = await self.page(search="sa", sort=SORT_NAME)
        self.assertEqual([int(r.user.id) for r in page.rows], [2, 1])
        self.assertEqual((page.counts["total"], page.counts["expiring"]), (2, 1))

    async def test_a_deep_linked_customer_leads_the_first_page_even_outside_the_filter(self) -> None:
        await self.seed(user(1), user(2), service(21, 2, expires_in=1))
        page = await self.page(filter_key="expiring", focus_uid=1)
        self.assertEqual([int(r.user.id) for r in page.rows], [1, 2])
        self.assertEqual(page.focus_uid, 1)


class ColumnSortTests(UsersPageCase):
    """The service and volume columns of the wide table sort every customer, by the figure their row shows."""

    async def seed_volumes(self) -> None:
        small, big = service(11, 1), service(12, 1)
        small.quota_data_limit_bytes, big.quota_data_limit_bytes = 40 * 1024**3, 90 * 1024**3
        unlimited, planned = service(21, 2), service(31, 3, synced=False, plan_id=2)
        unlimited.quota_data_limit_bytes = 0
        await self.seed(Plan(id=2, name="کم‌حجم", price=100, duration_days=30, data_limit_gb=10),
                        user(1), user(2), user(3), user(4), small, big, unlimited, planned)

    async def test_volume_goes_from_the_smallest_and_leaves_unlimited_last(self) -> None:
        await self.seed_volumes()
        page = await self.page(sort=parse_web_sort("v"))
        self.assertEqual([int(r.user.id) for r in page.rows], [3, 1, 4, 2])
        self.assertEqual([r.volume_text for r in page.rows][:2], ["10 گیگ", "40 گیگ"])

    async def test_services_go_from_the_most(self) -> None:
        await self.seed_volumes()
        page = await self.page(sort=parse_web_sort("s"))
        self.assertEqual([(int(r.user.id), r.service_count) for r in page.rows], [(1, 2), (3, 1), (2, 1), (4, 0)])

    async def test_another_shops_services_do_not_move_a_shops_customer(self) -> None:
        await self.seed(user(1, shop=SHOP), user(2, shop=SHOP), service(21, 2, shop=SHOP),
                        service(11, 1, shop=OTHER_SHOP), service(12, 1, shop=OTHER_SHOP))
        page = await self.page(shop_id=SHOP, sort=parse_web_sort("s"))
        self.assertEqual([int(r.user.id) for r in page.rows], [2, 1])


class ShopIsolationTests(UsersPageCase):
    async def test_a_shop_lists_counts_and_flags_only_its_own(self) -> None:
        await self.seed(
            user(1, shop=SHOP), user(2, shop=OTHER_SHOP), user(3),
            # Customer 1 bought an expiring service from another seller: not this shop's alert.
            service(11, 1, shop=OTHER_SHOP, expires_in=1),
            service(12, 1, shop=SHOP, expires_in=50),
            service(21, 2, shop=OTHER_SHOP, expires_in=1),
        )
        page = await self.page(shop_id=SHOP)
        self.assertEqual([int(r.user.id) for r in page.rows], [1])
        self.assertEqual((page.counts["total"], page.counts["expiring"]), (1, 0))
        expiring = await self.page(shop_id=SHOP, filter_key="expiring")
        self.assertEqual(expiring.rows, [])

    async def test_a_deep_link_to_another_shops_customer_is_ignored(self) -> None:
        await self.seed(user(1, shop=SHOP), user(2, shop=OTHER_SHOP))
        page = await self.page(shop_id=SHOP, focus_uid=2)
        self.assertEqual([int(r.user.id) for r in page.rows], [1])
        self.assertIsNone(page.focus_uid)

    async def test_a_search_never_reaches_another_shops_customers(self) -> None:
        await self.seed(user(1, "Sara", shop=SHOP), user(2, "Sara", shop=OTHER_SHOP))
        page = await self.page(shop_id=SHOP, search="sara")
        self.assertEqual([int(r.user.id) for r in page.rows], [1])

    async def test_bulk_targets_are_this_shops_unblocked_customers_by_its_own_services(self) -> None:
        await self.seed(
            user(1, shop=SHOP), user(2, shop=SHOP, blocked=True), user(3, shop=OTHER_SHOP), user(4, shop=SHOP),
            service(11, 1, shop=SHOP, expires_in=1), service(21, 2, shop=SHOP, expires_in=1),
            service(31, 3, shop=OTHER_SHOP, expires_in=1), service(41, 4, shop=OTHER_SHOP, expires_in=1),
        )
        async with self.Session() as session:
            targets = await bulk_message_targets(session, shop_id=SHOP, filter_key="expiring", limit=40)
        self.assertEqual([int(u.id) for u in targets], [1])


class AddressTests(unittest.TestCase):
    def test_hostile_page_and_sort_values_fall_back(self) -> None:
        for raw in (None, "", "0", "-3", "abc", "1e9", "9999999"):
            self.assertEqual(parse_page(raw), 1, raw)
        self.assertEqual(parse_page("3"), 3)
        for raw in (None, "", "zz", "u;drop", "<b>"):
            self.assertEqual(parse_web_sort(raw), WEB_DEFAULT_SORT, raw)
        self.assertEqual(parse_web_sort("w"), "w")

    def test_links_keep_sort_and_page(self) -> None:
        self.assertEqual(users_list_href(filter_key="expiring", sort="w", page=3), "/users?filter=expiring&sort=w&page=3")
        self.assertEqual(users_list_href(sort=None, page=1), "/users")


class UsersRouteTests(unittest.IsolatedAsyncioTestCase):
    """The page itself: the order in effect is marked on its header and kept in every link."""

    async def asyncSetUp(self) -> None:
        # Imported here so the service tests above do not build the whole panel app.
        from tests.test_panel_session_guards import PanelSessionCase
        from tests.test_update_owner_only import SHOP_SESSION

        self.harness = PanelSessionCase("run")
        # No test runner runs the harness, so this test undoes what the harness patches for the whole process.
        self.harness.addCleanup = self.addCleanup
        await self.harness.asyncSetUp()
        self.addAsyncCleanup(self.harness.asyncTearDown)
        self.cookie = f"session={self.harness.signer.dumps(SHOP_SESSION)}"
        async with async_sessionmaker(self.harness.engine, expire_on_commit=False)() as session:
            session.add_all([user(100 + i, f"c{i}", shop=5) for i in range(PAGE_SIZE + 2)])
            await session.commit()

    async def open(self, address: str) -> str:
        response = await self.harness.client.get(address, headers={"cookie": self.cookie})
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_server_order_is_marked_and_kept_across_pages(self) -> None:
        html = await self.open("/users?sort=w&page=2")
        self.assertRegex(html, r'data-sort-href="/users\?sort=w"\s+aria-sort="descending"')
        self.assertIn('href="/users?sort=w"', html)  # back to page one, same order
        self.assertIn("صفحه ۲ از ۲", html)

    async def test_the_mini_app_offers_the_pages_orders_in_its_words_and_order(self) -> None:
        shown = re.findall(r'data-list-sort-label="([^"]+)"[^>]*data-list-sort-order="(\d+)"', await self.open("/users"))
        labels = [label for label, place in sorted(shown, key=lambda order: int(order[1]))]
        self.assertEqual([option.label for option in WEB_SORT_OPTIONS], labels)

    async def test_the_row_shows_the_trust_score_of_this_shop_only(self) -> None:
        async with async_sessionmaker(self.harness.engine, expire_on_commit=False)() as session:
            session.add_all([
                CustomerTrustEvent(user_id=100, shop_id=5, kind="reject", delta=-30, title="t", actor="a"),
                CustomerTrustEvent(user_id=101, shop_id=None, kind="reject", delta=-30, title="t", actor="a"),
            ])
            await session.commit()

        def status(html: str, uid: int) -> str:
            return html.split(f'id="user-{uid}"')[1].split('li-title">')[1].split("</td>")[0]

        first = await self.open("/users?uid=100")
        self.assertIn('title="اعتماد ۴۰ از ۱۰۰"', status(first, 100))
        self.assertIn("person-tag--warn", status(first, 100))
        second = await self.open("/users?uid=101")
        self.assertIn('title="اعتماد ۷۰ از ۱۰۰"', status(second, 101), "what another shop took off is not said here")

    async def test_the_trust_level_needs_the_payments_permission(self) -> None:
        from tests.test_update_owner_only import SHOP_SESSION

        async with async_sessionmaker(self.harness.engine, expire_on_commit=False)() as session:
            await session.execute(
                update(ResellerProfile).where(ResellerProfile.user_id == 5).values(web_permissions="dashboard,orders")
            )
            await session.commit()
        self.cookie = f"session={self.harness.signer.dumps({**SHOP_SESSION, 'permissions': ['dashboard', 'orders']})}"
        self.assertNotIn("از ۱۰۰", await self.open("/users"))

    async def test_a_tampered_order_or_page_opens_the_default(self) -> None:
        html = await self.open("/users?sort=%3Cb%3E&page=-4")
        self.assertRegex(html, r'data-sort-href="/users"\s+aria-sort="descending"')
        self.assertNotIn("sort=%3C", html)
        self.assertIn("صفحه ۱ از ۲", html)
