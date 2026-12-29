"""Every part of the customer club is a page of its own, listed under «باشگاه مشتریان» in marketing.

The settings that used to hide behind a second list in a modal (club, rules, rewards, wheel, tiers, referral
texts) are rows of the marketing list; old links reach the same page; the club bot menu's order is saved with the
club settings, and saving the wheel no longer touches it.
"""

from __future__ import annotations

import unittest

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import ResellerSetting
from app.services.loyalty_sections import (
    CLUB_PAGES,
    OVERVIEW,
    REFERRAL,
    club_page,
    club_pages_for,
    legacy_club_href,
)
from app.services.lucky_wheel import DEFAULT_SUBMENU_ORDER, SETTING_SUBMENU_ORDER
from app.services.marketing_nav import marketing_hub_sections, marketing_sections
from app.services.users import clear_settings_cache
from tests.postgres_support import add_shop_users, scoped_async_engine
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None}
SHOP_LOYALTY = {"role": "reseller", "permissions": ["loyalty"], "bot_user_id": 5}
SHOP_LOYALTY_AND_SETTINGS = {"role": "reseller", "permissions": ["loyalty", "shop_settings"], "bot_user_id": 5}
SHOP, OTHER_SHOP = 77, 78


def club_rows(staff: dict) -> list[str]:
    hub = marketing_hub_sections(marketing_sections(staff))
    club = next(section for section in hub if section.label == "باشگاه مشتریان")
    return [row.label for row in club.rows]


class ClubPageServiceTests(unittest.TestCase):
    def test_the_referral_page_needs_the_right_to_edit_its_texts(self) -> None:
        self.assertNotIn(REFERRAL, [p.tab for p in club_pages_for(SHOP_LOYALTY)])
        self.assertIn(REFERRAL, [p.tab for p in club_pages_for(SHOP_LOYALTY_AND_SETTINGS)])
        self.assertIn(REFERRAL, [p.tab for p in club_pages_for(OWNER)])

    def test_an_unknown_or_forbidden_tab_opens_the_overview(self) -> None:
        for tab in ("", None, "nope", '"><script>'):
            self.assertEqual(club_page(tab, OWNER).tab, OVERVIEW)
        self.assertEqual(club_page(REFERRAL, SHOP_LOYALTY).tab, OVERVIEW)
        self.assertEqual(club_page("wheel", SHOP_LOYALTY).tab, "wheel")

    def test_old_settings_modal_links_lead_to_their_page(self) -> None:
        self.assertEqual(legacy_club_href("wheel"), "/loyalty?tab=wheel")
        self.assertEqual(legacy_club_href("1"), "/loyalty?tab=settings")
        self.assertEqual(legacy_club_href("club"), "/loyalty?tab=settings")
        self.assertEqual(legacy_club_href("referral"), "/loyalty?tab=referral")
        self.assertIsNone(legacy_club_href(None))
        self.assertIsNone(legacy_club_href("unknown"))


class ClubRowsInMarketingTests(unittest.TestCase):
    def test_the_owner_sees_every_club_page_in_one_group(self) -> None:
        self.assertEqual(club_rows(OWNER), [
            "نمای کلی", "تنظیمات باشگاه", "قوانین امتیاز", "جوایز", "چرخ شانس", "سطوح", "دعوت دوستان",
            "کش‌بک", "تراکنش‌ها",
        ])

    def test_a_shop_without_settings_rights_has_no_referral_texts_row(self) -> None:
        rows = club_rows(SHOP_LOYALTY)
        self.assertNotIn("پاداش و متن دعوت", rows)
        self.assertIn("چرخ شانس", rows)
        self.assertIn("پاداش و متن دعوت", club_rows(SHOP_LOYALTY_AND_SETTINGS))

    def test_without_loyalty_there_is_no_club_page(self) -> None:
        staff = {"role": "reseller", "permissions": ["shop_settings"], "bot_user_id": 5}
        hrefs = [s.href for s in marketing_sections(staff)]
        self.assertFalse(any(href.startswith("/loyalty") for href in hrefs))

    def test_every_club_page_has_a_distinct_row(self) -> None:
        self.assertEqual(len({p.href for p in CLUB_PAGES}), len(CLUB_PAGES))


