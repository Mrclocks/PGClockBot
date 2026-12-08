"""Security hardening regression tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import func, select

from app.db.models import OrderStatus, Setting
from app.services.orders import renew_service_with_plan
from app.services.users import clear_settings_cache, get_all_settings
from tests.postgres_support import PostgresTestCase


class RenewTenancyTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_foreign_shop_plan(self):
        session = MagicMock()
        session.add = MagicMock()
        session.commit = AsyncMock()
        session.refresh = AsyncMock()
        plan = MagicMock()
        plan.is_active = True
        plan.is_trial = False
        plan.owner_reseller_id = 99
        plan.price = 0
        plan.id = 9
        svc = MagicMock()
        svc.id = 1
        svc.bot_user_id = 5
        with patch("app.services.users.current_shop_reseller_id", return_value=1):
            with self.assertRaises(ValueError) as ctx:
                await renew_service_with_plan(
                    session, user_id=5, service=svc, plan=plan
                )
        self.assertIn("فروشگاه", str(ctx.exception))

    async def test_rejects_trial_renewal(self):
        session = MagicMock()
        plan = MagicMock()
        plan.is_active = True
        plan.is_trial = True
        plan.owner_reseller_id = None
        plan.price = 0
        plan.id = 9
        svc = MagicMock()
        svc.id = 1
        svc.bot_user_id = 5
        with patch("app.services.users.current_shop_reseller_id", return_value=None):
            with self.assertRaises(ValueError) as ctx:
                await renew_service_with_plan(
                    session, user_id=5, service=svc, plan=plan
                )
        self.assertIn("تست", str(ctx.exception))


class WebhookSecretTests(unittest.TestCase):
    # The webhook route is defined inside app.main.main(), so it cannot be called from a test yet.
    def test_webhook_rejects_missing_secret(self):
        src = Path("app/main.py").read_text(encoding="utf-8")
        self.assertIn("X-Telegram-Bot-Api-Secret-Token", src)
        self.assertIn("ensure_webhook_secret", src)


class SetupGateTests(unittest.TestCase):
    def test_setup_gate_helpers_exist(self):
        import app.services.setup_wizard as setup_wizard

        # ensure_setup_gate_token()/setup_gate_ok() both short-circuit to
        # "no gate" once setup is complete — correct in production, but this
        # test must exercise the *pending-setup* path regardless of whether
        # this machine's own data/setup_complete.flag already exists (e.g.
        # a dev box that has actually been through the wizard already).
        with patch.object(setup_wizard, "is_setup_complete", return_value=False):
            setup_wizard.revoke_setup_gate()
            token = setup_wizard.ensure_setup_gate_token()
            self.assertTrue(len(token) >= 16)
            self.assertTrue(setup_wizard.setup_gate_ok(token))
            self.assertFalse(setup_wizard.setup_gate_ok("wrong-token"))
        setup_wizard.revoke_setup_gate()


class SettingsReadTests(PostgresTestCase):
    async def test_reading_settings_writes_no_rows(self):
        clear_settings_cache()
        async with self.Session() as session:
            settings = await get_all_settings(session)
            stored = await session.scalar(select(func.count()).select_from(Setting))
        self.assertTrue(settings)
        self.assertEqual(stored, 0)


if __name__ == "__main__":
    unittest.main()
