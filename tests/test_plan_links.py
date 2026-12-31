"""Plans that lost their PasarGuard group or template are found, linked again by name, or taken off sale."""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.db.models import ChildPackage, Plan, PlanCategory, PlanCategorySales, ResellerPlan, ResellerSetting, Setting
from app.services.panel_match import PanelUnreadable
from app.services.pasarguard import PasarGuardError
from app.services.plan_links import (
    NAMES_KEY,
    Trust,
    find_broken_links,
    relink_by_name,
    remember_names,
    stored_names,
    switch_off_links,
)
from app.services.users import clear_settings_cache
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 41


class FakePanel:
    def __init__(self, groups: dict[int, str], templates: dict[int, str] | None = None) -> None:
        self.groups, self.templates = groups, templates or {}
        self.error: Exception | None = None
        self.is_owner = True

    async def get_current_admin(self) -> dict:
        return {"username": "root", "role": {"id": 1, "is_owner": self.is_owner}}

    async def _rows(self, names: dict[int, str]) -> list[dict]:
        if self.error is not None:
            raise self.error
        return [{"id": item, "name": name} for item, name in names.items()]

    async def get_groups_simple(self) -> list[dict]:
        return await self._rows(self.groups)

    async def get_user_templates_simple(self) -> list[dict]:
        return await self._rows(self.templates)


class PlanLinkTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def add(self, *rows: object) -> None:
        async with self.Session() as session:
            session.add_all(rows)
            await session.commit()

    async def add_plan(self, name: str, *, groups: str | None = None, template: int | None = None, **values) -> None:
        await self.add(Plan(name=name, price=1, duration_days=30, pg_group_ids=groups, pg_template_id=template, **values))

    async def remember(self, panel: FakePanel) -> None:
        async with self.Session() as session:
            await remember_names(session, panel)

    async def find(self, panel: FakePanel, *, trust: Trust = Trust.NAMES):
        async with self.Session() as session:
            return await find_broken_links(session, panel, trust)

    async def relink(self, panel: FakePanel, rows) -> None:
        async with self.Session() as session:
            await relink_by_name(session, panel, rows)

    async def plans(self) -> dict[str, tuple]:
        async with self.Session() as session:
            rows = await session.execute(select(Plan.name, Plan.pg_group_ids, Plan.pg_template_id, Plan.is_active))
            return {name: tuple(rest) for name, *rest in rows}

    async def test_plans_of_known_groups_and_plans_off_sale_are_not_asked_about(self) -> None:
        await self.add_plan("ok", groups="1,2")
        await self.add_plan("off", groups="9", is_active=False)
        await self.add_plan("free")
        panel = FakePanel({1: "a", 2: "b"})
        await self.remember(panel)
        assert (await self.find(panel)).rows == []

    async def test_groups_and_templates_get_the_ids_of_their_names(self) -> None:
        await self.add_plan("both", groups="1, 2")
        await self.add_plan("template", template=1)
        await self.remember(FakePanel({1: "a", 2: "b"}, {1: "month"}))
        new = FakePanel({1: "b", 5: "a"}, {1: "week", 2: "month"})
        broken = await self.find(new)
        assert (broken.names, broken.fixable) == (["both", "template"], 2)
        await self.relink(new, broken.rows)
        assert await self.plans() == {"both": ("5,1", None, True), "template": (None, 2, True)}

    async def test_linking_twice_changes_nothing_more_even_when_ids_were_swapped(self) -> None:
        await self.add_plan("a", groups="1")
        await self.add_plan("b", groups="2")
        await self.remember(FakePanel({1: "a", 2: "b"}))
        swapped = FakePanel({1: "b", 2: "a"})
        broken = await self.find(swapped)
        for _ in range(2):
            await self.relink(swapped, broken.rows)
        assert await self.plans() == {"a": ("2", None, True), "b": ("1", None, True)}
        assert (await self.find(swapped)).rows == []

    async def test_a_name_that_is_gone_or_not_unique_is_taken_off_sale_instead_of_guessed(self) -> None:
        await self.add_plan("gone", groups="1")
        await self.add_plan("twice", groups="2")
        await self.add_plan("unknown", groups="3")
        await self.remember(FakePanel({1: "a", 2: "b"}))
        new = FakePanel({3: "c", 5: "b", 6: "b"})
        broken = await self.find(new)
        assert (len(broken.rows), broken.fixable) == (3, 0)
        await self.relink(new, broken.rows)
        assert await self.plans() == {
            "gone": ("1", None, False), "twice": ("2", None, False), "unknown": ("3", None, False),
        }

    async def test_a_plan_corrected_meanwhile_is_left_alone(self) -> None:
        await self.add_plan("a", groups="1")
        broken = await self.find(FakePanel({4: "x"}), trust=Trust.IDS)
        async with self.Session() as session:
            (await session.scalar(select(Plan))).pg_group_ids = "4"
            await session.commit()
            await switch_off_links(session, broken.rows)
        assert await self.plans() == {"a": ("4", None, True)}

    async def test_every_place_that_sells_is_covered_and_shops_do_not_mix(self) -> None:
        await add_shop_users(self.Session, SHOP)
        category = PlanCategory(name="cat")
        await self.add(category)
        await self.add(
            PlanCategorySales(category_id=category.id, custom_enabled=True, custom_group_ids="1"),
            ResellerPlan(name="pack", pg_group_ids="1", limit_to_groups=True),
            ChildPackage(owner_shop_id=SHOP, name="child", gb=10, pg_group_ids="1"),
            Setting(key="custom_plan_enabled", value="1"), Setting(key="custom_plan_group_ids", value="1"),
            ResellerSetting(reseller_user_id=SHOP, key="custom_plan_enabled", value="1"),
            ResellerSetting(reseller_user_id=SHOP, key="custom_plan_group_ids", value="2"),
        )
        await self.remember(FakePanel({1: "a", 2: "b"}))
        new = FakePanel({8: "a"})
        broken = await self.find(new)
        assert {(row[0], row[1] if row[0] == "settings" else None, row[4]) for row in broken.rows} == {
            ("categories", None, "8"), ("packages", None, "8"), ("child_packages", None, "8"),
            ("settings", 0, "8"), ("settings", SHOP, ""),
        }
        await self.relink(new, broken.rows)
        async with self.Session() as session:
            assert await session.scalar(select(PlanCategorySales.custom_group_ids)) == "8"
            assert await session.scalar(select(ResellerPlan.pg_group_ids)) == "8"
            assert await session.scalar(select(ChildPackage.pg_group_ids)) == "8"
            main = dict((await session.execute(select(Setting.key, Setting.value))).all())
            shop = dict((await session.execute(select(ResellerSetting.key, ResellerSetting.value))).all())
        assert (main["custom_plan_enabled"], main["custom_plan_group_ids"]) == ("1", "8")
        assert shop == {"custom_plan_enabled": "0", "custom_plan_group_ids": "2"}

    async def test_a_silent_panel_or_a_refused_list_never_makes_a_plan_broken(self) -> None:
        await self.add_plan("a", groups="1")
        panel = FakePanel({1: "a"})
        await self.remember(panel)
        panel.error = httpx.ConnectError("x")
        with pytest.raises(PanelUnreadable):
            await self.find(panel)
        panel.error = PasarGuardError("forbidden", 403)
        assert (await self.find(panel)).rows == []
        await self.remember(panel)
        async with self.Session() as session:
            assert (await stored_names(session))["groups"] == {1: "a"}

    async def test_groups_a_limited_login_cannot_see_are_not_missing_for_shops(self) -> None:
        await add_shop_users(self.Session, SHOP)
        await self.add_plan("main", groups="1")
        await self.add_plan("shop", groups="2", owner_reseller_id=SHOP)
        await self.remember(FakePanel({1: "a", 2: "b"}))
        limited = FakePanel({3: "c"})
        limited.is_owner = False
        assert (await self.find(limited, trust=Trust.IDS)).names == ["main"]
        await self.remember(limited)
        async with self.Session() as session:
            assert (await stored_names(session))["groups"] == {1: "a", 2: "b", 3: "c"}

    async def test_groups_nobody_uses_are_not_asked_about(self) -> None:
        await self.add_plan("panel picks", groups="9", pg_panel_groups=True)
        await self.add(ResellerPlan(name="no limit", pg_group_ids="9"))
        assert (await self.find(FakePanel({1: "a"}))).rows == []

    async def test_an_unknown_name_counts_only_on_a_panel_that_is_another_one(self) -> None:
        await self.add_plan("a", groups="1")
        panel = FakePanel({1: "a"})
        assert (await self.find(panel, trust=Trust.NAMES_IF_KNOWN)).rows == []
        assert (await self.find(panel, trust=Trust.NAMES)).names == ["a"]

    async def test_damaged_names_count_as_unknown(self) -> None:
        for value in ("{", "[]", json.dumps({"groups": ["x"]}), json.dumps({"groups": {"x": "y"}})):
            clear_settings_cache()
            async with self.Session() as session:
                await session.merge(Setting(id=1, key=NAMES_KEY, value=value))
                await session.commit()
                assert await stored_names(session) == {"groups": {}, "templates": {}}
