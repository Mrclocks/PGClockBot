"""Aqayepardakht contract and shop-scoped settlement with a simulated gateway."""

from __future__ import annotations

import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.services.payment_providers import aqayepardakht, get_psp_adapter
from app.services.payment_providers.aqayepardakht import AqayepardakhtAdapter
from app.services.payment_providers.base import CheckoutRequest
from app.services.payment_settlement import (
    _psp_poll_callback_params,
    callback_indicates_user_abort,
    complete_psp_return,
    create_psp_checkout,
    poll_psp_settlements,
)
from app.services.users import clear_settings_cache, set_settings_bulk
from app.services.wallet import get_wallet_balance
from tests.postgres_support import PostgresTestCase, add_shop_users

PIN = "shop-pin-123"
TRANSID = "T0123456789"
AMOUNT = 250000
CALLBACK = "https://bot.test/payments/settlement/psp/aqayepardakht/return/1"


def _request(amount: object = AMOUNT, currency: str = "IRT") -> CheckoutRequest:
    return CheckoutRequest(41, 7, amount, currency, "order-payment-7", CALLBACK, CALLBACK, {})  # type: ignore[arg-type]


def _json(status: int, body: object) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://panel.aqayepardakht.ir"))


@pytest.mark.parametrize(
    "body",
    [
        {"status": "error", "code": "-2"},
        {"status": "success"},
        {"status": "success", "transid": 123},
        {"status": "success", "transid": "bad id/../x"},
        {"status": True, "transid": TRANSID},
    ],
)
def test_reject_unusable_create_response(body: dict) -> None:
    with pytest.raises(ValueError):
        aqayepardakht._checkout(body, sandbox=False)


def test_checkout_links_follow_mode() -> None:
    live = aqayepardakht._checkout({"status": "success", "transid": TRANSID}, sandbox=False)
    sandbox = aqayepardakht._checkout({"status": "success", "transid": TRANSID}, sandbox=True)
    assert live.checkout_url == f"https://panel.aqayepardakht.ir/startpay/{TRANSID}"
    assert sandbox.checkout_url == f"https://panel.aqayepardakht.ir/startpay/sandbox/{TRANSID}"
    assert live.external_ref == TRANSID


def test_rejected_create_logs_no_values(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ValueError):
        aqayepardakht._checkout({"status": "error", "code": "-3", "message": "pin shop-pin-123"}, sandbox=False)
    assert "-3" in caplog.text
    assert PIN not in caplog.text


def test_registry_builds_adapter_from_gateway_settings() -> None:
    adapter = get_psp_adapter(
        "aqayepardakht", ui={"psp_merchant_id": PIN, "psp_sandbox": "0"}, public_base_url="https://bot.test"
    )
    assert isinstance(adapter, AqayepardakhtAdapter)
    assert adapter.sandbox is False


def test_paid_return_status_is_not_reported_as_abort() -> None:
    assert callback_indicates_user_abort({"status": "1", "transid": TRANSID}) is False
    assert callback_indicates_user_abort({"status": "0", "transid": TRANSID}) is True


