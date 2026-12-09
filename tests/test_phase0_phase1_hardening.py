"""Phase 0 + Phase 1 hardening — money safety, ACL chrome, redirect, shop scope."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SanitizeReturnToTests(unittest.TestCase):
    def test_blocks_open_redirects_and_control_chars(self):
        from app.services.table_bulk import sanitize_return_to

        self.assertEqual(sanitize_return_to("//evil.example", default="/inbox"), "/inbox")
        self.assertEqual(sanitize_return_to("/\\evil", default="/inbox"), "/inbox")
        self.assertEqual(sanitize_return_to("https://evil", default="/inbox"), "/inbox")
        self.assertEqual(sanitize_return_to("/inbox\nLocation: x", default="/inbox"), "/inbox")
        self.assertEqual(sanitize_return_to("/inbox?ok=1&err=2&_=9", default="/x"), "/inbox")
        self.assertTrue(
            sanitize_return_to("/finance?tab=orders", default="/x").startswith("/finance")
        )


class SoftInjectAclTests(unittest.TestCase):
    def test_subset_perms_are_not_force_expanded(self):
        from app.services.resellers import normalize_feature_perms, with_shop_settings

        self.assertEqual(with_shop_settings(["tickets"]), ["tickets", "dashboard"])
        self.assertNotIn("plans", with_shop_settings(["tickets"]))
        raw = normalize_feature_perms("")
        self.assertIn("plans", raw)
        self.assertIn("tickets", raw)


class OwnerChromeSourceTests(unittest.TestCase):
    def test_base_html_gates_owner_nav_on_is_owner(self):
        from tests.sidebar_view import labels, sidebar

        # A sticky role=admin without the Owner identity gets no Owner entries.
        admin = sidebar("admin")
        for owner_only in ("تنظیمات سیستم", "کاربران ربات", "تنظیمات ربات", "تست اتصال سرویس"):
            self.assertNotIn(owner_only, labels(admin["system"]) + labels(admin["shop"]))
        # Being a reseller alone does not unlock support or shop settings.
        reseller = labels(sidebar("reseller", perms=("dashboard",))["shop"])
        self.assertNotIn("پشتیبانی", reseller)
        self.assertNotIn("تنظیمات فروشگاه", reseller)

    def test_identity_help_has_owner_checklist(self):
        from app.services.platform_identity import identity_help_fa

        help_ = identity_help_fa("admin")
        blob = " ".join(help_.get("lines") or [])
        self.assertIn("مالک", blob)


class SetupPostgresQuoteTests(unittest.TestCase):
    def test_no_raw_password_interpolation(self):
        sh = (ROOT / "scripts/setup_postgres.sh").read_text(encoding="utf-8")
        # Passwords must go through format(%L); never raw PASSWORD '${DB_PASS}'.
        self.assertNotIn("PASSWORD '${DB_PASS}'", sh)
        self.assertNotIn('PASSWORD "${DB_PASS}"', sh)
        self.assertIn("%I", sh)
        self.assertIn("%L", sh)
        # Hex-only secrets + DO/EXECUTE (psql -v db_pass= is forbidden — it broke VPS TCP auth).
        self.assertIn("0-9a-fA-F", sh)
        self.assertIn("EXECUTE format(", sh)
        self.assertNotIn("-v db_pass=", sh)
        self.assertIn("-v", sh)  # ON_ERROR_STOP still OK
        # Must not leave md5 hashes while HBA prefers scram (v11.0.4 VPS failure).
        self.assertNotIn("password_encryption = 'md5'", sh)
        self.assertIn("local   all             postgres", sh)


class SetWebPasswordNoPlaintextTests(unittest.TestCase):
    def test_resetting_the_login_clears_the_plaintext_password_in_env(self):
        spec = importlib.util.spec_from_file_location("set_web_password", ROOT / "scripts/set_web_password.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text('WEB_ADMIN_USER="old"\nWEB_ADMIN_PASSWORD="Plain-Text-Pass-12!"\nBOT_TOKEN="t"\n',
                           encoding="utf-8")
            with patch.object(script, "ROOT", Path(tmp)):
                script._sync_env("newadmin")
            text = env.read_text(encoding="utf-8")
        self.assertNotIn("Plain-Text-Pass-12!", text)
        self.assertIn('WEB_ADMIN_PASSWORD=""', text)
        self.assertIn('WEB_ADMIN_USER="newadmin"', text)
        self.assertIn('BOT_TOKEN="t"', text)


class SchedulerShopScopeSourceTests(unittest.TestCase):
    def test_services_carry_the_shop_that_sold_them(self):
        from app.db.models import UserService

        columns = UserService.__table__.columns
        self.assertTrue(columns["shop_id"].nullable)
        self.assertFalse(columns["shop_needs_review"].nullable)




if __name__ == "__main__":
    unittest.main()
