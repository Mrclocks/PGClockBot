"""The finance payments tab still lists every payment when a receipt-match suggestion fails.

The suggestion used to roll the whole session back on a failure. That expired the payments loaded
for the page, so the next row and the template read expired rows and the page answered 500.
"""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import BotUser, Payment
from app.services.users import set_setting
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness


async def failing_suggestion(session: AsyncSession, _ids: list[int], **_kwargs: object) -> dict:
    await session.execute(text("SELECT * FROM no_such_table"))
    return {}


class ReceiptSuggestionFailureTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="u1", role="user"))
            await session.flush()
            session.add_all([
                Payment(id=71, user_id=1, amount=1000, method="card", status="pending", receipt_file_id="f71"),
                Payment(id=72, user_id=1, amount=2000, method="card", status="pending", receipt_file_id="f72"),
            ])
            await session.commit()

    async def test_a_failed_suggestion_still_shows_every_payment(self) -> None:
        cookie = f"session={self.signer.dumps(OWNER_SESSION)}"
        with patch("app.services.receipt_matching.receipt_matches", failing_suggestion):
            response = await self.client.get("/finance?tab=payments", headers={"cookie": cookie})
        self.assertEqual(response.status_code, 200)
        self.assertIn("پرداخت ۷۱", response.text)
        self.assertIn("پرداخت ۷۲", response.text)

    async def test_staff_without_the_finance_settings_still_follow_the_shops_choice(self) -> None:
        asked: list[int] = []

        async def suggestion(
            _session: AsyncSession, _ids: list[int], *, window_minutes: int, **_kwargs: object
        ) -> dict:
            asked.append(window_minutes)
            return {}

        def allowed(_authz: object, permission: str, **_kwargs: object) -> bool:
            return permission != "shop_settings"

        async with async_sessionmaker(self.engine)() as session:
            session.add(Payment(id=73, user_id=5, amount=1000, method="card", status="pending", receipt_file_id="f73",
                                wallet_shop_id=5, is_wallet_topup=True))
            await session.commit()
            await set_setting(session, "receipt_match_window_minutes", "45", reseller_id=5)
            await session.commit()
        cookie = f"session={self.signer.dumps(SHOP_SESSION)}"
        with (
            patch("app.api.finance_pages.can_shop", allowed),
            patch("app.services.receipt_matching.receipt_matches", suggestion),
        ):
            response = await self.client.get("/finance?tab=payments", headers={"cookie": cookie})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(asked, [45])
            async with async_sessionmaker(self.engine)() as session:
                await set_setting(session, "receipt_auto_match_enabled", "0", reseller_id=5)
                await session.commit()
            await self.client.get("/finance?tab=payments", headers={"cookie": cookie})
        self.assertEqual(asked, [45], "a switched-off suggestion is not looked up")
