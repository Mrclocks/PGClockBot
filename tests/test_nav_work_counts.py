"""The numbers beside «مالی» and «مشتری‌ها»: whose work they count, and that they match the page they lead to."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    BotUser, DeliveryFailure, Order, Payment, Plan, ServiceCancellation, ServiceEmergency, Ticket, UserService,
)
from app.services import panel_sidebar_counts
from app.services.inbox_entries import inbox_entries
from app.services.nav_work_counts import NO_WORK, WorkCounts, read_work_counts
from app.services.panel_inbox import build_inbox_context
from app.services.panel_sidebar_cache import invalidate_sidebar_counts, peek_work_counts, sidebar_cache_key, store_sidebar_counts
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SHOP = 1
OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
         "org_status": "active", "web_owner": True, "username": "owner"}


def shop_staff(*permissions: str) -> dict:
    return {"role": "reseller", "bot_user_id": SHOP, "permissions": list(permissions), "username": "shop"}


class WorkCountTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        invalidate_sidebar_counts()
        self.addCleanup(invalidate_sidebar_counts)
        self.sessions = async_sessionmaker(self.engine)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP, telegram_id=101, referral_code="u1", full_name="فروشگاه"),
                BotUser(id=2, telegram_id=102, referral_code="u2", full_name="مشتری"),
                Plan(id=1, name="یک‌ماهه", price=99_000, data_limit_gb=30, duration_days=30),
            ])
            await session.flush()
            # Platform: two receipts, one failed delivery and one ticket. The shop: one of each and two tickets.
            for number, shop, status in ((11, None, "awaiting_approval"), (12, None, "awaiting_approval"), (13, None, "paid"),
                                         (21, SHOP, "awaiting_approval"), (22, SHOP, "paid")):
                session.add(Order(id=number, user_id=2, plan_id=1, amount=99_000, status=status, reseller_id=shop))
                await session.flush()
                if status == "awaiting_approval":
                    session.add(Payment(id=number, order_id=number, user_id=2, amount=99_000, method="card",
                                        status="pending", receipt_file_id=f"photo-{number}"))
                else:
                    session.add(DeliveryFailure(order_id=number, reseller_id=shop, error="x"))
            session.add_all([Ticket(user_id=2, subject="س", status="open", reseller_id=shop) for shop in (None, SHOP, SHOP)])
            session.add(Ticket(user_id=2, subject="بسته", status="closed", reseller_id=None))
            await session.commit()

    async def counts(self, staff: dict) -> WorkCounts:
        async with self.sessions() as session:
            return await read_work_counts(session, staff)

    async def test_each_shop_counts_only_its_own_work(self) -> None:
        self.assertEqual(await self.counts(OWNER), WorkCounts(waiting=2, delivery=1, tickets=1))
        shop = shop_staff("orders", "payments", "tickets")
        self.assertEqual(await self.counts(shop), WorkCounts(waiting=1, delivery=1, tickets=2))

    async def test_work_a_person_may_not_handle_is_not_counted(self) -> None:
        self.assertEqual(await self.counts(shop_staff("orders")), WorkCounts(delivery=1))
        self.assertEqual(await self.counts(shop_staff("dashboard")), NO_WORK)
        self.assertEqual(await self.counts({**shop_staff("orders", "payments"), "bot_user_id": None}), NO_WORK)
        self.assertEqual(await self.counts({"role": "pg_staff", "permissions": []}), NO_WORK)

    async def waiting_titles(self, staff: dict) -> list[str]:
        """The finance rows of «منتظر شما» for this person."""
        async with self.sessions() as session:
            rows = inbox_entries(await build_inbox_context(session, None, staff))
        keys = {"ac:pending", "ac:delivery", "ac:cancellations", "ac:emergency"}
        return [row.title for row in rows if row.dismiss_key in keys]

    async def test_home_tells_all_the_work_the_finance_number_counts(self) -> None:
        async with self.sessions() as session:
            # Paid, but the customer never got the service and nothing recorded a failure.
            session.add(Order(id=14, user_id=2, plan_id=1, amount=99_000, status="paid", reseller_id=None))
            for number, shop in ((31, None), (32, None), (33, SHOP)):
                session.add(UserService(id=number, bot_user_id=2, pg_user_id=number, pg_username=f"s{number}", remark="", shop_id=shop))
            await session.flush()
            session.add_all([
                ServiceCancellation(service_id=31, user_id=2, reseller_id=None, reason="x", pg_user_id=31),
                ServiceEmergency(service_id=32, user_id=2, shop_id=None, gb=1, hours=2),
                ServiceEmergency(service_id=33, user_id=2, shop_id=SHOP, gb=1, hours=2),
            ])
            await session.commit()
        self.assertEqual(await self.counts(OWNER), WorkCounts(waiting=2, delivery=2, cancellations=1, emergency=1, tickets=1))
        self.assertEqual(await self.waiting_titles(OWNER),
                         ["۲ رسید در انتظار", "۲ تحویل ناموفق", "۱ درخواست لغو", "۱ سرویس اضطراری"])
        # A shop sees its own only, and a person without the access is not told about emergencies.
        shop = {**shop_staff("orders", "payments", "emergency_service"), "username": "a"}
        self.assertEqual(await self.waiting_titles(shop), ["۱ رسید در انتظار", "۱ تحویل ناموفق", "۱ سرویس اضطراری"])
        self.assertNotIn("۱ سرویس اضطراری", await self.waiting_titles(shop_staff("orders", "payments")))

    async def test_the_menu_the_tab_and_the_list_say_the_same_number(self) -> None:
        store_sidebar_counts(sidebar_cache_key(OWNER), 0, 0, work=WorkCounts(waiting=9))  # an out-of-date count
        page = (await self.call(OWNER_SESSION, "GET", "/finance?tab=waiting")).text
        self.assertIn("۲ رسید", page)
        tab = re.search(r'<nav class="section-tabs[^"]*" aria-label="مالی">.*?</nav>', page, re.S).group(0)
        self.assertEqual(re.findall(r'class="nav-count">([^<]+)<', tab), ["۳"])
        bar = page.split("data-bottom-dock>")[1].split("</nav>")[0]
        finance = re.search(r'<a href="/finance".*?</a>', bar, re.S).group(0)
        self.assertIn('<span class="sr-only">۳ کار منتظر</span>', finance)
        menu = re.search(r'class="row-actions filter-menu.*?</nav>', page, re.S).group(0)
        self.assertEqual(re.findall(r"<small>([^<]+)</small>", menu), ["۲", "۱"])
        tickets = (await self.call(OWNER_SESSION, "GET", "/tickets")).text
        strip = re.search(r'<nav class="section-tabs area-tabs[^"]*".*?</nav>', tickets, re.S).group(0)
        self.assertEqual(re.findall(r'class="nav-count">([^<]+)<', strip), ["۱"])


class SidebarCountCacheTests(RoutesHarness):
    def setUp(self) -> None:
        invalidate_sidebar_counts()
        self.addCleanup(invalidate_sidebar_counts)

    async def attach(self, method: str, path: str = "/finance") -> SimpleNamespace:
        request = SimpleNamespace(method=method, url=SimpleNamespace(path=path), state=SimpleNamespace())
        await panel_sidebar_counts.attach_sidebar_counts(None, request, OWNER)
        return request.state

    async def test_pages_share_one_count_until_a_decision_is_made(self) -> None:
        read = AsyncMock(return_value=WorkCounts(waiting=2))
        with patch.object(panel_sidebar_counts, "read_work_counts", read), \
                patch.object(panel_sidebar_counts, "sidebar_unread_count", AsyncMock(return_value=0)), \
                patch.object(panel_sidebar_counts, "sidebar_inbox_count", AsyncMock(return_value=0)):
            for path in ("/home", "/users", "/plans"):
                self.assertEqual((await self.attach("GET", path)).panel_work_counts.finance, 2)
            self.assertEqual(read.await_count, 1)
            await self.attach("POST", "/payments/11/approve")
            self.assertEqual(peek_work_counts(sidebar_cache_key(OWNER)), NO_WORK)
            await self.attach("GET")
            self.assertEqual(read.await_count, 2)

    async def test_a_menu_without_work_shows_no_number(self) -> None:
        page = await self.call(OWNER_SESSION, "GET", "/finance")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('class="nav-count"', page.text)

    async def test_a_failed_count_leaves_the_page_without_numbers(self) -> None:
        class Broken:
            async def rollback(self) -> None:
                return None

        request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/home"), state=SimpleNamespace())
        with patch.object(panel_sidebar_counts, "sidebar_unread_count", AsyncMock(side_effect=RuntimeError("db"))), \
                self.assertLogs(panel_sidebar_counts.logger, "WARNING"):
            await panel_sidebar_counts.attach_sidebar_counts(Broken(), request, OWNER)
        self.assertEqual(request.state.panel_work_counts, NO_WORK)
        self.assertFalse(request.state.panel_cancel_alert)
