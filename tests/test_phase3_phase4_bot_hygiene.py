"""Phase 3 + Phase 4 — bot admin chrome + ops/hygiene hardening."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

class BotAdminChromePhase3Tests(unittest.IsolatedAsyncioTestCase):
    async def test_sticky_admin_without_admin_ids_gets_user_menu(self):
        from app.db.models import Role
        from app.services.reseller_access import effective_menu_role

        user = SimpleNamespace(id=1, role=Role.ADMIN.value, telegram_id=999001)
        session = AsyncMock()
        with (
            patch(
                "app.services.reseller_access.load_reseller_actor",
                new=AsyncMock(return_value=(None, None)),
            ),
            patch("app.config.get_settings", return_value=SimpleNamespace(admin_ids=set())),
        ):
            role = await effective_menu_role(session, user, is_reseller_bot=False)
        self.assertEqual(role, Role.USER.value)

    async def test_admin_ids_member_gets_admin_menu(self):
        from app.db.models import Role
        from app.services.reseller_access import effective_menu_role

        user = SimpleNamespace(id=1, role=Role.USER.value, telegram_id=42)
        session = AsyncMock()
        with (
            patch(
                "app.services.reseller_access.load_reseller_actor",
                new=AsyncMock(return_value=(None, None)),
            ),
            patch("app.config.get_settings", return_value=SimpleNamespace(admin_ids={42})),
        ):
            role = await effective_menu_role(session, user, is_reseller_bot=False)
        self.assertEqual(role, Role.ADMIN.value)


class UserSafeErrorPhase3Tests(unittest.TestCase):
    def test_redacts_bot_token_shaped_errors(self):
        from app.services.redact import user_safe_error

        raw = "Client error '401' for url 'https://api.telegram.org/bot123456:AAHdeadbeefdeadbeefdeadbeefdeadbee/getMe'"
        out = user_safe_error(raw)
        self.assertNotIn("AAHdeadbeef", out)
        # 401 maps to a clear Persian login message (token must never leak).
        self.assertIn("پاسارگارد", out)
        self.assertNotIn("bot123456", out)

    def test_fallback_on_traceback_like_text(self):
        from app.services.redact import user_safe_error

        out = user_safe_error('Traceback (most recent call last):\n  File "/app/bot/x.py"')
        self.assertEqual(out, "خطای داخلی. دوباره تلاش کنید.")


class GiftCodeFailureTextTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unexpected_failure_never_shows_the_database_error(self):
        from app.bot.handlers.wallet import redeem_gift_for_user

        message = SimpleNamespace(answer=AsyncMock())
        failure = RuntimeError('relation "charge_codes" does not exist at /app/services/charge_codes.py')
        with patch("app.services.charge_codes.redeem_charge_code", AsyncMock(side_effect=failure)):
            redeemed = await redeem_gift_for_user(message, AsyncMock(), SimpleNamespace(id=1), "CODE")
        self.assertFalse(redeemed)
        reply = message.answer.await_args.args[0]
        for detail in ("charge_codes", "relation", "/app/"):
            self.assertNotIn(detail, reply)


class ShopBotCloseTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_close_of_a_shop_bot_is_logged_and_never_raised(self):
        from app.services.daily_report_delivery import _close_bot

        bot = SimpleNamespace(session=SimpleNamespace(close=AsyncMock(side_effect=OSError("socket gone"))))
        with self.assertLogs("app.services.daily_report_delivery", level="DEBUG") as logs:
            await _close_bot(bot, 7)
        self.assertIn("shop=7", logs.output[0])


if __name__ == "__main__":
    unittest.main()
