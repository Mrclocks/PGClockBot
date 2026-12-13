"""Shop panel home: today's sales of this shop only, setup gaps, open work, and colors like the admin panel."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import reply_nav, reseller_hub
from app.bot.broadcast_segments import SHOP_LIST
from app.bot.handlers.shop_broadcast import CB_AUD_ALL, CB_HIST
from app.bot.nav_inline import (
    reseller_group_hub_keyboard,
    reseller_main_bot_hub_keyboard,
    reseller_manage_hub_keyboard,
    reseller_plans_hub_keyboard,
    reseller_settings_hub_keyboard,
    shop_broadcast_hub_keyboard,
)
from app.bot.reseller_hub_groups import RESELLER_GROUPS, RESELLER_HOME_ACTIONS
from app.db import Base
from app.db.models import BotUser, Order
from app.services.admin_counters import PendingCounts
from app.services.admin_home_summary import SHOP_PAYMENTS_OFF_LINE, shop_home_lines, today_line
from app.services.quick_switches import PAYMENT_METHOD_KEYS
from app.services.retired_text_defaults import SHOP_MENU_RETIRED_STYLES, refresh_retired_defaults
from app.services.users import DEFAULT_SETTINGS
from tests.postgres_support import scoped_async_engine

SHOP_A = 9101
SHOP_B = 9102
EVERY_ENTRY = [(action, action) for group in RESELLER_GROUPS for action in group.actions] + [
    (action, action) for action in RESELLER_HOME_ACTIONS
]


def _ui(**overrides: str) -> dict[str, str]:
    ui = dict(DEFAULT_SETTINGS)
    ui.update({key: "0" for key in PAYMENT_METHOD_KEYS})
    ui["pay_card_enabled"] = "1"
    ui.update(overrides)
    return ui


def _styled(markup) -> dict[str, str | None]:
    return {b.callback_data: b.style for row in markup.inline_keyboard for b in row}


class ShopSalesIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=201, referral_code="c", role="user"),
                BotUser(id=SHOP_A, telegram_id=202, referral_code="a", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=203, referral_code="b", role="reseller"),
            ])
            await session.flush()
            for shop, amount in ((SHOP_A, 30_000), (SHOP_B, 70_000), (None, 50_000)):
                session.add(Order(
                    user_id=1, amount=amount, discount_amount=0, quantity=1, status="delivered",
                    reseller_id=shop, created_at=now,
                ))
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_a_shop_home_counts_only_the_sales_of_that_shop(self) -> None:
        async with self.Session() as session:
            lines_a = await shop_home_lines(session, _ui(), shop_id=SHOP_A, show_sales=True)
            lines_b = await shop_home_lines(session, _ui(), shop_id=SHOP_B, show_sales=True)
        self.assertEqual(lines_a, [today_line(orders=1, revenue=30_000)])
        self.assertEqual(lines_b, [today_line(orders=1, revenue=70_000)])


class ShopHomeLinesTests(unittest.IsolatedAsyncioTestCase):
    async def test_staff_without_the_dashboard_do_not_see_sales(self) -> None:
        with patch("app.services.admin_home_summary.today_summary", AsyncMock()) as today:
            lines = await shop_home_lines(MagicMock(), _ui(), shop_id=SHOP_A, show_sales=False)
        today.assert_not_awaited()
        self.assertEqual(lines, [])

    async def test_the_shop_is_told_when_nobody_can_pay(self) -> None:
        summary = {"revenue": 0, "orders": 0, "yesterday": 0, "change_pct": None}
        with patch("app.services.admin_home_summary.today_summary", AsyncMock(return_value=summary)) as today:
            lines = await shop_home_lines(MagicMock(), _ui(pay_card_enabled="0"), shop_id=SHOP_A, show_sales=True)
        self.assertEqual(today.await_args.kwargs, {"reseller_id": SHOP_A})
        self.assertEqual(lines, [today_line(orders=0, revenue=0), SHOP_PAYMENTS_OFF_LINE])


class OpenShopHomeTests(unittest.IsolatedAsyncioTestCase):
    async def _open(self, *, perms: str, ui: dict[str, str] | None = None) -> str:
        profile = MagicMock(web_permissions=perms, bot_permissions=perms)
        hub = reseller_hub.ResellerHub(
            shop_id=SHOP_A, profile=profile, ui=ui or _ui(), can_add_representative=False,
            show_owner_creds=False, queue=PendingCounts(payments=2),
        )
        summary = {"revenue": 12_000, "orders": 3, "yesterday": 0, "change_pct": None}
        with (
            patch.object(reseller_hub, "load_reseller_hub", AsyncMock(return_value=hub)),
            patch("app.services.admin_home_summary.today_summary", AsyncMock(return_value=summary)) as today,
            patch.object(reply_nav, "shop_feature_allowed", side_effect=lambda *, key, profile: key in perms.split(",")),
            patch("app.bot.nav_inline.present_nav_panel", AsyncMock()) as present,
        ):
            await reply_nav.open_reseller_home(
                MagicMock(), MagicMock(), MagicMock(), None, is_reseller_bot=True, reseller_owner_id=SHOP_A
            )
        if today.await_args is not None:
            self.assertEqual(today.await_args.kwargs, {"reseller_id": SHOP_A})
        return present.await_args.kwargs["text"]

    async def test_staff_with_the_dashboard_see_today_and_open_work(self) -> None:
        text = await self._open(perms="dashboard,payments")
        self.assertIn(today_line(orders=3, revenue=12_000), text)
        self.assertIn("رسید", text)
        self.assertLess(text.index("پنل نماینده"), text.index(today_line(orders=3, revenue=12_000)))

    async def test_staff_without_the_dashboard_see_only_open_work(self) -> None:
        text = await self._open(perms="payments")
        self.assertNotIn("امروز", text)
        self.assertIn("رسید", text)

    async def test_payment_gap_shows_for_every_staff(self) -> None:
        text = await self._open(perms="payments", ui=_ui(pay_card_enabled="0"))
        self.assertIn(SHOP_PAYMENTS_OFF_LINE, text)


class ShopColorTests(unittest.TestCase):
    def test_only_the_search_is_blue_on_the_shop_home(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=EVERY_ENTRY):
            styles = _styled(reseller_manage_hub_keyboard(MagicMock(), dict(DEFAULT_SETTINGS)))
        self.assertEqual({data for data, style in styles.items() if style == "primary"}, {"cmd:s"})

    def test_a_group_shows_at_most_its_main_action_in_blue(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=EVERY_ENTRY):
            for group in RESELLER_GROUPS:
                with self.subTest(group=group.id):
                    styles = _styled(reseller_group_hub_keyboard(group.id, MagicMock(), dict(DEFAULT_SETTINGS)))
                    self.assertLessEqual(sum(1 for style in styles.values() if style == "primary"), 1)

    def test_the_platform_bot_shop_hub_keeps_renewal_as_its_main_action(self) -> None:
        capacity = [("res_addon_packs", "📦"), ("res_renew", "🔄")]
        with patch("app.bot.reply_keyboards._reseller_capacity_entries", return_value=capacity):
            styles = _styled(reseller_main_bot_hub_keyboard(MagicMock(), dict(DEFAULT_SETTINGS), show_pg=True))
        self.assertEqual({data for data, style in styles.items() if style == "primary"}, {"nv:res:ra:res_renew"})

    def test_untouched_old_colors_follow_the_new_defaults_and_chosen_ones_stay(self) -> None:
        stored = {key: previous[0] for key, previous in SHOP_MENU_RETIRED_STYLES.items()}
        stored["btn_style_res_orders"] = "danger"
        refreshed = refresh_retired_defaults(dict(stored), DEFAULT_SETTINGS)
        self.assertEqual(refreshed["btn_style_res_orders"], "danger")
        for key in SHOP_MENU_RETIRED_STYLES.keys() - {"btn_style_res_orders"}:
            self.assertEqual(refreshed[key], DEFAULT_SETTINGS[key], key)

    def test_the_shop_home_opens_with_search_alone(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=EVERY_ENTRY):
            rows = reseller_manage_hub_keyboard(MagicMock(), dict(DEFAULT_SETTINGS)).inline_keyboard
        self.assertEqual([b.callback_data for b in rows[0]], ["cmd:s"])
        self.assertTrue(all(len(row) <= 2 for row in rows))
        self.assertEqual(rows[-2][-1].callback_data, "cmd:h")

    def test_new_plan_is_alone_and_blue_on_the_shop_plans_screen(self) -> None:
        rows = reseller_plans_hub_keyboard(dict(DEFAULT_SETTINGS)).inline_keyboard
        self.assertEqual([(b.callback_data, b.style) for b in rows[0]], [("nv:res:ra:res_plan_add", "primary")])
        self.assertFalse([b for row in rows[1:] for b in row if b.style == "primary"])

    def test_group_message_buttons_have_their_own_colors(self) -> None:
        ui = {**DEFAULT_SETTINGS, "btn_style_res_broadcast": "danger"}
        rows = shop_broadcast_hub_keyboard(ui).inline_keyboard
        self.assertEqual([(b.callback_data, b.style) for b in rows[0]], [(CB_AUD_ALL, "primary")])
        others = {b.callback_data: b.style for row in rows[1:-1] for b in row}
        self.assertEqual(others[SHOP_LIST], None)
        self.assertEqual(others[CB_HIST], None)

    def test_the_shop_settings_buttons_are_plain_and_carry_icons(self) -> None:
        buttons = [b for row in reseller_settings_hub_keyboard(dict(DEFAULT_SETTINGS)).inline_keyboard for b in row]
        self.assertFalse([b.text for b in buttons if b.style])
        self.assertTrue(all(not b.text[0].isalpha() for b in buttons), [b.text for b in buttons])

    def test_untouched_old_shop_settings_labels_gain_their_icons(self) -> None:
        stored = {"btn_res_st_shop": "نام و متن‌ها", "btn_res_st_pay": "پرداخت", "btn_res_st_bot": "ربات من"}
        refreshed = refresh_retired_defaults(dict(stored), DEFAULT_SETTINGS)
        self.assertEqual(refreshed["btn_res_st_shop"], "🏪 نام و متن‌ها")
        self.assertEqual(refreshed["btn_res_st_pay"], "💳 پرداخت")
        self.assertEqual(refreshed["btn_res_st_bot"], "ربات من")

    def test_untouched_old_labels_follow_the_new_wording_and_edited_ones_stay(self) -> None:
        stored = {"btn_res_dash": "🏠 خانه نماینده", "btn_res_funnel": "📊 قیف من", "btn_res_reports": "📈 گزارش‌ها"}
        refreshed = refresh_retired_defaults(dict(stored), DEFAULT_SETTINGS)
        self.assertEqual(refreshed["btn_res_dash"], "📊 داشبورد")
        self.assertEqual(refreshed["btn_res_funnel"], "📊 قیف من")
        self.assertEqual(refreshed["btn_res_reports"], "📈 گزارش مالی")


if __name__ == "__main__":
    unittest.main()
