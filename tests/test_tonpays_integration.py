"""Integration tests: TonPays settlement must reach SETTLED, not review."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

from app.services.payment_settlement import complete_psp_return
from app.services.users import clear_settings_cache, set_setting

from tests.postgres_support import PostgresTestCase, add_shop_users


class TonPaysSettlementFlowTests(PostgresTestCase):
    """A paid TonPays invoice settles when the provider echoes its own ref."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        from app.db.models import BotUser, Payment, PaymentMethod, PaymentStatus
        from app.db import Base

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await add_shop_users(self.Session, 9201, 9202)
        async with self.Session() as session:
            await set_setting(session, "pay_psp_enabled", "1")
            await set_setting(session, "psp_provider", "tonpays")
            await set_setting(session, "psp_merchant_id", "key")
            await set_setting(
                session,
                "psp_gateways",
                json.dumps([
                    {"id": "tp", "name": "TonPays", "provider": "tonpays",
                     "merchant_id": "key", "webhook_secret": "secret", "enabled": True}
                ]),
            )
            user = BotUser(telegram_id=7002, username="u", full_name="u",
                           referral_code="rtp", role="user")
            session.add(user)
            await session.commit()
            payment = Payment(
                user_id=int(user.id), amount=70_000,
                method=PaymentMethod.PSP.value, status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
            )
            session.add(payment)
            await session.commit()
            self.payment_id = int(payment.id)
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await super().asyncTearDown()

    async def test_paid_tonpays_invoice_settles(self) -> None:
        """Regression for F1: provider ref must match, not sequential settlement id."""
        import httpx
        from app.db.models import PaymentSettlement

        async with self.Session() as session:
            settlement = PaymentSettlement(
                payment_id=self.payment_id, shop_owner_id=None, tenant_key=0,
                channel="psp", provider="tonpays", gateway_id="tp",
                amount=70_000, currency="IRT",
                idempotency_key=f"psp:{self.payment_id}",
                checkout_token="token", external_ref="inv-123",
                status="awaiting",
            )
            session.add(settlement)
            await session.commit()
            sid = int(settlement.id)

        paid = {"data": {"status": "completed", "paid": True,
                         "final_amount": 70_000, "invoice_id": "inv-123"}}
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json=paid, request=r)))

        with patch("app.services.payment_providers.tonpays._http", return_value=client), \
             patch("app.services.payment_settlement.approve_payment", AsyncMock()), \
             patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()):
            async with self.Session() as session:
                result = await complete_psp_return(
                    session, provider="tonpays", settlement_id=sid,
                    callback_params={"invoice_id": "inv-123"},
                )

        self.assertEqual(result.status, "settled")

