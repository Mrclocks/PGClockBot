"""«همهٔ … مورد» on the home page and the header bell lead to one list, so they show one number."""

from __future__ import annotations

import re
import time
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Payment, Ticket
from app.services import panel_inbox
from app.services.inbox_dismissals import ALLOWED_ALERT_KEYS, alert_counts
from app.services.users import set_setting
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

ALL_ITEMS = re.compile(r"همهٔ\s*([۰-۹]+)\s*مورد")
FRESH_COUNT = re.compile(r'data-inbox-count="(\d+)"')
FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


class HomeWaitingBase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        panel_inbox._SIDEBAR_CACHE.clear()
        self.addCleanup(panel_inbox._SIDEBAR_CACHE.clear)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        # A new version is one more item under the bell, so an earlier check or GitHub itself must not decide the count.
        no_news = AsyncMock(return_value={"update_available": False, "checked": True})
        for patcher in (patch("app.api.home_pages.SessionLocal", self.sessions),
                        patch("app.services.updates.check_github_update", no_news)):
            patcher.start()
            self.addCleanup(patcher.stop)


class HomeWaitingCountTests(HomeWaitingBase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sessions() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="u1"))
            await session.flush()
            session.add(Payment(user_id=1, amount=1000, method="card", status="pending", receipt_file_id="AgAC1",
                                is_wallet_topup=True))
            session.add_all(Ticket(user_id=1, subject=f"t{n}", status="open") for n in range(3))
            await session.commit()

    async def test_the_home_page_counts_what_the_bell_counts(self) -> None:
        home = (await self.call(OWNER_SESSION, "GET", "/home/body")).text
        bell = (await self.call(OWNER_SESSION, "GET", "/inbox/panel")).text
        shown = [int(n.translate(FA)) for n in ALL_ITEMS.findall(home)]
        fresh = [int(n) for n in FRESH_COUNT.findall(bell)]
        self.assertEqual(len(fresh), 1)
        self.assertGreater(fresh[0], 1)
        self.assertEqual(shown, fresh)
        self.assertEqual([int(n) for n in FRESH_COUNT.findall(home)], fresh)

    async def test_an_old_cached_count_is_not_shown_beside_the_fresh_items(self) -> None:
        panel_inbox._SIDEBAR_CACHE[panel_inbox._cache_key({"role": "admin"})] = (time.monotonic(), 1)
        home = (await self.call(OWNER_SESSION, "GET", "/home/body")).text
        self.assertGreater(int(FRESH_COUNT.findall(home)[0]), 1)


class HomeWaitingItemsTests(HomeWaitingBase):
    """The card and the bell are one list: what the bell counts can be handled from the card."""

    async def titles(self) -> tuple[list[str], str]:
        page = (await self.call(OWNER_SESSION, "GET", "/home/body")).text
        return re.findall(r'data-work-row>.*?<span class="hub-label">(.*?)</span>', page, re.S), page

    async def set_reminder(self, value: str) -> None:
        async with self.sessions() as session:
            await set_setting(session, "user_alert_low_enabled", value)
            await session.commit()

    async def test_a_switched_off_reminder_is_a_card_and_not_an_empty_list(self) -> None:
        await self.set_reminder("0")
        titles, page = await self.titles()
        self.assertEqual(titles, ["یادآوری تمام شدن سرویس خاموش است"])
        self.assertEqual(FRESH_COUNT.findall(page), ["1"])
        self.assertNotIn("کاری منتظر شما نیست", page)

    async def test_customers_who_wait_come_before_the_shops_own_reminders(self) -> None:
        await self.set_reminder("0")
        async with self.sessions() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="u1"))
            await session.flush()
            session.add(Ticket(user_id=1, subject="t", status="open"))
            await session.commit()
        titles, _ = await self.titles()
        self.assertGreater(len(titles), 1)
        self.assertEqual(titles[-1], "یادآوری تمام شدن سرویس خاموش است")

    async def test_hiding_it_empties_both(self) -> None:
        await self.set_reminder("0")
        done = await self.call(OWNER_SESSION, "POST", "/inbox/dismiss",
                               data={"alert_key": "customer_alerts_off", "mode": "forever", "return_to": "/home"})
        self.assertEqual(done.status_code, 303)
        titles, page = await self.titles()
        self.assertEqual((titles, FRESH_COUNT.findall(page)), ([], ["0"]))
        self.assertIn('<span class="hub-label">کاری منتظر شما نیست</span>', page)

    async def test_a_new_version_alone_is_named_by_the_bar_and_not_denied_by_the_card(self) -> None:
        await self.set_reminder("1")
        news = {"update_available": True, "remote_version": "9.9.9", "version": "0.4.0", "checked": True}
        with patch("app.services.updates.check_github_update", AsyncMock(return_value=news)):
            titles, page = await self.titles()
        self.assertEqual((titles, FRESH_COUNT.findall(page)), ([], ["1"]))
        self.assertIn("جز نسخهٔ تازه کاری منتظر شما نیست", page)

    async def test_services_without_a_shop_can_be_hidden_like_the_other_items(self) -> None:
        self.assertIn("ac:shop_review", ALLOWED_ALERT_KEYS)
        self.assertEqual(alert_counts({"action_center": {"shop_review": 4}})["ac:shop_review"], 4)
