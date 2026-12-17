"""A service staff turned off is red in every list, and the hold buttons' text and colour are editable."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import hold_buttons
from app.bot import keyboards as kb
from app.bot.handlers import account_hold_bot, service_hold_bot
from app.bot.handlers.reseller_customer_services import _services_keyboard
from app.db.models import Base, BotUser, ServiceHold, UserService
from app.services.button_styles import CATALOG_BY_ID, setting_key
from app.services.service_list_status import (
    ServiceListState,
    is_inactive,
    load_service_list,
    order_for_service_list,
    service_list_state,
)
from app.services.settings_button_labels import button_label_subs, label_subs_for
from tests.postgres_support import scoped_async_engine

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
HOLD_KEYS = {"btn_svc_hold_open", "btn_customer_hold_open", "btn_hold_apply", "btn_hold_release"}


def service(sid: int, status: str = "active") -> UserService:
    return UserService(id=sid, bot_user_id=7, pg_username=f"s{sid}", quota_status=status, quota_synced_at=NOW)


def buttons(markup) -> list:
    return [b for row in markup.inline_keyboard for b in row]


class HeldListStateTests(unittest.TestCase):
    def test_a_held_service_is_held_even_while_the_cached_status_says_active(self) -> None:
        state = service_list_state(service(1), now=NOW, held_ids={1})
        self.assertIs(state, ServiceListState.HELD)
        self.assertTrue(is_inactive(state))

    def test_held_outranks_a_pause_and_goes_last_in_the_list(self) -> None:
        self.assertIs(service_list_state(service(1), now=NOW, frozen_ids={1}, held_ids={1}), ServiceListState.HELD)
        ordered = order_for_service_list([service(1), service(2)], now=NOW, held_ids={2})
        self.assertEqual([s.id for s in ordered], [1, 2])


class HeldListColourTests(unittest.TestCase):
    def test_the_customer_list_shows_a_held_service_red(self) -> None:
        held, other = buttons(kb.services_keyboard([service(1), service(2)], {}, held_ids={1}))
        self.assertEqual((held.style, held.text.split()[0]), ("danger", "⛔"))
        self.assertIsNone(other.style)

    def test_the_held_colour_is_its_own_setting(self) -> None:
        ui = {setting_key("svc_list_held"): "primary", setting_key("svc_list_inactive"): "success"}
        held, ended = buttons(kb.services_keyboard([service(1), service(2, "expired")], ui, held_ids={1}))
        self.assertEqual((held.style, ended.style), ("primary", "success"))

    def test_the_owners_list_of_a_users_services_shows_a_held_service_red(self) -> None:
        rows = buttons(kb.admin_user_services_keyboard(5, [1, 2], held_ids={2}))
        self.assertEqual((rows[0].text, rows[0].style), ("سرویس #1", None))
        self.assertEqual((rows[1].text, rows[1].style), ("⛔ سرویس #2", "danger"))

    def test_a_shops_list_of_a_customers_services_shows_a_held_service_red(self) -> None:
        rows = buttons(_services_keyboard(5, [1, 2], held_ids={1}))
        self.assertEqual((rows[0].text, rows[0].style), ("⛔ سرویس #1", "danger"))
        self.assertIsNone(rows[1].style)


class HoldListLoadTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_list_loads_the_held_services_of_this_customer(self) -> None:
        engine = scoped_async_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            session.add(BotUser(id=7, telegram_id=70, referral_code="c7"))
            await session.flush()
            session.add_all([service(1), service(2)])
            await session.flush()
            session.add(ServiceHold(service_id=1, shop_id=None, user_id=7, pg_user_id=1, status="held",
                                    reason="r", actor="root"))
            await session.commit()
            view = await load_service_list(session, 7, None)
        await engine.dispose()
        self.assertEqual(view.held_ids, frozenset({1}))
        self.assertEqual([s.id for s in view.services], [2, 1])


class HoldButtonSettingsTests(unittest.TestCase):
    UI = {
        "btn_svc_hold_open": "🔒 قفل سرویس",
        "btn_hold_apply": "قفل کن",
        "btn_hold_release": "باز کن",
        setting_key("hold_open"): "primary",
        setting_key("hold_apply"): "success",
        setting_key("hold_release"): "danger",
    }

    def test_the_service_card_button_takes_the_edited_text_and_colour(self) -> None:
        button = hold_buttons.service_hold_button(9, self.UI)
        self.assertEqual((button.text, button.style, button.callback_data), ("🔒 قفل سرویس", "primary", "shb:9"))

    def test_without_edits_the_buttons_keep_their_defaults(self) -> None:
        self.assertEqual(hold_buttons.service_hold_button(9, {}).text, "⛔ غیرفعال‌سازی / فعال‌سازی سرویس")
        self.assertEqual(hold_buttons.hold_apply_button("x", {}).style, "danger")
        self.assertEqual(hold_buttons.hold_release_button("x", {}).style, "success")

    def test_the_service_hold_screen_uses_the_edited_buttons(self) -> None:
        staff = {"org_depth": 1}
        svc = SimpleNamespace(id=9, bot_user_id=5)
        with patch.object(hold_buttons, "screen_settings", return_value=self.UI):
            free = buttons(service_hold_bot._screen_markup(staff, svc, None))
            held = SimpleNamespace(status="held", releasable=True)
            on = buttons(service_hold_bot._screen_markup(staff, svc, held))
        self.assertEqual((free[0].text, free[0].style), ("قفل کن", "success"))
        self.assertEqual((on[0].text, on[0].style), ("باز کن", "danger"))

    def test_the_account_hold_screen_uses_the_same_buttons(self) -> None:
        panel = SimpleNamespace(hold=None)
        with patch.object(hold_buttons, "screen_settings", return_value=self.UI):
            first = buttons(account_hold_bot._panel_markup("c", 5, panel, {"org_depth": 1}))[0]
        self.assertEqual((first.text, first.style), ("قفل کن", "success"))

    def test_the_labels_are_edited_under_both_the_admin_and_the_shop_panel(self) -> None:
        owner = button_label_subs(include_platform=True)
        shop = button_label_subs(include_platform=False)
        for audience, subs in (("admin", owner), ("reseller", owner), ("reseller", shop)):
            keys = {field[0] for _sub, _title, fields in label_subs_for(audience, subs) for field in fields}
            with self.subTest(audience=audience, owner=subs is owner):
                self.assertTrue(HOLD_KEYS <= keys)
        shop_keys = {field[0] for _sub, _title, fields in shop for field in fields}
        self.assertNotIn("btn_shop_hold_open", shop_keys)  # only the owner turns a whole shop off

    def test_each_hold_colour_is_in_the_colour_settings(self) -> None:
        for style_id in ("hold_open", "hold_apply", "hold_release", "svc_list_held"):
            self.assertIn(style_id, CATALOG_BY_ID)


if __name__ == "__main__":
    unittest.main()
