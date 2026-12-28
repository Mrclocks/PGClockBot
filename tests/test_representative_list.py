"""«نمایندگان» shows one page; search, filters and order cover every representative, and each family only its own."""

from __future__ import annotations

import html
import re
from unittest.mock import AsyncMock, patch

from sqlalchemy import update

from app.db.models import BotUser, ResellerPlan
from app.services import representative_desk as desk
from app.services.representative_list import ListFilter, parse_filter, representative_page
from app.services.volume_allocation import gated_allocations, list_oversold_shop_ids
from tests.postgres_support import PostgresTestCase
from tests.representative_family import add_member
from tests.test_sub_representative_pages import PagesCase

ROW_LINK = re.compile(r'data-bulk-ops="grant_miniapp')


class ServiceTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            self.members = [await add_member(session, f"rep{n}", gb=10) for n in range(5)]
            self.child = await add_member(session, "kid", parent_id=self.members[0].principal_id, gb=1)
            for member, name in zip(self.members, ("ه", "ب", "ج", "د", "ا"), strict=True):
                await session.execute(update(BotUser).where(BotUser.id == member.shop_id).values(full_name=name))
            await session.execute(update(BotUser).where(BotUser.id == self.members[1].shop_id).values(color_tag="red"))
            await session.execute(update(BotUser).where(BotUser.id == self.members[2].shop_id).values(color_tag="violet"))
            await session.commit()

    async def names(self, *, figures: dict | None = None, oversold: tuple[int, ...] = (), size: int = 50, **wanted: object):
        async with self.Session() as session:
            page = await representative_page(
                session, ListFilter(**wanted), figures=figures or {}, oversold=oversold, size=size
            )
        return [profile.pg_admin_username for _user, profile in page.rows], page

    async def test_pages_cover_everyone_once_and_a_page_past_the_end_is_the_last(self) -> None:
        seen = [name for number in (1, 2, 3) for name in (await self.names(size=2, page=number))[0]]
        self.assertEqual(seen, ["kid", "rep4", "rep3", "rep2", "rep1", "rep0"])
        names, page = await self.names(size=4, page=99)
        self.assertEqual((names, page.page, page.pages, page.total, page.has_next), (["rep1", "rep0"], 2, 2, 6, False))

    async def test_a_live_order_covers_every_page_and_unknown_admins_come_last(self) -> None:
        figures = {"rep0": (9, 1), "rep3": (50, 2), "kid": (0, 70)}
        self.assertEqual((await self.names(figures=figures, sort="u", size=3))[0], ["rep3", "rep0", "kid"])
        self.assertEqual((await self.names(figures=figures, sort="t", size=2))[0], ["kid", "rep3"])
        self.assertEqual((await self.names(figures=figures, sort="u", size=3, page=2))[0], ["rep4", "rep2", "rep1"])

    async def test_without_live_numbers_the_newest_come_first_and_the_page_says_so(self) -> None:
        names, page = await self.names(sort="u")
        self.assertEqual((names[0], page.sort), ("kid", "n"))

    async def test_name_order_search_and_filters(self) -> None:
        self.assertEqual((await self.names(sort="a", level="1"))[0], ["rep4", "rep1", "rep2", "rep3", "rep0"])
        self.assertEqual((await self.names(level="2"))[0], ["kid"])
        self.assertEqual((await self.names(search="@REP3"))[0], ["rep3"])
        self.assertEqual((await self.names(color="red"))[0], ["rep1"])
        self.assertIn("rep2", (await self.names(color="green"))[0])
        self.assertEqual((await self.names(search="%"))[0], [])
        shop = self.members[2].shop_id
        self.assertEqual((await self.names(state="oversold", oversold=(shop,)))[0], ["rep2"])
        self.assertEqual((await self.names(state="oversold"))[0], [])

    def test_unknown_address_values_are_ignored(self) -> None:
        hostile = {"sort": "x'--", "level": "9", "state": "all", "color": "<b>", "page": "-4", "q": " a "}
        self.assertEqual(parse_filter(hostile), ListFilter(search="a"))

    async def test_every_gated_shop_is_checked_whatever_the_batch(self) -> None:
        counted = AsyncMock(side_effect=lambda _session, ids: {shop: 10**15 for shop in ids})
        with patch("app.services.volume_allocation.committed_by_shop", counted):
            async with self.Session() as session:
                rows = await gated_allocations(session, batch=2)
                oversold = await list_oversold_shop_ids(session)
        self.assertEqual({row[0] for row in rows}, {m.shop_id for m in (*self.members, self.child)})
        self.assertEqual(len(rows), 6)
        self.assertEqual(len(oversold), 6)