class AqayepardakhtAdapterTests(IsolatedAsyncioTestCase):
    async def test_create_sends_toman_pin_and_settlement_invoice(self) -> None:
        seen: dict = {}

        def gateway(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"status": "success", "transid": TRANSID})

        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as client:
            with patch.object(aqayepardakht, "_http", return_value=client):
                result = await AqayepardakhtAdapter(pin=PIN).create_checkout(_request())
        self.assertEqual(seen["url"], "https://panel.aqayepardakht.ir/api/v2/create")
        self.assertEqual(seen["body"]["pin"], PIN)
        self.assertEqual(seen["body"]["amount"], AMOUNT)
        self.assertEqual(seen["body"]["invoice_id"], "41")
        self.assertEqual(seen["body"]["callback"], CALLBACK)
        self.assertEqual(result.external_ref, TRANSID)

    async def test_sandbox_uses_sandbox_pin_without_saved_pin(self) -> None:
        seen: dict = {}

        def gateway(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"status": "success", "transid": TRANSID})

        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as client:
            with patch.object(aqayepardakht, "_http", return_value=client):
                result = await AqayepardakhtAdapter(pin="", sandbox=True).create_checkout(_request())
        self.assertEqual(seen["body"]["pin"], "sandbox")
        self.assertIn("/startpay/sandbox/", result.checkout_url)

    async def test_invalid_checkout_never_contacts_gateway(self) -> None:
        with patch.object(aqayepardakht, "_http") as client:
            for adapter, req in (
                (AqayepardakhtAdapter(pin=""), _request()),
                (AqayepardakhtAdapter(pin=PIN), _request(currency="IRR")),
                (AqayepardakhtAdapter(pin=PIN), _request(amount=0)),
                (AqayepardakhtAdapter(pin=PIN), _request(amount=True)),
                (AqayepardakhtAdapter(pin=PIN), _request(amount=1000.5)),
            ):
                with self.subTest(req=req), self.assertRaises(ValueError):
                    await adapter.create_checkout(req)
            client.assert_not_called()

    async def test_create_timeout_and_non_json_are_errors(self) -> None:
        for effect in (httpx.ReadTimeout("timeout"), None):
            with self.subTest(effect=effect), patch.object(aqayepardakht, "_http") as client:
                if effect is None:
                    client.return_value.post = AsyncMock(return_value=httpx.Response(502, text="<html>"))
                else:
                    client.return_value.post = AsyncMock(side_effect=effect)
                with self.assertRaises(ValueError):
                    await AqayepardakhtAdapter(pin=PIN).create_checkout(_request())

    async def test_verify_accepts_first_and_repeated_confirmation(self) -> None:
        for code in ("1", 1, "2", 2):
            with self.subTest(code=code), patch.object(aqayepardakht, "_http") as client:
                client.return_value.post = AsyncMock(return_value=_json(200, {"status": "success", "code": code}))
                result = await AqayepardakhtAdapter(pin=PIN).verify(
                    external_ref=TRANSID, amount=AMOUNT, callback_params={"status": "1"}
                )
                self.assertTrue(result.ok)
                self.assertEqual(result.amount, AMOUNT)
                sent = client.return_value.post.await_args.kwargs["json"]
                self.assertEqual(sent, {"pin": PIN, "amount": AMOUNT, "transid": TRANSID})

    async def test_verify_refuses_every_other_answer(self) -> None:
        for body in ({"status": "error", "code": "-1"}, {"code": "0"}, {"code": True}, {}, ["1"]):
            with self.subTest(body=body), patch.object(aqayepardakht, "_http") as client:
                client.return_value.post = AsyncMock(return_value=_json(200, body))
                result = await AqayepardakhtAdapter(pin=PIN).verify(
                    external_ref=TRANSID, amount=AMOUNT, callback_params={}
                )
                self.assertFalse(result.ok)
                self.assertFalse(result.review_reason)

    async def test_abandoned_return_never_calls_verify(self) -> None:
        with patch.object(aqayepardakht, "_http") as client:
            result = await AqayepardakhtAdapter(pin=PIN).verify(
                external_ref=TRANSID, amount=AMOUNT, callback_params={"status": "0"}
            )
            self.assertFalse(result.ok)
            client.assert_not_called()

    async def test_verify_timeout_stays_retryable(self) -> None:
        with patch.object(aqayepardakht, "_http") as client:
            client.return_value.post = AsyncMock(side_effect=httpx.ConnectError("down"))
            result = await AqayepardakhtAdapter(pin=PIN).verify(
                external_ref=TRANSID, amount=AMOUNT, callback_params={"status": "1"}
            )
            self.assertFalse(result.ok)
            self.assertFalse(result.review_reason)

    async def test_verify_rejects_malformed_reference(self) -> None:
        with patch.object(aqayepardakht, "_http") as client:
            result = await AqayepardakhtAdapter(pin=PIN).verify(
                external_ref="../x", amount=AMOUNT, callback_params={}
            )
            self.assertFalse(result.ok)
            client.assert_not_called()


class AqayepardakhtSettlementTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        await add_shop_users(self.Session, 9301, 9302)
        self.verify_code = "1"
        self.verify_calls = 0
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._gateway))
        self.addAsyncCleanup(client.aclose)
        for stub in (
            patch.object(aqayepardakht, "_http", return_value=client),
            patch("app.services.payment_settlement._public_base", return_value="https://bot.test"),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.payment_settlement.deliver_psp_once", AsyncMock()),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        gateway = {"id": "aqa", "provider": "aqayepardakht", "merchant_id": PIN, "enabled": True}
        async with self.Session() as session:
            await set_settings_bulk(
                session, {"psp_gateways": json.dumps([gateway]), "pay_psp_enabled": "1"}, reseller_id=9301
            )
            user = BotUser(telegram_id=7301, username="u", full_name="u", referral_code="aqa1", role="user")
            session.add(user)
            await session.flush()
            self.uid = user.id
            payment = Payment(
                user_id=user.id,
                amount=AMOUNT,
                method=PaymentMethod.PSP.value,
                status=PaymentStatus.PENDING.value,
                is_wallet_topup=True,
                wallet_shop_id=9301,
            )
            session.add(payment)
            await session.commit()
            self.payment_id = payment.id
            row = await create_psp_checkout(session, payment, reseller_id=9301, gateway_id="aqa")
            self.sid = row.id
            self.assertEqual(row.external_ref, TRANSID)
            self.assertEqual(row.checkout_url, f"https://panel.aqayepardakht.ir/startpay/{TRANSID}")

    def _gateway(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.assertEqual(body["pin"], PIN)
        if request.url.path == "/api/v2/create":
            self.assertEqual(body["amount"], AMOUNT)
            self.assertEqual(
                body["callback"], f"https://bot.test/payments/settlement/psp/aqayepardakht/return/{body['invoice_id']}"
            )
            return httpx.Response(200, json={"status": "success", "transid": TRANSID})
        self.assertEqual(request.url.path, "/api/v2/verify")
        self.assertEqual(body, {"pin": PIN, "amount": AMOUNT, "transid": TRANSID})
        self.verify_calls += 1
        return httpx.Response(200, json={"status": "success", "code": self.verify_code})

    def _args(self, **params: str) -> dict:
        return dict(provider="aqayepardakht", settlement_id=self.sid, callback_params=params)

    async def test_repeated_return_credits_once_and_only_in_own_shop(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9302, **self._args(status="1", transid=TRANSID))
            for code in ("1", "2"):
                self.verify_code = code
                row = await complete_psp_return(
                    session, reseller_id=9301, **self._args(status="1", transid=TRANSID, invoice_id=str(self.sid))
                )
                self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9301), AMOUNT)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9302), 0)
            self.assertEqual(await get_wallet_balance(session, self.uid), 0)

    async def test_return_for_another_settlement_is_refused(self) -> None:
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(
                    session, reseller_id=9301, **self._args(status="1", invoice_id=str(self.sid + 1))
                )
            self.assertEqual(self.verify_calls, 0)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9301), 0)

    async def test_callback_transid_never_replaces_the_saved_one(self) -> None:
        async with self.Session() as session:
            row = await complete_psp_return(
                session, reseller_id=9301, **self._args(status="1", transid="SOMEONE_ELSES")
            )
            self.assertEqual(row.status, SettlementStatus.SETTLED.value)
            self.assertEqual(row.external_ref, TRANSID)

    async def test_unpaid_verify_keeps_settlement_open(self) -> None:
        self.verify_code = "0"
        async with self.Session() as session:
            with self.assertRaises(ValueError):
                await complete_psp_return(session, reseller_id=9301, **self._args(status="1"))
            payment = await session.get(Payment, self.payment_id)
            self.assertEqual(payment.status, PaymentStatus.PENDING.value)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9301), 0)

    async def test_poller_settles_without_browser_return(self) -> None:
        async with self.Session() as session:
            row = await session.get(PaymentSettlement, self.sid)
            self.assertEqual(_psp_poll_callback_params(row), {})
            self.assertEqual(await poll_psp_settlements(session), 1)
            self.assertEqual(await get_wallet_balance(session, self.uid, shop_id=9301), AMOUNT)
