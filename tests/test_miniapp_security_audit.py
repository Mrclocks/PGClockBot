"""Mini App security audit — authz, isolation, no leakage."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


class MiniAppSafeClientMessageTests(unittest.TestCase):
    def test_blocks_english_internal(self):
        from app.api.miniapp_pages import _safe_client_message

        self.assertEqual(
            _safe_client_message(
                ValueError("service has no panel user"), fallback="خرید ناموفق"
            ),
            "خرید ناموفق",
        )
        self.assertEqual(
            _safe_client_message(ValueError("plan missing"), fallback="x"),
            "x",
        )

    def test_keeps_short_persian(self):
        from app.api.miniapp_pages import _safe_client_message

        msg = "موجودی کیف پول کافی نیست"
        self.assertEqual(_safe_client_message(ValueError(msg), fallback="x"), msg)


class MiniAppPanelBaseTests(unittest.TestCase):
    def test_uses_live_panel_url_not_webhook_host(self):
        from app.api.miniapp_pages import _mini_panel_base

        with patch(
            "app.services.ssl_certs.public_panel_base_url",
            return_value="http://10.0.0.5:9000/",
        ):
            self.assertEqual(_mini_panel_base(), "http://10.0.0.5:9000")


class MiniAppSerializeLeakTests(unittest.TestCase):
    def test_raw_upstream_error_stripped(self):
        from app.api.miniapp_pages import _serialize_service

        svc = SimpleNamespace(
            id=1,
            pg_username="u1",
            subscription_url="https://example.com/sub/abc",
            plan_id=2,
        )
        out = _serialize_service(
            svc, {"error": "Connection refused to 10.0.0.5:443", "status": "active"}
        )
        self.assertEqual(out["error"], "incomplete_response")
        self.assertNotIn("10.0.0.5", str(out))
        self.assertNotIn("Connection refused", str(out))
        out2 = _serialize_service(svc, {"error": "upstream_unavailable"})
        self.assertEqual(out2["error"], "upstream_unavailable")

    def test_only_display_fields_leave_the_server(self):
        from app.api.miniapp_pages import _serialize_service

        svc = SimpleNamespace(id=1, pg_username="u1", subscription_url="https://example.com/sub/abc", plan_id=2)
        info = {"status": "active", "subscription_token": "tok-secret", "links": ["vless://secret"],
                "inbounds": {"vless": ["x"]}, "proxy_settings": {"vless": {"id": "uuid-secret"}},
                "note": "staff note"}
        out = str(_serialize_service(svc, info))
        for secret in ("tok-secret", "vless://secret", "uuid-secret", "staff note"):
            self.assertNotIn(secret, out)

    def test_status_fa_has_no_emoji_circle(self):
        from app.api.miniapp_pages import _serialize_service

        svc = SimpleNamespace(
            id=1,
            pg_username="u1",
            subscription_url="https://example.com/sub/abc",
            plan_id=2,
        )
        out = _serialize_service(svc, {"status": "active"})
        self.assertEqual(out["status_fa"], "فعال")
        self.assertNotIn("🟢", out["status_fa"])
        self.assertNotIn("🔴", _serialize_service(svc, {"status": "disabled"})["status_fa"])


class MiniAppOwnedServiceUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_owned_service_rejects_foreign(self):
        from unittest.mock import AsyncMock, patch

        from fastapi import HTTPException

        from app.api.miniapp_pages import _owned_service_or_404

        user = SimpleNamespace(id=1)
        foreign = SimpleNamespace(bot_user_id=2, id=9)
        # The platform-shop rule has its own tests; here only the owner check matters.
        with (
            patch("app.services.service_scope.service_shop_id", new=AsyncMock(return_value=None)),
            patch("app.api.miniapp_pages.is_service_admin_held", new=AsyncMock(return_value=False)),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await _owned_service_or_404(None, foreign, user)
            self.assertEqual(ctx.exception.status_code, 404)
            own = SimpleNamespace(bot_user_id=1, id=3)
            self.assertIs(await _owned_service_or_404(None, own, user), own)

    def test_commerce_matrix(self):
        from app.api.miniapp_pages import _require_commerce, commerce_allowed
        from fastapi import HTTPException

        self.assertTrue(commerce_allowed("user"))
        self.assertTrue(commerce_allowed("reseller"))
        self.assertFalse(commerce_allowed("admin"))
        with self.assertRaises(HTTPException) as ctx:
            _require_commerce(SimpleNamespace(role="admin", telegram_id=1))
        self.assertEqual(ctx.exception.status_code, 403)


class MiniAppBlockedUserUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_user_raises_403(self):
        from fastapi import HTTPException
        from starlette.requests import Request

        from app.services.miniapp_auth import load_mini_user

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/api/mini/me",
            "raw_path": b"/api/mini/me",
            "query_string": b"",
            "headers": [(b"x-telegram-init-data", b"dummy")],
            "client": ("127.0.0.1", 123),
            "server": ("test", 443),
        }
        request = Request(scope)
        blocked = SimpleNamespace(id=1, telegram_id=42, is_blocked=True, role="user")
        session = AsyncMock()
        result = SimpleNamespace(scalar_one_or_none=lambda: blocked)
        session.execute = AsyncMock(return_value=result)

        with patch(
            "app.services.miniapp_auth.validate_webapp_init_data",
            return_value={"id": 42},
        ), patch(
            "app.services.miniapp_auth.init_data_from_request",
            return_value="dummy",
        ), patch(
            "app.services.miniapp_auth.assert_miniapp_feature_enabled",
        ):
            with self.assertRaises(HTTPException) as ctx:
                await load_mini_user(session, request)
        self.assertEqual(ctx.exception.status_code, 403)


class MiniAppFeatureGateUnitTests(unittest.TestCase):
    def test_disabled_raises_404(self):
        from fastapi import HTTPException

        from app.services.miniapp_auth import assert_miniapp_feature_enabled

        with patch("app.services.miniapp_auth.get_settings") as gs:
            gs.return_value.miniapp_enabled = False
            with self.assertRaises(HTTPException) as ctx:
                assert_miniapp_feature_enabled()
            self.assertEqual(ctx.exception.status_code, 404)


class MiniAppPayWalletOwnerUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_foreign_order(self):
        from app.services.orders import pay_with_wallet

        order = SimpleNamespace(
            id=1,
            user_id=10,
            status="pending",
            amount=1000,
            note=None,
            service_id=None,
            plan_id=None,
        )
        user = SimpleNamespace(id=99, wallet_balance=5000)
        session = AsyncMock()
        with self.assertRaises(ValueError) as ctx:
            await pay_with_wallet(session, order, user)
        self.assertIn("متعلق", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