class OwnerPageTests(PagesCase):
    async def page(self, address: str = "/resellers") -> str:
        with patch("app.api.representative_list_page.get_pg", return_value=self.panel):
            response = await self.call(None, "GET", address)
        self.assertEqual(response.status_code, 200)
        return response.text

    async def test_the_pager_and_filters_keep_each_other(self) -> None:
        with patch(
            "app.api.representative_list_page.representative_page",
            lambda session, wanted, **kw: representative_page(session, wanted, **kw, size=2),
        ):
            text = html.unescape(await self.page("/resellers?sort=a&page=2"))
        self.assertEqual(len(ROW_LINK.findall(text)), 2)
        self.assertIn('href="/resellers?sort=a&page=1"', text)
        self.assertIn('href="/resellers?level=2&sort=a"', text)
        self.assertIn('<input type="hidden" name="sort" value="a"', text)
        self.assertIn("صفحه ۲ از ۲", text)

    async def test_a_hostile_search_is_shown_as_text(self) -> None:
        text = await self.page("/resellers?q=%22%3E%3Cscript%3Ex%3C/script%3E")
        self.assertNotIn("<script>x</script>", text)

    async def test_the_plans_to_sell_are_offered(self) -> None:
        async with self.Session() as session:
            session.add(ResellerPlan(name="بستهٔ طلایی", price=1, duration_days=30, is_active=True))
            await session.commit()
        self.assertIn("بستهٔ طلایی", await self.page())

    async def test_shops_over_their_volume_are_named_and_the_rest_are_one_tap_away(self) -> None:
        shops = [self.parent.shop_id, self.stranger.shop_id]
        with patch("app.api.representative_list_page.list_oversold_shop_ids", AsyncMock(return_value=shops)), patch(
            "app.api.representative_list_page.OVERSOLD_NAMED", 1
        ):
            whole, narrowed = await self.page(), await self.page("/resellers?state=oversold")
        self.assertIn('href="/resellers?state=oversold">دیدن همه', whole)
        self.assertEqual(len(ROW_LINK.findall(narrowed)), 2)
        self.assertNotIn("دیدن همه", narrowed)


class OwnChildrenTests(PagesCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            for number in range(3):
                await add_member(session, f"kid{number}", parent_id=self.parent.principal_id, gb=100 - number)
            await session.commit()

    async def listed(self, **asked: object) -> tuple[list[str], dict]:
        async with self.Session() as session:
            page = await desk.children_page(session, await self.staff(self.parent), **asked)
        return [card.username for card in page.cards], page.pager

    async def test_pages_order_and_search_cover_all_own_children_and_nobody_elses(self) -> None:
        self.assertEqual((await self.listed(size=3))[0], ["kid2", "kid1", "kid0"])
        names, pager = await self.listed(size=3, page=2)
        self.assertEqual((names, pager["total"], pager["pages"]), (["sub"], 4, 2))
        self.assertEqual((await self.listed(sort="g", size=2))[0], ["kid0", "kid1"])
        self.assertEqual((await self.listed(sort="a"))[0], ["kid0", "kid1", "kid2", "sub"])
        self.assertEqual((await self.listed(search="KID1"))[0], ["kid1"])
        self.assertEqual((await self.listed(search="foreign"))[0], [])

    async def test_the_page_shows_the_total_and_the_way_on(self) -> None:
        text = (await self.call(self.parent, "GET", "/resellers?q=kid&sort=a")).text
        self.assertIn("۳ زیرمجموعه", text)
        self.assertIn('aria-sort="ascending"', text)
