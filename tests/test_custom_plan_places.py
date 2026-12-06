"""A shop's custom plan lives in one place (main menu or a category); moving it takes its sold services along."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.category_sales_pages import register_category_sales_pages
from app.api.custom_plan_pages import register_custom_plan_pages
from app.db.models import (
    Base,
    BotUser,
    Order,
    Plan,
    PlanCategory,
    PlanCategorySales,
    ResellerSetting,
    UserService,
)
from app.services.custom_plan_places import (
    PLACE_NOT_FOUND,
    PLACE_TAKEN,
    custom_plan_board,
    parse_custom_plan_form,
    remove_custom_plan,
    save_custom_plan,
)
from app.services.plan_category_board import build_plan_board
from app.services.users import _SETTINGS_CACHE, get_all_settings
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 42
OTHER_SHOP = 77
PAGE = "app.api.custom_plan_pages"
VALID = {
    "custom_plan_price_per_gb": "900",
    "custom_plan_price_per_day": "40",
    "custom_plan_min_gb": "2",
    "custom_plan_max_gb": "80",
    "custom_plan_min_days": "3",
    "custom_plan_max_days": "60",
    "mode": "custom",
}


def _form(**extra: str) -> dict[str, str]:
    return {**VALID, **extra}


def _data(place: str = "shop", **extra: str):
    return parse_custom_plan_form(_form(place=place, **extra), group_ids=[5])


class _ShopCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        _SETTINGS_CACHE.clear()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        rows: list[object] = [
            BotUser(id=SHOP, telegram_id=9042, referral_code="s42", role="reseller"),
            BotUser(id=OTHER_SHOP, telegram_id=9077, referral_code="s77", role="reseller"),
            BotUser(id=1, telegram_id=9001, referral_code="buyer", reseller_id=SHOP),
            PlanCategory(id=1, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=2, name="ویژه", audience="users", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=3, name="خاموش", audience="users", owner_reseller_id=SHOP, is_active=False),
            PlanCategory(id=4, name="همکار", audience="resellers", owner_reseller_id=SHOP, is_active=True),
            PlanCategory(id=5, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
            PlanCategorySales(category_id=5, custom_enabled=True, custom_template_id=8),
            ResellerSetting(reseller_user_id=SHOP, key="custom_plan_enabled", value="1"),
            ResellerSetting(reseller_user_id=SHOP, key="custom_plan_group_ids", value="5"),
            # A fixed plan, and the per-order plans of custom orders sold by each shop's main menu.
            Plan(id=10, name="ثابت", price=1, duration_days=30, data_limit_gb=10, owner_reseller_id=SHOP, is_active=True),
        ]
        for plan_id, owner in ((11, SHOP), (12, OTHER_SHOP)):
            rows += [
                Plan(id=plan_id, name="پلن دلخواه", price=1, duration_days=1, data_limit_gb=1,
                     owner_reseller_id=owner, is_active=False),
                Order(id=plan_id, user_id=1, plan_id=plan_id, reseller_id=owner, amount=1, status="paid", note="custom"),
                UserService(bot_user_id=1, plan_id=plan_id, pg_username=f"svc{plan_id}"),
            ]
        async with self.Session() as session:
            await add_rows(session, rows)
            await session.commit()

    async def asyncTearDown(self) -> None:
        _SETTINGS_CACHE.clear()
        await self.engine.dispose()

    async def _ui(self, session) -> dict:
        return await get_all_settings(session, reseller_id=SHOP)

    async def _row(self, category_id: int) -> PlanCategorySales | None:
        async with self.Session() as session:
            return await session.get(PlanCategorySales, category_id)

    async def _plan_categories(self) -> dict[int, int | None]:
        async with self.Session() as session:
            return dict((await session.execute(select(Plan.id, Plan.category_id))).all())

    async def _shop_setting(self, key: str) -> str | None:
        async with self.Session() as session:
            return await session.scalar(select(ResellerSetting.value).where(
                ResellerSetting.reseller_user_id == SHOP, ResellerSetting.key == key))


class CustomPlanPlaceTests(_ShopCase):
    async def test_moving_the_main_menu_plan_into_a_category_takes_its_sold_services(self) -> None:
        async with self.Session() as session:
            result = await save_custom_plan(session, await self._ui(session), _data("1", custom_position="top"),
                                            shop_id=SHOP, source=None)
        self.assertEqual((result.moved, result.moved_services), (True, 1))
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "0")
        row = await self._row(1)
        self.assertEqual((row.custom_enabled, row.custom_position, row.custom_price_per_gb), (True, "top", 900))
        self.assertEqual((row.custom_min_gb, row.custom_max_days, row.custom_group_ids), (2, 60, "5"))
        # Only this shop's custom services move; the fixed plan and the other shop's stay.
        self.assertEqual(await self._plan_categories(), {10: None, 11: 1, 12: None})

    async def test_moving_between_categories_and_back_to_the_main_menu(self) -> None:
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("1"), shop_id=SHOP, source=None)
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("2"), shop_id=SHOP, source=1)
        self.assertFalse((await self._row(1)).custom_enabled)
        self.assertTrue((await self._row(2)).custom_enabled)
        self.assertEqual((await self._plan_categories())[11], 2)
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("shop"), shop_id=SHOP, source=2)
        self.assertFalse((await self._row(2)).custom_enabled)
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "1")
        self.assertEqual(await self._shop_setting("custom_plan_price_per_gb"), "900")
        self.assertIsNone((await self._plan_categories())[11])

    async def test_editing_in_place_keeps_the_sold_services_where_they_are(self) -> None:
        async with self.Session() as session:
            result = await save_custom_plan(session, await self._ui(session), _data("shop"), shop_id=SHOP, source=None)
        self.assertFalse(result.moved)
        self.assertEqual(await self._shop_setting("custom_plan_min_days"), "3")
        self.assertEqual(await self._plan_categories(), {10: None, 11: None, 12: None})

    async def test_a_place_that_already_sells_one_is_refused(self) -> None:
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, PLACE_TAKEN):
                await save_custom_plan(session, await self._ui(session), _data("shop"), shop_id=SHOP)
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("1"), shop_id=SHOP)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, PLACE_TAKEN):
                await save_custom_plan(session, await self._ui(session), _data("1"), shop_id=SHOP, source=None)
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "1")

    async def test_another_shops_off_or_reseller_category_is_refused(self) -> None:
        for place in ("5", "3", "4", "999"):
            async with self.Session() as session:
                with self.subTest(place=place), self.assertRaisesRegex(ValueError, PLACE_NOT_FOUND):
                    await save_custom_plan(session, await self._ui(session), _data(place), shop_id=SHOP)
        async with self.Session() as session:
            with self.assertRaisesRegex(ValueError, PLACE_NOT_FOUND):
                await save_custom_plan(session, await self._ui(session), _data("1"), shop_id=SHOP, source=5)
        self.assertTrue((await self._row(5)).custom_enabled)
        self.assertIsNone(await self._row(1))

    async def test_remove_stops_selling_and_keeps_the_terms(self) -> None:
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("2"), shop_id=SHOP)
        async with self.Session() as session:
            await remove_custom_plan(session, await self._ui(session), shop_id=SHOP, category_id=2)
            await remove_custom_plan(session, await self._ui(session), shop_id=SHOP, category_id=None)
            with self.assertRaisesRegex(ValueError, PLACE_NOT_FOUND):
                await remove_custom_plan(session, {}, shop_id=SHOP, category_id=5)
        row = await self._row(2)
        self.assertEqual((row.custom_enabled, row.custom_price_per_gb), (False, 900))
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "0")
        self.assertTrue((await self._row(5)).custom_enabled)

    async def test_board_lists_own_users_categories_and_reads_old_rows_through_the_shop(self) -> None:
        async with self.Session() as session:
            session.add(PlanCategorySales(category_id=1, custom_enabled=True, custom_position="top", custom_max_gb=7))
            await session.commit()
            categories = list((await session.scalars(select(PlanCategory))).all())
            board = await custom_plan_board(session, await self._ui(session), shop_id=SHOP, categories=categories)
        self.assertEqual(sorted(board.by_category), [1, 2, 3])
        view = board.by_category[1]
        self.assertEqual((view.enabled, view.position, view.terms.max_gb), (True, "top", 7))
        self.assertEqual(view.link.group_ids, "5")
        self.assertEqual(board.taken_places(), {"shop", "1"})
        self.assertEqual(board.enabled_category_ids(), {1})

    async def test_plan_list_puts_the_custom_plan_in_its_category(self) -> None:
        async with self.Session() as session:
            await save_custom_plan(session, await self._ui(session), _data("2"), shop_id=SHOP)
            categories = list((await session.scalars(select(PlanCategory))).all())
            board = await custom_plan_board(session, await self._ui(session), shop_id=SHOP, categories=categories)
            fixed = [await session.get(Plan, 10)]
        plans_board = build_plan_board(fixed, categories, custom=board.by_category)
        groups = {g.category.id: g for g in plans_board.groups}
        self.assertIsNone(groups[1].custom)
        self.assertIsNotNone(groups[2].custom)
        # «ویژه» has no fixed plan but sells a custom plan, so the bot shows it.
        self.assertTrue(groups[2].in_bot)
        self.assertFalse(groups[1].in_bot)


class CustomPlanFormTests(unittest.TestCase):
    def test_valid_form_is_parsed(self) -> None:
        data = parse_custom_plan_form(_form(place="3", custom_position="top"), group_ids=[4, 2, 4])
        self.assertEqual((data.category_id, data.position, data.group_ids), (3, "top", [2, 4]))
        self.assertEqual((data.terms.price_per_gb, data.terms.max_days), (900, 60))
        template = parse_custom_plan_form(_form(mode="template", custom_plan_template_id="9"), group_ids=[1])
        self.assertEqual((template.category_id, template.template_id, template.group_ids), (None, 9, []))

    def test_hostile_missing_and_out_of_range_values_are_refused(self) -> None:
        for change in (
            {"custom_plan_price_per_gb": "-1"},
            {"custom_plan_price_per_gb": "nan"},
            {"custom_plan_max_gb": "1e9"},
            {"custom_plan_min_days": "abc"},
            {"custom_plan_min_days": ""},
            {"custom_plan_min_gb": "50", "custom_plan_max_gb": "5"},
            {"custom_plan_min_days": "9", "custom_plan_max_days": "2"},
            {"custom_position": "left"},
            {"place": "1; drop"},
            {"place": "-1"},
            {"mode": "template"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_custom_plan_form(_form(**change), group_ids=[1])
        with self.assertRaises(ValueError):
            parse_custom_plan_form(_form(), group_ids=[])

    def test_a_template_only_role_must_choose_a_template(self) -> None:
        with self.assertRaises(ValueError):
            parse_custom_plan_form(_form(), group_ids=[1], template_only=True)


class CustomPlanRouteTests(_ShopCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.staff = {"role": "reseller", "bot_user_id": SHOP}
        self.rendered: list[tuple[str, dict]] = []

        async def get_db():
            async with self.Session() as session:
                yield session

        def render(_request, template: str, ctx: dict) -> HTMLResponse:
            self.rendered.append((template, ctx))
            return HTMLResponse("ok")

        app = FastAPI()
        require = lambda _key: (lambda: self.staff)  # noqa: E731 - test stand-in for the permission dependency
        register_custom_plan_pages(app, render=render, require_perm=require, get_db=get_db)
        register_category_sales_pages(app, require_perm=require, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        for target, value in (
            ("load_pg_plan_options", AsyncMock(return_value=([], [{"id": 5, "name": "g"}], None))),
            ("assert_custom_plan_range_within_limits", AsyncMock()),
            ("plan_groups_denial", lambda *_a: None),
            ("plan_template_denial", lambda *_a: None),
            ("role_requires_template", lambda *_a: False),
        ):
            patcher = patch(f"{PAGE}.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await super().asyncTearDown()

    async def test_create_in_a_category_and_edit_page_for_it(self) -> None:
        response = await self.client.post("/plans/custom", data=_form(place="1", group_5="5"))
        self.assertEqual(response.status_code, 303)
        self.assertIn("ok=", response.headers["location"])
        self.assertTrue((await self._row(1)).custom_enabled)
        page = await self.client.get("/plans/custom/1/edit")
        self.assertEqual(page.status_code, 200)
        template, ctx = self.rendered[-1]
        self.assertEqual((template, ctx["view"].category_id), ("custom_plan_edit.html", 1))

    async def test_move_from_the_edit_page(self) -> None:
        response = await self.client.post("/plans/custom/shop/edit", data=_form(place="2", group_5="5"))
        self.assertEqual(response.headers["location"].split("?")[0], "/plans")
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "0")
        self.assertTrue((await self._row(2)).custom_enabled)

    async def test_a_refused_edit_returns_to_the_edit_page_with_the_reason(self) -> None:
        response = await self.client.post("/plans/custom/shop/edit", data=_form(place="shop"))
        self.assertTrue(response.headers["location"].startswith("/plans/custom/shop/edit?err="))

    async def test_another_shops_custom_plan_is_never_reached(self) -> None:
        page = await self.client.get("/plans/custom/5/edit")
        self.assertEqual(page.headers["location"].split("?")[0], "/plans")
        for url, data in (
            ("/plans/custom/5/edit", _form(place="1", group_5="5")),
            ("/plans/custom", _form(place="5", group_5="5")),
            ("/plans/custom/5/remove", {}),
            ("/plans/categories/5/wholesale", {"wholesale_min_qty": "3"}),
        ):
            with self.subTest(url=url):
                response = await self.client.post(url, data=data)
                self.assertIn("err=", response.headers["location"])
        row = await self._row(5)
        self.assertEqual((row.custom_enabled, row.wholesale_min_qty), (True, None))
        self.assertIsNone(await self._row(1))

    async def test_remove_and_unknown_place(self) -> None:
        response = await self.client.post("/plans/custom/shop/remove")
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual(await self._shop_setting("custom_plan_enabled"), "0")
        for url in ("/plans/custom/shop/edit", "/plans/custom/abc/edit"):
            with self.subTest(url=url):
                self.assertIn("err=", (await self.client.get(url)).headers["location"])

    async def test_category_wholesale_terms_and_the_former_page_link(self) -> None:
        response = await self.client.post("/plans/categories/1/wholesale", data={"wholesale_max_qty": "9"})
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual((await self._row(1)).wholesale_max_qty, 9)
        bad = await self.client.post("/plans/categories/1/wholesale", data={"wholesale_max_qty": "-2"})
        self.assertIn("err=", bad.headers["location"])
        old = await self.client.get("/plans/categories/1/sales")
        self.assertEqual((old.status_code, old.headers["location"]), (303, "/plans"))


class CustomPlanTemplateTests(unittest.TestCase):
    def test_the_form_escapes_category_names_and_marks_taken_places(self) -> None:
        from app.api.app import templates
        from app.services.category_sales import CUSTOM_POSITIONS, CustomLink, CustomTerms
        from app.services.custom_plan_places import CustomPlanBoard, CustomPlanView

        terms = CustomTerms(1, 50, 1, 30, 100, 10)
        hostile = SimpleNamespace(id=1, name="<b>x</b>", is_active=True)
        free = SimpleNamespace(id=2, name="ویژه", is_active=True)
        shop = CustomPlanView(None, True, "bottom", terms, CustomLink(None, "5"))
        board = CustomPlanBoard(shop=shop, by_category={
            1: CustomPlanView(hostile, True, "top", terms, CustomLink(None, "5")),
            2: CustomPlanView(free, False, "bottom", terms, CustomLink(None, "5")),
        })
        source = (
            '{% from "_custom_plan_form.html" import custom_plan_fields, first_free_place with context %}'
            "[{{ first_free_place(board) | trim }}]"
            "{{ custom_plan_fields('t', board.shop, board, '2', groups=[{'id': 5, 'name': 'g'}], position_labels=labels) }}"
        )
        html = templates.env.from_string(source).render(board=board, labels=CUSTOM_POSITIONS, plan_style_options=[])
        self.assertIn("[2]", html)
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn('data-value="shop" disabled', html)
        self.assertIn('data-value="1" data-tone="default" title="&lt;b&gt;x&lt;/b&gt;" disabled', html)
        self.assertIn('<option value="2" selected>', html)


if __name__ == "__main__":
    unittest.main()
