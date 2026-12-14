"""Variza pay links, the signed per-shop webhook and shop-scoped settlement with a simulated API."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.settlement_pages import register_settlement_pages
from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services import variza_webhook
from app.services.payment_providers import get_psp_adapter, variza
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_providers.variza import VarizaAdapter
from app.services.payment_settlement import complete_psp_return, create_psp_checkout, poll_psp_settlements
from app.services.psp_settlement_review import is_in_review
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

TOKEN = "variza-api-token"
SECRET = "whsec_variza_shop"
SLUG = "abc123"
AMOUNT = 50_000
RETURN = "https://bot.test/payments/settlement/psp/variza/return/5"
CREATED = {"slug": SLUG, "pay_url": f"https://variza.ir/pay/{SLUG}", "amount": AMOUNT, "quantity": 1}
PAID = {
    "event": "payment.paid",
    "slug": SLUG,
    "attempt_code": "AT-1",
    "amount": AMOUNT,
    "status": "paid",
    "sent_at": "2026-08-14T12:00:00+03:30",
}
WEB_SECRET = "a-long-web-secret-for-local-testing"


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _request(amount: object = AMOUNT, return_url: str = RETURN) -> CheckoutRequest:
    return CheckoutRequest(5, 9, amount, "IRT", "order-payment-9", return_url, return_url, {})  # type: ignore[arg-type]


def test_signature_accepts_prefixed_and_bare_hex() -> None:
    body = json.dumps(PAID).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert variza.webhook_signature_valid(secret=SECRET, body=body, signature="sha256=" + digest)
    assert variza.webhook_signature_valid(secret=SECRET, body=body, signature=digest)
    assert not variza.webhook_signature_valid(secret=SECRET, body=body + b" ", signature=digest)
    assert not variza.webhook_signature_valid(secret="", body=body, signature=digest)
    assert not variza.webhook_signature_valid(secret=SECRET, body=body, signature="")


@pytest.mark.parametrize(
    "change, outcome",
    [
        ({}, True),
        ({"amount": AMOUNT + 72}, True),
        ({"amount": AMOUNT - 1}, "amount_mismatch"),
        ({"amount": str(AMOUNT)}, "amount_mismatch"),
        ({"amount": True}, "amount_mismatch"),
        ({"event": "payment.created"}, None),
        ({"status": "pending"}, None),
        ({"slug": "other"}, None),
    ],
)
def test_paid_event_result(change: dict, outcome: object) -> None:
    result = variza.paid_event_result({**PAID, **change}, slug=SLUG, amount=AMOUNT)
    if outcome is None:
        assert result is None
    elif outcome is True:
        assert result is not None and result.ok and result.amount == AMOUNT and result.reference == "AT-1"
    else:
        assert result is not None and not result.ok and result.review_reason == outcome


@pytest.mark.parametrize(
    "change",
    [
        {"slug": "../x"},
        {"pay_url": f"https://variza.ir.evil.test/pay/{SLUG}"},
        {"pay_url": "https://variza.ir/pay/other"},
        {"amount": AMOUNT + 1},
        {"amount": str(AMOUNT)},
    ],
)
def test_reject_unusable_link(change: dict) -> None:
    with pytest.raises(ValueError):
        variza._checkout({**CREATED, **change}, amount=AMOUNT)


def test_registry_builds_adapter() -> None:
    ui = {"psp_merchant_id": TOKEN, "variza_webhook_secret": SECRET}
    assert isinstance(get_psp_adapter("variza", ui=ui, public_base_url="https://bot.test"), VarizaAdapter)


class VarizaAdapterTests(IsolatedAsyncioTestCase):
    async def test_create_sends_toman_and_the_return_address(self) -> None:
        bodies: list[dict] = []

        def api(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
            self.assertEqual(str(request.url), "https://variza.ir/api/v1/pay")
            bodies.append(json.loads(request.content))
            return httpx.Response(201, json=CREATED)

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            with patch.object(variza, "_http", return_value=client):
                result = await VarizaAdapter(api_token=TOKEN, webhook_secret=SECRET).create_checkout(_request())
        self.assertEqual(bodies, [{"amount": AMOUNT, "return_url": RETURN, "title": "order-payment-9", "expires_in": "1h"}])
        self.assertEqual(result.external_ref, SLUG)
        self.assertEqual(result.checkout_url, CREATED["pay_url"])

    async def test_invalid_checkout_never_contacts_api(self) -> None:
        with patch.object(variza, "_http") as client:
            for token, secret, req in (
                ("", SECRET, _request()),
                (TOKEN, "", _request()),
                (TOKEN, SECRET, _request(amount=999)),
                (TOKEN, SECRET, _request(amount=True)),
                (TOKEN, SECRET, _request(return_url="http://bot.test/return")),
            ):
                with self.subTest(token=token, secret=secret, req=req), self.assertRaises(ValueError):
                    await VarizaAdapter(api_token=token, webhook_secret=secret).create_checkout(req)
            client.assert_not_called()

    async def test_create_error_is_logged_without_the_token(self) -> None:
        for status in (200, 401, 422, 429):
            with self.subTest(status=status), patch.object(variza, "_http") as client:
                answer = httpx.Response(status, json=CREATED, request=httpx.Request("POST", "https://variza.ir"))
                client.return_value.post = AsyncMock(return_value=answer)
                with self.assertLogs(variza.logger, "WARNING") as logs, self.assertRaises(ValueError):
                    await VarizaAdapter(api_token=TOKEN, webhook_secret=SECRET).create_checkout(_request())
                self.assertNotIn(TOKEN, "".join(logs.output))

    async def test_browser_return_never_settles(self) -> None:
        with patch.object(variza, "_http") as client:
            result = await VarizaAdapter(api_token=TOKEN, webhook_secret=SECRET).verify(
                external_ref=SLUG, amount=AMOUNT, callback_params={"status": "paid", "slug": SLUG}
            )
            client.assert_not_called()
        self.assertFalse(result.ok)
        self.assertFalse(result.review_reason)


class VarizaSettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9701, 9702)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(201, json=CREATED)))
        self.addAsyncCleanup(client.aclose)
        self.delivered = AsyncMock()
        for stub in (
            patch.object(variza, "_http", return_value=client),
            patch("app.services.public_https.https_public_base", return_value="https://bot.test"),
            patch.object(variza_webhook, "https_public_base", return_value="https://bot.test"),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.api.variza_webhook_route.deliver_psp_once", self.delivered),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        cfg = patch.object(variza_webhook, "get_settings")
        cfg.start().return_value.web_secret = WEB_SECRET
        self.addCleanup(cfg.stop)
        gateway = {"id": "vz", "provider": "variza", "merchant_id": TOKEN, "webhook_secret": SECRET}
        async with self.Session() as session:
            for shop in (9701, 9702):
                await set_settings_bulk(
                    session, {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1"}, reseller_id=shop
                )
            user = BotUser(telegram_id=7701, username="u", full_name="u", referral_code="vz1", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9701,
            )
            session.add(payment)
            await session.commit()
            row = await create_psp_checkout(session, payment, reseller_id=9701, gateway_id="vz")
            self.sid = row.id
        self.assertEqual(row.external_ref, SLUG)

    async def _post(self, body: bytes, signature: str | None, *, tenant: int = 9701) -> httpx.Response:
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        path = variza_webhook.webhook_url(tenant).removeprefix("https://bot.test")
        headers = {"content-type": "application/json"}
        if signature is not None:
            headers["X-Webhook-Signature"] = signature
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://bot.test") as client:
            return await client.post(path, content=body, headers=headers)

    async def _balance(self, shop: int) -> int:
        async with self.Session() as session:
            return await get_wallet_balance(session, self.uid, shop_id=shop)

    async def test_signed_paid_event_credits_once_and_delivers(self) -> None:
        body = json.dumps(PAID).encode()
        for _ in range(2):
            response = await self._post(body, _sign(body))
            self.assertEqual(response.status_code, 200)
        self.assertEqual(await self._balance(9701), AMOUNT)
        self.assertEqual(self.delivered.await_count, 2)
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertIn("AT-1", row.provider_payload or "")

    async def test_unsigned_or_forged_event_changes_nothing(self) -> None:
        body = json.dumps(PAID).encode()
        for signature in (None, "", "sha256=" + "0" * 64, _sign(body, "other")):
            with self.subTest(signature=signature):
                response = await self._post(body, signature)
                self.assertEqual(response.status_code, 401)
        self.assertEqual(await self._balance(9701), 0)

    async def test_other_shops_address_or_wrong_token_never_settles(self) -> None:
        body = json.dumps(PAID).encode()
        response = await self._post(body, _sign(body), tenant=9702)
        self.assertEqual(response.status_code, 404)
        async def get_db() -> AsyncIterator[AsyncSession]:
            async with self.Session() as db:
                yield db

        app = FastAPI()
        register_settlement_pages(app, get_db=get_db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://bot.test") as client:
            forged = await client.post(
                "/payments/settlement/variza/9701/webhook/" + "0" * 64, content=body, headers={"X-Webhook-Signature": _sign(body)}
            )
        self.assertEqual(forged.status_code, 404)
        self.assertEqual(await self._balance(9701), 0)
        self.assertEqual(await self._balance(9702), 0)

    async def test_less_paid_is_reviewed_not_credited(self) -> None:
        body = json.dumps({**PAID, "amount": AMOUNT - 10}).encode()
        response = await self._post(body, _sign(body))
        self.assertEqual(response.status_code, 200)
        async with self.Session() as session:
            self.assertTrue(is_in_review(await session.get(PaymentSettlement, self.sid)))
        self.assertEqual(await self._balance(9701), 0)

    async def test_other_events_and_bad_bodies_are_not_credited(self) -> None:
        other = json.dumps({**PAID, "event": "payment.created"}).encode()
        self.assertEqual((await self._post(other, _sign(other))).status_code, 202)
        for body in (b"not json", b"[]", json.dumps({**PAID, "slug": "../x"}).encode()):
            with self.subTest(body=body):
                self.assertEqual((await self._post(body, _sign(body))).status_code, 400)
        unknown = json.dumps({**PAID, "slug": "zzz999"}).encode()
        self.assertEqual((await self._post(unknown, _sign(unknown))).status_code, 404)
        self.assertEqual(await self._balance(9701), 0)

    async def test_browser_return_and_poller_never_settle(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(
                    session,
                    provider="variza",
                    settlement_id=self.sid,
                    callback_params={"status": "paid", "slug": SLUG},
                    reseller_id=9701,
                )
            self.assertEqual(await poll_psp_settlements(session), 0)
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)
        self.assertEqual(await self._balance(9701), 0)
