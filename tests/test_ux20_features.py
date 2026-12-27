"""UX20 feature unit tests — helpers, settings, templates, clone/gift/funnel."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from app.services.bot_links import bot_deep_link, bot_tg_resolve_link
from app.services.charge_codes import generate_charge_code, normalize_charge_code
from app.services.funnel_metrics import FUNNEL_STEPS
from app.services.reseller_capacity_warn import capacity_should_warn
from app.services.shop_bundle import shop_bundle_to_json
from app.services.user_risk import compute_user_risk_flags, parse_risk_flags, serialize_risk_flags


class Ux20HelpersTests(unittest.TestCase):
    def test_charge_code_normalize(self):
        self.assertEqual(normalize_charge_code("  ab cd-1 "), "ABCD-1")
        self.assertTrue(generate_charge_code("gift").startswith("GIFT-"))

    def test_risk_flags(self):
        self.assertEqual(parse_risk_flags("multi_trial, manual"), ["multi_trial", "manual"])
        self.assertEqual(serialize_risk_flags(["manual", "manual"]), "manual")
        flags = compute_user_risk_flags(
            trial_count=2, rejected_payments=3, open_tickets=3, existing=["manual"]
        )
        self.assertIn("multi_trial", flags)
        self.assertIn("repeat_reject", flags)
        self.assertIn("many_tickets", flags)
        self.assertIn("manual", flags)

    def test_capacity_warn(self):
        self.assertTrue(capacity_should_warn([{"pct": 85}], 80))
        self.assertFalse(capacity_should_warn([{"pct": 50}], 80))
        self.assertFalse(capacity_should_warn([None], 80))

    def test_deep_link(self):
        self.assertEqual(
            bot_deep_link("MyBot", "renew"),
            "https://t.me/MyBot?start=renew",
        )
        self.assertEqual(bot_deep_link("MyBot", ""), "https://t.me/MyBot")
        self.assertIsNone(bot_deep_link("", "wallet"))
        self.assertEqual(bot_tg_resolve_link("MyBot"), "tg://resolve?domain=MyBot")
        self.assertIsNone(bot_tg_resolve_link(""))

    def test_funnel_steps(self):
        self.assertIn("shop_open", FUNNEL_STEPS)
        self.assertIn("delivered", FUNNEL_STEPS)

    def test_shop_bundle_json(self):
        raw = shop_bundle_to_json({"format": "pgclock-shop-bundle", "version": 1})
        self.assertIn("pgclock-shop-bundle", raw)


class Ux20SettingsCatalogTests(unittest.TestCase):
    def test_default_settings_keys(self):
        from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, TAB_SETTING_GROUPS

        for key in (
            "shop_maintenance_enabled",
            "admin_daily_report_enabled",
            "backup_schedule_enabled",
            "capacity_warn_pct",
            "receipt_auto_match_enabled",
            "funnel_tracking_enabled",
            "one_tap_renew_enabled",
        ):
            self.assertIn(key, DEFAULT_SETTINGS)
        self.assertNotIn("brand_primary_color", DEFAULT_SETTINGS)
        self.assertIn("وضعیت فروش", SETTING_GROUPS)
        self.assertIn("رسیدها", SETTING_GROUPS)
        self.assertIn("گزارش و عملیات", SETTING_GROUPS)
        self.assertIn("گزارش روزانه", SETTING_GROUPS)
        self.assertIn("بکاپ زمان‌بندی", SETTING_GROUPS)
        self.assertIn("وضعیت فروش", TAB_SETTING_GROUPS["payment"])
        self.assertIn("بکاپ زمان‌بندی", TAB_SETTING_GROUPS["backup"])
        self.assertIn("گزارش روزانه", TAB_SETTING_GROUPS["daily_report"])
        self.assertNotIn("admin_daily_report_enabled", TAB_SETTING_GROUPS["notifications"])
        # notifications still lists group name but daily keys moved out of that group
        ops_keys = {f[0] for f in SETTING_GROUPS["گزارش و عملیات"]}
        self.assertNotIn("admin_daily_report_enabled", ops_keys)

class Ux20TemplatePresenceTests(unittest.TestCase):
    def test_inbox_follows_the_dashboard_in_every_sidebar(self):
        from tests.sidebar_view import hrefs, owner_sidebar, sidebar

        # Inbox sits between dashboard and settings for the owner and for everyone else
        for system in (owner_sidebar()["system"], sidebar("reseller")["system"]):
            self.assertEqual(hrefs(system)[:2], ["/home", "/inbox"])

    def test_settings_icons_distinct(self):
        from jinja2 import Environment, FileSystemLoader

        # The two settings areas draw different icons (sliders vs. robot), wherever the title icon comes from.
        env = Environment(loader=FileSystemLoader("app/web/templates"), autoescape=True)
        draw = env.from_string('{% from "macros.html" import page_ico %}{{ page_ico(name) }}').render
        self.assertNotEqual(draw(name="panel-settings"), draw(name="bot-settings"))
        from app.services.panel_nav import build_sidebar, viewer_from_context
        from app.services.settings_tab_groups import BOT_AREA_ICON

        # Panel settings: sliders; bot settings: robot face (not identical gear).
        owner = build_sidebar(viewer_from_context({"role": "admin"}, {}, is_owner=True), path="/home")
        icons = {i.key: i.icon for s in owner for i in s.items}
        self.assertEqual((icons["system_settings"], icons["bot_settings"]), ("gear", "bot"))
        self.assertEqual(draw(name=BOT_AREA_ICON), draw(name="bot-settings"))

class Ux20ModelsMigrationTests(unittest.TestCase):
    def test_models_have_new_fields(self):
        from app.db import models

        self.assertTrue(hasattr(models.BotUser, "staff_note"))
        self.assertTrue(hasattr(models.BotUser, "risk_flags"))
        self.assertFalse(hasattr(models.Order, "staff_note"))
        self.assertTrue(hasattr(models.UserService, "renew_nudge_sent_at"))
        self.assertTrue(hasattr(models.ResellerProfile, "capacity_warned_at"))
        self.assertTrue(hasattr(models, "DeliveryFailure"))
        self.assertTrue(hasattr(models, "ChargeCode"))
        self.assertTrue(hasattr(models, "FunnelEvent"))

class Ux20AsyncServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_clone_plan_permission(self):
        from app.services.plan_clone import clone_plan

        session = AsyncMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(return_value=result)
        with self.assertRaises(ValueError):
            await clone_plan(session, 1, owner_reseller_id=None)

    async def test_action_center_shape(self):
        from app.services.action_center import build_action_center

        session = AsyncMock()

        async def _exec(q):
            m = MagicMock()
            # count queries return scalar
            m.scalar.return_value = 0
            m.all.return_value = []
            return m

        session.execute = AsyncMock(side_effect=_exec)
        out = await build_action_center(session, reseller_id=None, expire_days=3)
        self.assertIn("entries", out)
        self.assertNotIn("items", out)
        self.assertFalse(out["has_items"])


class FormatNumberSafetyTests(unittest.TestCase):
    def test_undefined_does_not_raise(self):
        from jinja2 import Undefined

        from app.services.formatting import format_number

        self.assertEqual(format_number(Undefined(name="shop_open")), "—")
        self.assertEqual(format_number(None), "—")
        self.assertEqual(format_number(12), "12")

    def test_home_funnel_empty_dict_renders(self):
        from jinja2 import BaseLoader, Environment

        from app.services.formatting import format_number

        env = Environment(loader=BaseLoader())
        env.filters["num"] = format_number
        tpl = env.from_string(
            "{{ funnel.get('shop_open', 0) | num }}|{{ funnel.shop_open | num }}"
        )
        self.assertEqual(tpl.render(funnel={}), "0|—")


class ButtonStyleTests(unittest.TestCase):
    def test_review_and_buy_styles(self):
        from app.bot.keyboards import order_review, payment_review, plan_actions

        ok, no = order_review(1).inline_keyboard[0]
        self.assertEqual(ok.style, "success")
        self.assertEqual(no.style, "danger")
        pok, pno = payment_review(2).inline_keyboard[0]
        self.assertEqual(pok.style, "success")
        self.assertEqual(pno.style, "danger")
        self.assertEqual(plan_actions(3).inline_keyboard[0][0].style, "primary")

    def test_reply_keyboard_styles(self):
        from app.bot.keyboards import Role, main_reply_keyboard

        kb = main_reply_keyboard(Role.USER.value, has_services=True, ui={})
        styles = {b.style for row in kb.keyboard for b in row}
        self.assertIn("primary", styles)
        self.assertIn("success", styles)

    def test_settings_override_styles(self):
        from app.bot.keyboards import pay_methods, plan_actions
        from app.services.button_styles import get_button_style, setting_key

        ui = {setting_key("buy_continue"): "danger", setting_key("pay_wallet"): ""}
        self.assertEqual(plan_actions(9, ui).inline_keyboard[0][0].style, "danger")
        self.assertEqual(get_button_style(ui, "pay_wallet"), "")
        markup = pay_methods(
            1,
            {
                **ui,
                "pay_wallet_enabled": "1",
                "btn_pay_wallet": "کیف پول",
                "btn_cancel": "انصراف",
            },
        )
        wallet_btn = markup.inline_keyboard[0][0]
        self.assertFalse(getattr(wallet_btn, "style", None))

    def test_every_button_style_has_a_colors_setting(self):
        from app.services.button_styles import BUTTON_STYLE_CATALOG, grouped_catalog
        from app.services.resellers import RESELLER_SETTINGS_TABS
        from app.services.users import DEFAULT_SETTINGS, SETTINGS_TABS, keys_for_tab

        self.assertIn(("colors", "رنگ دکمه‌ها"), SETTINGS_TABS)
        self.assertIn(("colors", "رنگ دکمه‌ها"), RESELLER_SETTINGS_TABS)
        self.assertIn(("appearance", "هویت ربات"), SETTINGS_TABS)
        self.assertIn(("appearance", "هویت ربات"), RESELLER_SETTINGS_TABS)
        keys = keys_for_tab("colors")
        for item in BUTTON_STYLE_CATALOG:
            k = f"btn_style_{item['id']}"
            self.assertIn(k, keys)
            self.assertIn(k, DEFAULT_SETTINGS)
            self.assertEqual(DEFAULT_SETTINGS[k], item["default"])
        self.assertTrue(grouped_catalog())
        self.assertIn("دکمه‌های سراسری", "".join(g for g, _ in grouped_catalog()))
        self.assertIn("پلن نمایندگی", "".join(g for g, _ in grouped_catalog()))
        self.assertIn("btn_style_home", DEFAULT_SETTINGS)
        self.assertIn("btn_style_confirm", DEFAULT_SETTINGS)
        self.assertIn("btn_style_plan_res_fixed", DEFAULT_SETTINGS)
        self.assertIn("btn_style_plan_res_payg", DEFAULT_SETTINGS)
        from app.services.button_styles import get_button_style

        self.assertEqual(get_button_style({}, "rev_ok"), "success")
        self.assertEqual(get_button_style({}, "rev_no"), "danger")
        from app.services.button_styles import STYLE_OPTIONS

        self.assertEqual(STYLE_OPTIONS[0], ("", "سفید", "default"))
        self.assertNotIn("پیش‌فرض", "".join(label for _v, label, _t in STYLE_OPTIONS))
        labels = "".join(item["label"] for item in BUTTON_STYLE_CATALOG)
        self.assertIn("پلن مصرفی نماینده", labels)
        self.assertNotIn("Pay As You Go", labels)
        # Expanded catalog covers user/admin/reseller reply hubs.
        ids = {item["id"] for item in BUTTON_STYLE_CATALOG}
        for needed in (
            "shop_kind_trial",
            "adm_tickets",
            "pg_stats",
            "res_dash",
            "loy_referral",
            "wallet_tx",
            "backup_create",
        ):
            self.assertIn(needed, ids)
        self.assertGreaterEqual(len(BUTTON_STYLE_CATALOG), 100)

    def test_reseller_plan_kind_styles(self):
        from app.bot.keyboards import admin_plan_kind_keyboard
        from app.services.button_styles import setting_key

        kb = admin_plan_kind_keyboard("resellers", ui={})
        fixed, payg = kb.inline_keyboard[0][0], kb.inline_keyboard[0][1]
        self.assertEqual(fixed.style, "primary")
        self.assertEqual(payg.style, "primary")
        custom = {
            setting_key("plan_res_fixed"): "success",
            setting_key("plan_res_payg"): "danger",
        }
        kb2 = admin_plan_kind_keyboard("resellers", ui=custom)
        self.assertEqual(kb2.inline_keyboard[0][0].style, "success")
        self.assertEqual(kb2.inline_keyboard[0][1].style, "danger")

    def test_global_home_back_footer_styles(self):
        from app.bot.keyboards import Role, main_reply_keyboard, wallet_reply_keyboard
        from app.services.button_styles import setting_key

        ui = {setting_key("home"): "primary", setting_key("back"): "danger"}
        main = main_reply_keyboard(Role.USER.value, has_services=False, ui=ui)
        home_btn = main.keyboard[-1][0]
        self.assertEqual(home_btn.style, "primary")
        wallet = wallet_reply_keyboard(ui)
        back_btn, home_btn2 = wallet.keyboard[-1]
        self.assertEqual(back_btn.style, "danger")
        self.assertEqual(home_btn2.style, "primary")


class Ux20VersionTests(unittest.TestCase):

    def test_export_skips_secrets(self):
        from app.services.shop_bundle import _is_secret_setting

        for key in ("bot_token", "webhook_secret", "backup_telegram_bot_token"):
            self.assertTrue(_is_secret_setting(key), key)
        self.assertFalse(_is_secret_setting("welcome_text"))


if __name__ == "__main__":
    unittest.main()
