"""The second line of a list row on a phone: what the shop compares by is whole, and a title stays one line."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Plan, Ticket, TicketCategory, UserService
from tests.test_real_page_measures_browser_e2e import _measure
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

LONG_PLAN = "پلن ویژهٔ سه‌ماههٔ خانوادگی با حجم زیاد"
# For every row: the texts of line two that are not whole inside the row, and pieces that lie over each other.
LINES = """() => [...document.querySelectorAll('.table-list-sm > tbody > tr')].map((row) => {
  const seen = (el) => el.checkVisibility() && el.getBoundingClientRect().width > 0;
  const title = row.querySelector('.li-title'), sub = row.querySelector('.li-sub'), side = row.querySelector('.li-badge');
  if (!sub) return null;
  const box = row.getBoundingClientRect(), edge = sub.getBoundingClientRect(), name = title.getBoundingClientRect();
  const pieces = [...sub.querySelectorAll('span, bdi')].filter((el) => seen(el) && !el.children.length);
  const cut = pieces.filter((el) => { const r = el.getBoundingClientRect();
    return !el.closest('.li-cut') && (r.left < edge.left - 1 || r.right > edge.right + 1 || r.bottom > box.bottom + 1); });
  return { text: sub.innerText.replace(/\\s+/g, ' ').trim(), cut: cut.map((el) => el.innerText),
           title: Math.round(name.height), state: side && seen(side) ? side.innerText.trim() : '', under: edge.top >= name.bottom, side: !side || side.getBoundingClientRect().left >= box.left };
}).filter(Boolean)"""


class ListLineTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        now = datetime.now(timezone.utc)
        async with async_sessionmaker(self.engine)() as session:
            # A plan with no template and no groups has no source in the panel: «منبع ناقص».
            session.add(Plan(id=1, name=LONG_PLAN, price=12_850_000, data_limit_gb=30, duration_days=90))
            session.add(BotUser(id=2, telegram_id=7000000002, referral_code="a", full_name="سارا", is_demo=True))
            session.add(TicketCategory(id=1, title="پشتیبانی فنی و اتصال"))
            await session.flush()
            session.add(UserService(bot_user_id=2, plan_id=1, pg_username="s2", quota_synced_at=now,
                                    quota_data_limit_bytes=30 * 1024**3, quota_expire_at=now + timedelta(days=2)))
            session.add(Ticket(user_id=2, subject="سرعت شب‌ها کم می‌شود و گاهی کامل قطع است", status="open", category_id=1))
            await session.commit()

    async def rows(self, path: str, width: int) -> list[dict]:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)
        return (await asyncio.to_thread(_measure, {path: response.text}, {path: LINES}, width))[path]

    async def test_volume_and_duration_of_a_plan_stay_beside_its_warning(self) -> None:
        for width in (320, 390):
            with self.subTest(width=width):
                row = next(row for row in await self.rows("/plans", width) if "۹۰ روز" in row["text"])
                self.assertEqual((row["text"], row["state"]), ("۳۰ گیگ · ۹۰ روز", "منبع ناقص"))
                self.assertEqual((row["cut"], row["title"], row["under"]), ([], 22, True))

    async def test_the_volume_of_a_service_is_whole_whatever_its_plan_is_called(self) -> None:
        for width in (320, 390):
            with self.subTest(width=width):
                row = next(row for row in await self.rows("/users", width) if "۳۰ گیگ" in row["text"])
                self.assertNotIn(LONG_PLAN, row["text"], "the plan's name is on the card")
                self.assertEqual((row["cut"], row["under"]), ([], True))

    async def test_a_ticket_says_who_and_what_in_two_lines(self) -> None:
        for width in (320, 390):
            with self.subTest(width=width):
                [row] = await self.rows("/tickets", width)
                self.assertEqual((row["title"], row["under"]), (22, True))
                self.assertEqual((row["text"], row["state"]), ("سرعت شب‌ها کم می‌شود و گاهی کامل قطع است", "باز"))