class ClubPageRouteTests(RoutesHarness):
    async def get(self, path: str):
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}"
        return await self.client.get(path, headers={"cookie": cookie})

    async def test_an_old_settings_link_redirects_with_its_flash(self) -> None:
        response = await self.get("/loyalty?tab=overview&settings=wheel&saved=1")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/loyalty?tab=wheel&saved=1")

    async def test_each_page_shows_only_its_own_editor_and_no_settings_modal(self) -> None:
        expected = {
            "settings": 'action="/loyalty/settings"',
            "rules": "/loyalty/rules/",
            "wheel": 'action="/loyalty/wheel/prizes/create"',
            "wheel-settings": 'action="/loyalty/wheel/settings"',
            "tiers": "/loyalty/tiers/",
        }
        for tab, marker in expected.items():
            with self.subTest(tab=tab):
                html = (await self.get(f"/loyalty?tab={tab}")).text
                self.assertIn(marker, html)
                self.assertNotIn("modal-loyalty-settings", html)
                for other_tab, other in expected.items():
                    if other_tab != tab:
                        self.assertNotIn(other, html)

    async def test_the_submenu_order_lives_on_the_settings_page_not_the_wheel(self) -> None:
        page = (await self.get("/loyalty?tab=settings")).text
        self.assertIn('name="loyalty_submenu_order"', page)
        self.assertIn(f'data-shipped="{",".join(DEFAULT_SUBMENU_ORDER)}"', page)
        self.assertNotIn('name="loyalty_submenu_order"', (await self.get("/loyalty?tab=wheel")).text)


def _route(app: FastAPI, path: str):
    return next(r for r in app.routes if getattr(r, "path", None) == path and "POST" in (r.methods or set()))


class ClubSettingsSaveTests(unittest.IsolatedAsyncioTestCase):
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
        self.save_club = _route(app, "/loyalty/settings").endpoint
        self.save_wheel = _route(app, "/loyalty/wheel/settings").endpoint
        self.staff = {"role": "reseller", "bot_user_id": SHOP, "username": "shop77"}

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def stored(self, session, shop_id: int) -> dict[str, str]:
        rows = await session.execute(select(ResellerSetting.key, ResellerSetting.value)
                                     .where(ResellerSetting.reseller_user_id == shop_id))
        return dict(rows.all())

    async def test_the_club_settings_save_the_menu_order_for_this_shop_only(self) -> None:
        async with self.Session() as session:
            response = await self.save_club(staff=self.staff, session=session, loyalty_enabled="1",
                                            points_to_wallet_rate="200", loyalty_submenu_order="loy_wheel,loy_points")
            self.assertEqual(response.headers["location"], "/loyalty?tab=settings&saved=1")
            mine = await self.stored(session, SHOP)
            self.assertEqual(mine[SETTING_SUBMENU_ORDER], "loy_wheel,loy_points", "a removed button stays hidden")
            self.assertEqual((mine["loyalty_enabled"], mine["points_to_wallet_rate"]), ("1", "200"))
            self.assertEqual(await self.stored(session, OTHER_SHOP), {})

    async def test_a_form_without_the_order_keeps_it_and_a_bad_rate_changes_nothing(self) -> None:
        async with self.Session() as session:
            await self.save_club(staff=self.staff, session=session, loyalty_enabled="1", points_to_wallet_rate="100",
                                 loyalty_submenu_order="loy_points")
            await self.save_club(staff=self.staff, session=session, loyalty_enabled="0", points_to_wallet_rate="100",
                                 loyalty_submenu_order=None)
            self.assertEqual((await self.stored(session, SHOP))[SETTING_SUBMENU_ORDER], "loy_points")
            before = await self.stored(session, SHOP)
            response = await self.save_club(staff=self.staff, session=session, loyalty_enabled="1",
                                            points_to_wallet_rate="-5", loyalty_submenu_order="loy_wheel")
            self.assertIn("/loyalty?tab=settings&err=", response.headers["location"])
            self.assertEqual(await self.stored(session, SHOP), before)

    async def test_saving_the_wheel_leaves_the_menu_order_alone(self) -> None:
        async with self.Session() as session:
            await self.save_club(staff=self.staff, session=session, loyalty_enabled="1", points_to_wallet_rate="100",
                                 loyalty_submenu_order="loy_history")
            response = await self.save_wheel(
                staff=self.staff, session=session, lucky_wheel_enabled="1", lucky_wheel_spin_cost_points="20",
                lucky_wheel_daily_limit="5", lucky_wheel_gap_value="0", lucky_wheel_gap_unit="hours",
                lucky_wheel_free_spins_daily="0", lucky_wheel_min_wallet="0",
            )
            self.assertEqual(response.headers["location"], "/loyalty?tab=wheel-settings&saved=1")
            self.assertEqual((await self.stored(session, SHOP))[SETTING_SUBMENU_ORDER], "loy_history")


if __name__ == "__main__":
    unittest.main()
