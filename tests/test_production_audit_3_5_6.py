"""Input bounds on wallet top-ups, discounts and shop permissions, plus the webhook secret check."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[1]


class WebhookSecretSourceTests(unittest.TestCase):
    # The webhook route is defined inside app.main.main(), so it cannot be called from a test yet.
    def test_webhook_compares_hashed_secrets(self):
        src = (ROOT / "app/main.py").read_text(encoding="utf-8")
        self.assertIn("hashlib.sha256", src)
        self.assertIn("JSONDecodeError", src)


class WalletTopupBoundTests(unittest.IsolatedAsyncioTestCase):
    async def test_wallet_topup_rejects_huge_amount(self):
        from app.services.orders import create_wallet_topup

        with self.assertRaises(ValueError):
            await create_wallet_topup(AsyncMock(), 1, 600_000_000)

    async def test_wallet_topup_rejects_tiny_amount(self):
        from app.services.orders import create_wallet_topup

        with self.assertRaises(ValueError):
            await create_wallet_topup(AsyncMock(), 1, 500)


class HasPermEmptyAclTests(unittest.TestCase):
    def test_explicit_empty_perms_not_defaulted(self):
        from app.services.resellers import has_perm

        profile = SimpleNamespace(is_active=True, web_permissions="")
        self.assertFalse(has_perm(profile, "payments"))
        self.assertFalse(has_perm(profile, "plans"))


class ApplyDiscountToOrderGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_non_pending(self):
        from app.db.models import OrderStatus
        from app.services.orders import apply_discount_to_order

        order = MagicMock()
        order.status = OrderStatus.AWAITING_RECEIPT.value
        order.discount_code = None
        with self.assertRaises(ValueError):
            await apply_discount_to_order(AsyncMock(), order, "SAVE10")


if __name__ == "__main__":
    unittest.main()
