"""Lucky wheel prize positions: 1..N in a menu, a taken position swaps, each shop renumbers only its own."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.db.models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base
from app.db.models import LuckyWheelPrize
from app.services.lucky_wheel_positions import (
    parse_position,
    position_options,
    swapped_order,
    wheel_positions,
)
from app.services.users import clear_settings_cache
from tests.postgres_support import add_shop_users, scoped_async_engine
from tests.test_reward_forms_ui import _env, _form_of, _named, _request, _tree

SHOP, OTHER_SHOP = 81, 82


def prize(pid: int, sort_order: int, *, label: str = "", archived: bool = False) -> SimpleNamespace:
    return SimpleNamespace(id=pid, sort_order=sort_order, label=label or f"بخش {pid}", archived=archived)


class PositionRulesTests(unittest.TestCase):
    def test_old_sort_numbers_and_ties_become_positions_one_to_n(self) -> None:
        prizes = [prize(1, 200), prize(2, 100), prize(3, 100), prize(4, 50, archived=True)]
        self.assertEqual(wheel_positions(prizes), {2: 1, 3: 2, 1: 3})

    def test_a_taken_position_swaps_the_two_prizes(self) -> None:
        self.assertEqual(swapped_order([10, 20, 30, 40], 40, 2), [10, 40, 30, 20])
        self.assertEqual(swapped_order([10, 20, 30], 20, 2), [10, 20, 30])

    def test_a_new_prize_is_offered_one_free_position_at_the_end(self) -> None:
        prizes = [prize(1, 1, label="۱۰ گیگ"), prize(2, 2, label="پوچ")]
        existing = position_options(prizes, for_new=False)
        new = position_options(prizes, for_new=True)
        self.assertEqual([o.value for o in existing], [1, 2])
        self.assertEqual([o.value for o in new], [1, 2, 3])
        self.assertIn("۱۰ گیگ", existing[0].label)
        self.assertIn("آخر", new[-1].label)

    def test_positions_outside_the_wheel_are_refused(self) -> None:
        self.assertIsNone(parse_position("", count=3))
        self.assertEqual(parse_position("۲", count=3), 2)
        for bad in ("0", "4", "-1", "1.5", "abc", "True"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_position(bad, count=3)


def _route(app: FastAPI, path: str):
    return next(r for r in app.routes if getattr(r, "path", None) == path and "POST" in (r.methods or set()))


class PositionRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.api.loyalty_pages import register_loyalty_pages

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        clear_settings_cache()
        app = FastAPI()
        register_loyalty_pages(app, render=lambda *a, **k: None, require_perm=lambda _p: (lambda: None),
                               require_admin=lambda: None, get_db=lambda: None)
        self.create = _route(app, "/loyalty/wheel/prizes/create").endpoint
        self.save = _route(app, "/loyalty/wheel/prizes/{prize_id}/save").endpoint
        self.staff = {"role": "reseller", "bot_user_id": SHOP, "username": "shop81"}

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def seed(self, session, shop: int, sort_orders: list[int]) -> list[LuckyWheelPrize]:
        rows = [LuckyWheelPrize(reseller_id=shop, label=f"{shop}-{n}", prize_type="points", prize_value=5,
                                weight=10, sort_order=n) for n in sort_orders]
        session.add_all(rows)
        await session.commit()
        return rows

    async def order(self, session, shop: int) -> list[tuple[str, int]]:
        rows = await session.execute(
            select(LuckyWheelPrize.label, LuckyWheelPrize.sort_order)
            .where(LuckyWheelPrize.reseller_id == shop, LuckyWheelPrize.archived.isnot(True))
            .order_by(LuckyWheelPrize.sort_order, LuckyWheelPrize.id)
            .execution_options(populate_existing=True)
        )
        return [tuple(r) for r in rows.all()]

    def save_fields(self, row: LuckyWheelPrize, position: str) -> dict:
        return dict(prize_id=row.id, staff=self.staff, label=row.label, prize_value=5, weight=10, position=position,
                    enabled="1", max_wins_global="", max_wins_per_user="", min_purchase_toman=0,
                    max_discount_toman="", expires_days="")

    def create_fields(self, position: str) -> dict:
        return dict(staff=self.staff, label="تازه", prize_type="points", prize_value=3, weight=10, position=position,
                    min_purchase_toman=0, max_discount_toman="", expires_days="", gift_plan_id="")

    async def test_moving_a_prize_to_a_taken_position_swaps_and_renumbers(self) -> None:
        async with self.Session() as session:
            await self.seed(session, SHOP, [100, 200, 300])
            third = (await session.scalars(select(LuckyWheelPrize).where(LuckyWheelPrize.label == f"{SHOP}-300"))).one()
            response = await self.save(session=session, **self.save_fields(third, "1"))
            self.assertNotIn("err=", response.headers["location"])
            self.assertEqual(await self.order(session, SHOP),
                             [(f"{SHOP}-300", 1), (f"{SHOP}-200", 2), (f"{SHOP}-100", 3)])

    async def test_an_empty_position_keeps_the_prize_in_place(self) -> None:
        async with self.Session() as session:
            first, _second = await self.seed(session, SHOP, [5, 9])
            await self.save(session=session, **self.save_fields(first, ""))
            self.assertEqual(await self.order(session, SHOP), [(f"{SHOP}-5", 1), (f"{SHOP}-9", 2)])

    async def test_a_new_prize_goes_last_by_default_or_swaps_into_a_taken_position(self) -> None:
        async with self.Session() as session:
            await self.seed(session, SHOP, [100, 200])
            await self.create(session=session, **self.create_fields(""))
            self.assertEqual([label for label, _ in await self.order(session, SHOP)],
                             [f"{SHOP}-100", f"{SHOP}-200", "تازه"])
            await self.create(session=session, **self.create_fields("1"))
            self.assertEqual(await self.order(session, SHOP),
                             [("تازه", 1), (f"{SHOP}-200", 2), ("تازه", 3), (f"{SHOP}-100", 4)])

    async def test_an_out_of_range_position_is_refused_and_changes_nothing(self) -> None:
        async with self.Session() as session:
            first, _second = await self.seed(session, SHOP, [1, 2])
            before = await self.order(session, SHOP)
            response = await self.save(session=session, **self.save_fields(first, "3"))
            self.assertIn("err=", response.headers["location"])
            self.assertEqual(await self.order(session, SHOP), before)
            response = await self.create(session=session, **self.create_fields("9"))
            self.assertIn("err=", response.headers["location"])
            self.assertEqual(await self.order(session, SHOP), before)

    async def test_another_shops_prizes_are_neither_moved_nor_counted(self) -> None:
        async with self.Session() as session:
            own = await self.seed(session, SHOP, [1, 2])
            other = await self.seed(session, OTHER_SHOP, [100, 200, 300])
            other_before = await self.order(session, OTHER_SHOP)
            response = await self.save(session=session, **self.save_fields(own[1], "1"))
            self.assertNotIn("err=", response.headers["location"])
            self.assertEqual(await self.order(session, OTHER_SHOP), other_before)
            response = await self.save(session=session, **self.save_fields(other[2], "1"))
            self.assertIn("err=", response.headers["location"])
            self.assertEqual(await self.order(session, OTHER_SHOP), other_before)

    async def test_a_removed_prize_holds_no_position(self) -> None:
        async with self.Session() as session:
            rows = await self.seed(session, SHOP, [1, 2, 3])
            rows[0].archived = True
            await session.commit()
            last = self.save_fields(rows[2], "3")
            response = await self.save(session=session, **last)
            self.assertIn("err=", response.headers["location"])
            await self.save(session=session, **{**last, "position": "1"})
            self.assertEqual(await self.order(session, SHOP), [(f"{SHOP}-3", 1), (f"{SHOP}-2", 2)])


class PrizeListTemplateTests(unittest.TestCase):
    def render(self, prizes: list[SimpleNamespace]):
        html = _env().get_template("_loyalty_wheel_panel.html").render(
            request=_request("/loyalty"), wheel_prizes=prizes, wheel_spins=[], gift_plans=[], csrf_token="t",
            wheel_prize_type_labels={"traffic_gb": "ترافیک (گیگ)", "none": "بدون جایزه"},
            wheel_positions=wheel_positions(prizes),
            wheel_position_options=position_options(prizes, for_new=False),
            wheel_new_position_options=position_options(prizes, for_new=True),
            wheel_chances={7: "۷۵٪"},
        )
        return html, _tree(html)

    def prizes(self) -> list[SimpleNamespace]:
        common = dict(enabled=True, archived=False, win_count=3, max_wins_global=None, max_wins_per_user=None,
                      min_purchase_toman=0, max_discount_toman=None, expires_days=None)
        return [
            SimpleNamespace(id=7, label="۱۰ گیگ", prize_type="traffic_gb", prize_value=10, weight=30, sort_order=2,
                            **common),
            SimpleNamespace(id=8, label="پوچ", prize_type="none", prize_value=0, weight=10, sort_order=1, **common),
        ]

    def test_each_prize_is_one_row_with_a_caption_and_an_edit_control(self) -> None:
        html, _tree = self.render(self.prizes())
        for prize_id in (7, 8):
            self.assertEqual(html.count(f'data-modal-open="wheel-prize-{prize_id}"'), 1)
            self.assertEqual(html.count(f'id="wheel-prize-{prize_id}"'), 1)
        self.assertIn("ترافیک (گیگ) · ۱۰ گیگابایت · وزن ۳۰ · برد ۳", html)
        self.assertIn("شانس ۷۵٪", html)

    def test_the_position_menu_offers_one_to_n_and_selects_the_current_one(self) -> None:
        _html, tree = self.render(self.prizes())
        form = _form_of(tree, "/loyalty/wheel/prizes/7/save")
        [menu] = _named(form, "position")
        self.assertEqual(menu.tag, "select")
        options = [c for c in menu.children if c.tag == "option"]
        self.assertEqual([o.attrs.get("value") for o in options], ["1", "2"])
        self.assertEqual([o.attrs.get("value") for o in options if "selected" in o.attrs], ["2"])
        new_form = _form_of(tree, "/loyalty/wheel/prizes/create")
        [new_menu] = _named(new_form, "position")
        new_options = [c for c in new_menu.children if c.tag == "option"]
        self.assertEqual([o.attrs.get("value") for o in new_options if "selected" in o.attrs], ["3"])
        self.assertEqual(_named(new_form, "sort_order"), [])


if __name__ == "__main__":
    unittest.main()
