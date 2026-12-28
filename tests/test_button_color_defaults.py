"""A button colour the owner or a shop picks is the colour that stays, whatever earlier defaults were."""

from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.services.button_styles import BUTTON_STYLE_CATALOG, SHOP_ONLY_STYLES, STYLE_OPTIONS, colors_page_grouped_sections
from app.services.retired_text_defaults import refresh_retired_defaults
from app.services.users import DEFAULT_SETTINGS
from tests.postgres_support import scoped_sync_engine
from tests.test_custom_service_name_web_setting import CustomServiceNameHarness, OWNER_SESSION, SHOP_ID, SHOP_SESSION

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "alembic/versions/0172_button_color_defaults.py"
COLOR_VALUES = tuple(value for value, _label, _tone in STYLE_OPTIONS)


def _migration():
    spec = importlib.util.spec_from_file_location("button_color_defaults_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _selected(html: str, key: str) -> list[str]:
    """Selected value of every colour field named ``s_<key>`` on the page."""
    pattern = re.compile(rf'<select\s+name="s_{key}".*?</select>', re.S)
    values = []
    for block in pattern.findall(html):
        chosen = re.search(r'<option\s+value="([^"]*)"[^>]*\bselected\b', block)
        values.append(chosen.group(1) if chosen else None)
    return values


class StoredColorReadTests(unittest.TestCase):
    def test_every_colour_of_every_catalog_button_reads_back_as_stored(self) -> None:
        for item in BUTTON_STYLE_CATALOG:
            key = f"btn_style_{item['id']}"
            for color in COLOR_VALUES:
                with self.subTest(key=key, color=color):
                    self.assertEqual(refresh_retired_defaults({key: color}, DEFAULT_SETTINGS)[key], color)


class OwnerColorsPageTests(unittest.TestCase):
    def test_a_colour_is_offered_only_for_a_button_the_bot_still_has(self) -> None:
        offered = {item["id"] for item in BUTTON_STYLE_CATALOG}
        self.assertFalse(offered & {"svc_qr_delete", "adm_plans_view"})

    def test_a_colour_stored_for_a_removed_button_does_no_harm(self) -> None:
        stored = {"btn_style_svc_qr_delete": "danger", "btn_style_adm_plans_view": "primary"}
        self.assertEqual(refresh_retired_defaults(stored, DEFAULT_SETTINGS), stored)

    def test_each_colour_field_appears_once_on_the_owner_page(self) -> None:
        keys = [
            item["key"]
            for _tab, _label, _caption, groups in colors_page_grouped_sections()
            for _name, items in groups
            for item in items
        ]
        duplicated = sorted({key for key in keys if keys.count(key) > 1})
        self.assertEqual(duplicated, [])
        self.assertEqual(set(keys), {f"btn_style_{item['id']}" for item in BUTTON_STYLE_CATALOG if item["id"] not in SHOP_ONLY_STYLES})


class ColorSaveRoundTripTests(CustomServiceNameHarness):
    async def test_owner_keeps_blue_on_the_buttons_that_used_to_be_blue_by_default(self) -> None:
        keys = ("btn_style_adm_res_add", "btn_style_adm_command_center", "btn_style_adm_plans_aud_users")
        response = await self.form(OWNER_SESSION, "/settings?tab=colors", {f"s_{key}": "primary" for key in keys})
        self.assertEqual(response.status_code, 303)
        stored = await self.stored(None)
        page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=colors")).text
        for key in keys:
            self.assertEqual(stored[key], "primary", key)
            self.assertEqual(_selected(page, key), ["primary"], key)

    async def test_owner_keeps_green_and_white_where_those_were_earlier_defaults(self) -> None:
        picks = {"btn_style_adm_users": "success", "btn_style_adm_users_search": ""}
        await self.form(OWNER_SESSION, "/settings?tab=colors", {f"s_{key}": value for key, value in picks.items()})
        stored = await self.stored(None)
        for key, value in picks.items():
            self.assertEqual(stored[key], value, key)

    async def test_a_channel_colour_changed_on_the_owner_page_is_saved(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=colors")).text
        self.assertEqual(_selected(page, "btn_style_channel_add"), [DEFAULT_SETTINGS["btn_style_channel_add"]])
        await self.form(OWNER_SESSION, "/settings?tab=colors", {"s_btn_style_channel_add": "danger"})
        self.assertEqual((await self.stored(None))["btn_style_channel_add"], "danger")

    async def test_a_shop_keeps_the_earlier_default_colour_it_picks_and_other_shops_are_untouched(self) -> None:
        response = await self.form(SHOP_SESSION, "/shop-settings?tab=colors", {"s_btn_style_res_plans": "primary"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual((await self.stored(SHOP_ID))["btn_style_res_plans"], "primary")
        self.assertEqual((await self.stored(None))["btn_style_res_plans"], DEFAULT_SETTINGS["btn_style_res_plans"])


class ColorDefaultsMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _migration()
        self.engine = scoped_sync_engine()
        self.addCleanup(self.engine.dispose)

    def _create_tables(self, conn: sa.Connection) -> None:
        conn.execute(sa.text("CREATE TABLE settings (id SERIAL PRIMARY KEY, key VARCHAR(128), value TEXT)"))
        conn.execute(sa.text(
            "CREATE TABLE reseller_settings (id SERIAL PRIMARY KEY, reseller_user_id INTEGER, key VARCHAR(128), value TEXT)"
        ))
        platform = [
            ("btn_style_adm_res_add", "primary"),  # untouched old blue
            ("btn_style_adm_users", "success"),  # untouched old green
            ("btn_style_adm_users_search", ""),  # untouched old white
            ("btn_style_adm_orders", "danger"),  # chosen, not an old default
            ("btn_style_adm_search", "primary"),  # no default change
            ("btn_adm_res_add", "primary"),  # a label, never a colour
        ]
        for key, value in platform:
            conn.execute(sa.text("INSERT INTO settings (key, value) VALUES (:k, :v)"), {"k": key, "v": value})
        for shop, key, value in ((2, "btn_style_res_plans", "primary"), (3, "btn_style_res_plans", "danger")):
            conn.execute(
                sa.text("INSERT INTO reseller_settings (reseller_user_id, key, value) VALUES (:s, :k, :v)"),
                {"s": shop, "k": key, "v": value},
            )

    def _run(self, conn: sa.Connection, step) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            step()

    def _platform(self, conn: sa.Connection) -> dict[str, str]:
        return dict(conn.execute(sa.text("SELECT key, value FROM settings")).all())

    def _shops(self, conn: sa.Connection) -> dict[int, str]:
        return dict(conn.execute(sa.text("SELECT reseller_user_id, value FROM reseller_settings")).all())

    def test_untouched_old_colours_move_to_the_new_defaults_once_and_chosen_ones_stay(self) -> None:
        with self.engine.begin() as conn:
            self._create_tables(conn)
            self._run(conn, self.module.upgrade)
            self._run(conn, self.module.upgrade)
            platform = self._platform(conn)
            self.assertEqual(platform["btn_style_adm_res_add"], DEFAULT_SETTINGS["btn_style_adm_res_add"])
            self.assertEqual(platform["btn_style_adm_users"], DEFAULT_SETTINGS["btn_style_adm_users"])
            self.assertEqual(platform["btn_style_adm_users_search"], DEFAULT_SETTINGS["btn_style_adm_users_search"])
            self.assertEqual(platform["btn_style_adm_orders"], "danger")
            self.assertEqual(platform["btn_style_adm_search"], "primary")
            self.assertEqual(platform["btn_adm_res_add"], "primary")
            self.assertEqual(self._shops(conn), {2: DEFAULT_SETTINGS["btn_style_res_plans"], 3: "danger"})

    def test_downgrade_keeps_every_row(self) -> None:
        with self.engine.begin() as conn:
            self._create_tables(conn)
            self._run(conn, self.module.upgrade)
            before = (self._platform(conn), self._shops(conn))
            self._run(conn, self.module.downgrade)
            self.assertEqual((self._platform(conn), self._shops(conn)), before)

    def test_every_moved_key_lands_on_the_current_catalog_default(self) -> None:
        # The buttons of these are gone, and their colours with them.
        gone = {"btn_style_adm_plans_view", "btn_style_res_stats"}
        moves = {key: move for key, move in self.module.COLOR_MOVES.items() if key not in gone}
        for key, (old, new) in moves.items():
            with self.subTest(key=key):
                self.assertEqual(DEFAULT_SETTINGS[key], new)
                self.assertNotEqual(old, new)

    def test_upgrade_skips_missing_tables(self) -> None:
        with self.engine.begin() as conn:
            self._run(conn, self.module.upgrade)


if __name__ == "__main__":
    unittest.main()
