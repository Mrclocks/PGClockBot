"""Stars amount rounding, payable order statuses, the force-join membership check and web admin repair."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


class StarsAmountTests(unittest.TestCase):
    def test_stars_amount_rounding(self):
        from app.services.orders import stars_amount_for_toman

        self.assertEqual(stars_amount_for_toman(1000, 500), 2)
        self.assertEqual(stars_amount_for_toman(501, 500), 2)
        self.assertEqual(stars_amount_for_toman(500, 500), 1)
        self.assertEqual(stars_amount_for_toman(0, 500), 1)


class OrderPayableGateTests(unittest.TestCase):
    def test_payable_statuses_defined(self):
        from app.services.orders import _PAYABLE_ORDER_STATUSES
        from app.db.models import OrderStatus

        self.assertIn(OrderStatus.PENDING.value, _PAYABLE_ORDER_STATUSES)
        self.assertNotIn(OrderStatus.DELIVERED.value, _PAYABLE_ORDER_STATUSES)
        self.assertNotIn(OrderStatus.PAID.value, _PAYABLE_ORDER_STATUSES)
        self.assertNotIn(OrderStatus.AWAITING_APPROVAL.value, _PAYABLE_ORDER_STATUSES)

    def test_pay_with_wallet_rejects_non_payable(self):
        import asyncio
        from app.db.models import OrderStatus
        from app.services.orders import pay_with_wallet

        order = MagicMock()
        order.status = OrderStatus.AWAITING_APPROVAL.value
        order.amount = 1000
        user = MagicMock()

        async def _run():
            with self.assertRaises(ValueError):
                await pay_with_wallet(MagicMock(), order, user)

        asyncio.run(_run())


class ForceJoinTests(unittest.TestCase):
    def test_check_force_join_member_left(self):
        import asyncio
        from app.bot import middlewares as mw
        from app.bot.middlewares import check_force_join_member

        mw._FORCE_JOIN_MEMBER_CACHE.clear()
        bot = AsyncMock()
        member = MagicMock()
        member.status = "left"
        bot.get_chat_member = AsyncMock(return_value=member)

        async def _run():
            self.assertIs(await check_force_join_member(bot, 1, "@chan"), False)

        asyncio.run(_run())

    def test_check_force_join_member_ok(self):
        import asyncio
        from app.bot import middlewares as mw
        from app.bot.middlewares import check_force_join_member

        mw._FORCE_JOIN_MEMBER_CACHE.clear()
        bot = AsyncMock()
        member = MagicMock()
        member.status = "member"
        bot.get_chat_member = AsyncMock(return_value=member)

        async def _run():
            self.assertIs(await check_force_join_member(bot, 1, "@chan"), True)

        asyncio.run(_run())

    def test_check_force_join_member_api_error(self):
        import asyncio
        from app.bot import middlewares as mw
        from app.bot.middlewares import check_force_join_member

        mw._FORCE_JOIN_MEMBER_CACHE.clear()
        bot = AsyncMock()
        bot.get_chat_member = AsyncMock(side_effect=RuntimeError("chat not found"))

        async def _run():
            self.assertIsNone(await check_force_join_member(bot, 1, "@chan"))

        asyncio.run(_run())


class WebAuthRepairTests(unittest.TestCase):
    def test_repair_does_not_overwrite_existing(self):
        from app.services import web_auth

        with tempfile.TemporaryDirectory() as tmp:
            auth_file = Path(tmp) / "web_admin.json"
            payload = {
                "username": "paneladmin",
                "password": web_auth.hash_password("OldPass1!"),
                "token": "keep-this-token",
            }
            auth_file.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(web_auth, "AUTH_FILE", auth_file), patch(
                "app.config.get_settings"
            ) as gs:
                settings = MagicMock()
                settings.web_admin_user = "envuser"
                settings.web_admin_password = "EnvPass1!"
                gs.return_value = settings
                gs.cache_clear = MagicMock()
                out = web_auth.repair_web_admin_from_env()
            self.assertEqual(out["username"], "paneladmin")
            self.assertEqual(out["token"], "keep-this-token")
            saved = json.loads(auth_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["token"], "keep-this-token")

    def test_password_max_length(self):
        from app.services.web_auth import validate_password_strength

        ok, err = validate_password_strength("AaBb12!" + ("x" * 80))
        self.assertFalse(ok)
        self.assertIn("۷۲", err)




if __name__ == "__main__":
    unittest.main()
