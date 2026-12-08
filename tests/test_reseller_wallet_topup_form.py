"""The Owner's manual charge of a shop wallet: an expired form charges nothing, and a resent form charges once."""
from __future__ import annotations

from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from app.db.models import BotUser
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SHOP_OWNER_ID = 5
AMOUNT = 25_000


class ShopWalletTopupFormTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        patcher = patch("app.services.reseller_wallet.schedule_followups", MagicMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def charge(self, nonce: str) -> dict[str, list[str]]:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}; csrf=token"
        response = await self.client.post(
            f"/resellers/{SHOP_OWNER_ID}/billing-topup",
            headers={"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"},
            data={"csrf_token": "token", "amount": str(AMOUNT), "mode": "credit", "note": "manual", "nonce": nonce},
        )
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query)

    async def balance(self) -> int:
        async with self.engine.connect() as conn:
            return int(await conn.scalar(select(BotUser.wallet_balance).where(BotUser.id == SHOP_OWNER_ID)) or 0)

    async def test_a_form_without_its_nonce_charges_nothing(self) -> None:
        for nonce in ("", "short"):
            with self.subTest(nonce=nonce):
                self.assertIn("err", await self.charge(nonce))
        self.assertEqual(await self.balance(), 0)

    async def test_the_same_form_sent_twice_charges_once(self) -> None:
        for _ in range(2):
            self.assertIn("ok", await self.charge("form-nonce-1234"))
        self.assertEqual(await self.balance(), AMOUNT)
