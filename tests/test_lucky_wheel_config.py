"""The lucky wheel settings form: exact checks, one spin gap with a unit, and each prize's real chance."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import LuckyWheelPrize, ResellerSetting
from app.services.lucky_wheel import get_wheel_settings
from app.services.lucky_wheel_config import (
    WheelSettingsForm,
    chance_label,
    gap_settings,
    optional_cap,
    prize_chance_labels,
    prize_chances,
    spin_gap,
    wheel_settings_values,
)
from app.services.users import clear_settings_cache
from tests.postgres_support import add_shop_users, scoped_async_engine

SHOP, OTHER_SHOP = 77, 78


def form(**over: str) -> WheelSettingsForm:
    values = dict(enabled="1", spin_cost="10", daily_limit="3", gap_value="0", gap_unit="hours",
                  free_spins_daily="1", min_wallet="0")
    values.update(over)
    return WheelSettingsForm(**values)


def prize(prize_id: int, weight: int, **over) -> SimpleNamespace:
    values = dict(id=prize_id, weight=weight, enabled=True, archived=False, max_wins_global=None, win_count=0)
    values.update(over)
    return SimpleNamespace(**values)


class SpinGapTests(unittest.TestCase):
    def test_a_gap_is_stored_in_the_key_the_wheel_reads_for_its_unit(self) -> None:
        self.assertEqual(gap_settings("30", "minutes"),
                         {"lucky_wheel_cooldown_seconds": "1800", "lucky_wheel_interval_days": "0"})
        self.assertEqual(gap_settings("۲۴", "hours"),
                         {"lucky_wheel_cooldown_seconds": "86400", "lucky_wheel_interval_days": "0"})
        self.assertEqual(gap_settings("7", "days"),
                         {"lucky_wheel_cooldown_seconds": "0", "lucky_wheel_interval_days": "7"})

    def test_a_stored_gap_comes_back_in_the_unit_that_shows_it_exactly(self) -> None:
        for value, unit in (("0", "hours"), ("45", "minutes"), ("6", "hours"), ("7", "days"), ("365", "days")):
            stored = gap_settings(value, unit)
            gap = spin_gap(int(stored["lucky_wheel_cooldown_seconds"]), int(stored["lucky_wheel_interval_days"]))
            self.assertEqual((gap.value, gap.unit), (int(value), unit))

    def test_both_keys_set_from_the_bot_show_the_longer_wait_the_wheel_applies(self) -> None:
        self.assertEqual(spin_gap(3600, 2), spin_gap(0, 2))
        self.assertEqual((spin_gap(90, 0).value, spin_gap(90, 0).unit), (2, "minutes"), "never shown shorter")

    def test_a_gap_outside_its_unit_is_refused(self) -> None:
        for value, unit in (("25", "hours"), ("1441", "minutes"), ("366", "days"), ("-1", "hours"),
                            ("1.5", "hours"), ("", "hours"), ("abc", "days"), ("1", "weeks"), ("1", "")):
            with self.subTest(value=value, unit=unit), self.assertRaises(ValueError):
                gap_settings(value, unit)


class SettingsFormTests(unittest.TestCase):
    def test_a_valid_form_gives_every_key_once(self) -> None:
        values = wheel_settings_values(form(gap_value="7", gap_unit="days", min_wallet="40,000"))
        self.assertEqual(values, {
            "lucky_wheel_enabled": "1", "lucky_wheel_spin_cost_points": "10", "lucky_wheel_daily_limit": "3",
            "lucky_wheel_free_spins_daily": "1", "lucky_wheel_min_wallet": "40000",
            "lucky_wheel_cooldown_seconds": "0", "lucky_wheel_interval_days": "7",
        })
        self.assertEqual(wheel_settings_values(form(enabled=""))["lucky_wheel_enabled"], "0")

    def test_out_of_range_values_are_refused_with_the_field_named_instead_of_clamped(self) -> None:
        cases = {"spin_cost": "1000001", "daily_limit": "101", "free_spins_daily": "51", "min_wallet": "-5"}
        for field, raw in cases.items():
            with self.subTest(field=field), self.assertRaises(ValueError) as caught:
                wheel_settings_values(form(**{field: raw}))
            self.assertIn("«", str(caught.exception))

    def test_more_free_spins_than_the_daily_cap_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "هرگز استفاده نمی‌شود"):
            wheel_settings_values(form(daily_limit="2", free_spins_daily="3"))
        self.assertEqual(wheel_settings_values(form(daily_limit="0", free_spins_daily="3"))["lucky_wheel_free_spins_daily"], "3")
        self.assertEqual(wheel_settings_values(form(daily_limit="3", free_spins_daily="3"))["lucky_wheel_daily_limit"], "3")

    def test_a_prize_cap_is_empty_or_at_least_one(self) -> None:
        self.assertIsNone(optional_cap("", label="سقف"))
        self.assertIsNone(optional_cap("  ", label="سقف"))
        self.assertEqual(optional_cap("۵", label="سقف"), 5)
        for raw in ("0", "-1", "x", "2.5"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                optional_cap(raw, label="سقف")


class PrizeChanceTests(unittest.TestCase):
    def test_chances_are_each_weight_over_the_pool_and_add_up_to_a_hundred(self) -> None:
        prizes = [prize(1, 10), prize(2, 30), prize(3, 60)]
        chances = prize_chances(prizes)
        self.assertEqual(chances, {1: 10.0, 2: 30.0, 3: 60.0})
        self.assertAlmostEqual(sum(chances.values()), 100.0)

    def test_prizes_the_wheel_cannot_land_on_have_no_chance_and_do_not_dilute_the_rest(self) -> None:
        prizes = [prize(1, 50), prize(2, 50, enabled=False), prize(3, 50, archived=True),
                  prize(4, 50, max_wins_global=2, win_count=2), prize(5, 0), prize(6, 50, max_wins_global=3, win_count=1)]
        self.assertEqual(prize_chances(prizes), {1: 50.0, 6: 50.0})
        self.assertEqual(prize_chances([prize(2, 50, enabled=False)]), {})

    def test_labels_use_persian_digits_and_never_show_a_misleading_zero(self) -> None:
        self.assertEqual(chance_label(12.5), "۱۲٫۵٪")
        self.assertEqual(chance_label(100.0), "۱۰۰٪")
        self.assertEqual(chance_label(33.333), "۳۳٫۳٪")
        self.assertEqual(chance_label(0.01), "کمتر از ۰٫۱٪")
        self.assertEqual(prize_chance_labels([prize(1, 1), prize(2, 3)]), {1: "۲۵٪", 2: "۷۵٪"})


def _route(app: FastAPI, path: str):
    return next(r for r in app.routes if getattr(r, "path", None) == path and "POST" in (r.methods or set()))


class SettingsRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.api.loyalty_pages import register_loyalty_pages
        from app.db import Base

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        clear_settings_cache()
        app = FastAPI()
        register_loyalty_pages(app, render=lambda *a, **k: None, require_perm=lambda _p: (lambda: None),
                               require_admin=lambda: None, get_db=lambda: None)
        self.save = _route(app, "/loyalty/wheel/settings").endpoint
        self.save_prize = _route(app, "/loyalty/wheel/prizes/{prize_id}/save").endpoint
        self.staff = {"role": "reseller", "bot_user_id": SHOP, "username": "shop77"}

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def post(self, session, **over: str):
        fields = dict(lucky_wheel_enabled="1", lucky_wheel_spin_cost_points="20", lucky_wheel_daily_limit="5",
                      lucky_wheel_gap_value="7", lucky_wheel_gap_unit="days", lucky_wheel_free_spins_daily="2",
                      lucky_wheel_min_wallet="40000", loyalty_submenu_order="loy_points,loy_wheel")
        fields.update(over)
        return await self.save(staff=self.staff, session=session, **fields)

    async def stored(self, session, shop_id: int) -> dict[str, str]:
        rows = await session.execute(select(ResellerSetting.key, ResellerSetting.value)
                                     .where(ResellerSetting.reseller_user_id == shop_id))
        return dict(rows.all())

    async def test_a_valid_save_stores_this_shops_settings_only(self) -> None:
        async with self.Session() as session:
            response = await self.post(session)
            self.assertNotIn("err=", response.headers["location"])
            clear_settings_cache()
            cfg = await get_wheel_settings(session, reseller_id=SHOP)
            self.assertEqual((cfg["interval_days"], cfg["cooldown_seconds"], cfg["free_spins_daily"], cfg["min_wallet"]),
                             (7, 0, 2, 40000))
            self.assertEqual(await self.stored(session, OTHER_SHOP), {})

    async def test_an_invalid_save_explains_why_and_changes_nothing(self) -> None:
        async with self.Session() as session:
            await self.post(session)
            before = await self.stored(session, SHOP)
            for bad in ({"lucky_wheel_free_spins_daily": "9"}, {"lucky_wheel_gap_value": "30", "lucky_wheel_gap_unit": "hours"},
                        {"lucky_wheel_spin_cost_points": "-1"}):
                with self.subTest(bad=bad):
                    response = await self.post(session, **bad)
                    self.assertIn("err=", response.headers["location"])
                    self.assertEqual(await self.stored(session, SHOP), before)

    async def test_a_zero_prize_cap_is_refused_and_another_shops_prize_is_not_found(self) -> None:
        async with self.Session() as session:
            own = LuckyWheelPrize(reseller_id=SHOP, label="۵ گیگ", prize_type="points", prize_value=5, weight=10)
            other = LuckyWheelPrize(reseller_id=OTHER_SHOP, label="دیگری", prize_type="points", prize_value=5, weight=10)
            session.add_all([own, other])
            await session.commit()
            fields = dict(label="۵ گیگ", prize_value=5, weight=10, sort_order=0, enabled="1", max_wins_per_user="",
                          min_purchase_toman=0, max_discount_toman="", expires_days="")
            response = await self.save_prize(prize_id=own.id, staff=self.staff, session=session, max_wins_global="0", **fields)
            self.assertIn("err=", response.headers["location"])
            await session.refresh(own)
            self.assertIsNone(own.max_wins_global)
            response = await self.save_prize(prize_id=other.id, staff=self.staff, session=session, max_wins_global="3", **fields)
            self.assertIn("err=", response.headers["location"])
            await session.refresh(other)
            self.assertIsNone(other.max_wins_global)
            response = await self.save_prize(prize_id=own.id, staff=self.staff, session=session, max_wins_global="3", **fields)
            self.assertNotIn("err=", response.headers["location"])
            await session.refresh(own)
            self.assertEqual(own.max_wins_global, 3)


if __name__ == "__main__":
    unittest.main()
