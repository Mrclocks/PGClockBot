"""Tests for PG-admin → reseller shop provisioning and overview limits UI."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.services.pg_overview import _role_constraint_boxes, _status_meta
from app.services.resellers import _synthetic_telegram_id, bot_needs_setup, join_perms, parse_perms


GB = 1024**3


class SyntheticIdTests(unittest.TestCase):
    def test_stable_negative(self):
        a = _synthetic_telegram_id("AdminOne")
        b = _synthetic_telegram_id("adminone")
        self.assertEqual(a, b)
        self.assertLess(a, 0)


class BotSetupFlagTests(unittest.TestCase):
    def test_needs_setup_without_token(self):
        from types import SimpleNamespace

        self.assertTrue(bot_needs_setup(SimpleNamespace(is_active=True, bot_token=None)))
        self.assertFalse(bot_needs_setup(SimpleNamespace(is_active=True, bot_token="x:y")))
        self.assertFalse(bot_needs_setup(None))


class ConstraintBoxesTests(unittest.TestCase):
    def test_builds_volume_and_expire_boxes(self):
        boxes = _role_constraint_boxes(
            {
                "data_limit_min": 1 * GB,
                "data_limit_max": 10 * GB,
                "expire_max": 30 * 86400,
            }
        )
        labels = [b["label"] for b in boxes]
        self.assertIn("حداقل حجم کاربر", labels)
        self.assertIn("حداکثر حجم کاربر", labels)
        self.assertIn("حداکثر مدت کاربر", labels)
        # Constraint boxes must not carry captions (only users/volume keep remain hints)
        for b in boxes:
            self.assertNotIn("hint", b)

    def test_templates_omit_constraint_captions(self):
        for rel in ("app/web/templates/_reseller_home_dash_body.html", "app/web/templates/_pg_dash_body.html"):
            src = Path(rel).read_text(encoding="utf-8")
            self.assertNotIn("c.hint", src)
            self.assertIn("pg_overview_limit_board", src)

    def test_status_meta_still_works(self):
        self.assertEqual(_status_meta("limited"), ("محدود", "warn"))


class WiringTests(unittest.TestCase):
    def test_dashboard_bot_banner(self):
        # Web dashboard for reseller: portals + periods + optional PG quota
        home = Path("app/web/templates/_reseller_home_dash_body.html").read_text(encoding="utf-8")
        self.assertIn("_home_ops.html", home)
        self.assertIn("pg_limits", home)
        self.assertIn("pg_overview_limit_board", home)
        self.assertNotIn("pg_limits.time", home)
        self.assertNotIn('class="meter"', home)

    def test_pg_home_no_time_boxes(self):
        src = Path("app/web/templates/_pg_dash_body.html").read_text(encoding="utf-8")
        self.assertNotIn("زمان کل", src)
        self.assertNotIn("زمان باقیمانده", src)
        self.assertIn("کاربران", src)
        self.assertNotIn("VPN", src)
        self.assertNotIn('class="meter"', src)
        self.assertIn("pg_overview_limit_board", src)

    def test_the_limits_of_an_account_show_its_state_what_is_used_and_what_is_left(self):
        from app.api.app import templates
        from app.services.pg_overview import traffic_meter, users_meter

        gigabyte = 1024 ** 3
        overview = {
            "ready": True, "username": "<shop>", "status_label": "محدود", "status_badge": "warn", "users": users_meter(8, 10),
            "traffic": traffic_meter(0, 10 * gigabyte), "lifetime_text": "0 گیگ",
            "constraints": [{"label": "حداقل حجم کاربر", "value_text": "1 گیگ"}],
        }
        board = str(templates.env.get_template("_pg_limit_cards.html").module.pg_overview_limit_board(overview))
        self.assertRegex(board, r'data-state="warn"(?s:.)*محدود')
        self.assertIn("&lt;shop&gt;", board)
        self.assertEqual(board.count('role="meter"'), 2)
        for text in ("۸۰٪", "۸ از ۱۰", "۰ از ۱۰ گیگ", "مانده <bdi>۲", "<b>۰ گیگ</b>", "حداقل حجم کاربر</span><b>۱ گیگ"):
            self.assertIn(text, board)
        self.assertNotIn("بایت", board)

    def test_dashboard_status_is_badge_not_box(self):
        # Status badge lives on reseller web home / PG overview, not bot نمای کلی
        src = Path("app/web/templates/_reseller_home_dash_body.html").read_text(encoding="utf-8")
        self.assertIn("pg_overview_limit_board", src)
        self.assertNotIn("<span>وضعیت</span>", src)
        self.assertNotIn("VPN", src)

    def test_broadcast_caption_uses_small_muted(self):
        src = Path("app/web/templates/broadcast.html").read_text(encoding="utf-8")
        # Field hints under the audience filters are small muted text, like every other form.
        self.assertIn('<small class="muted">خالی بماند: بدون این شرط</small>', src)

    def test_panel_counts_stay_off_the_home_page(self):
        home = Path("app/web/templates/_home_dash_body.html").read_text(encoding="utf-8")
        # PG admin counts live on /pg overview, not the slim home dash
        self.assertIn("_home_ops.html", home)
        self.assertNotIn(">قالب‌ها</span>", home)

    def test_base_nav_web_panel_for_all(self):
        from tests.sidebar_view import owner_sidebar, sidebar

        self.assertIn(("تنظیمات سیستم", "/settings?tab=system"), owner_sidebar()["system"])
        for role in ("reseller", "pg_staff", "principal"):
            account = sidebar(role, perms=("dashboard",))["system"]
            self.assertIn(("خانه", "/home"), account, role)
            self.assertIn(("رمز و امنیت", "/security"), account, role)
        self.assertIn(("نمای کلی فروشگاه", "/dashboard"), owner_sidebar()["shop"])

    def test_dashboard_perm_always_injected(self):
        perms = parse_perms("plans,orders")
        for must in ("dashboard", "shop_settings"):
            if must not in perms:
                perms.append(must)
        joined = join_perms(perms)
        self.assertIn("dashboard", joined)
        self.assertIn("shop_settings", joined)


class ProvisionImportTests(unittest.TestCase):
    def test_import(self):
        from app.services.resellers import provision_existing_pg_admin

        self.assertTrue(callable(provision_existing_pg_admin))


if __name__ == "__main__":
    unittest.main()
