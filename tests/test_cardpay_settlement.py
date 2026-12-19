"""CardPay: signed client, settle once on a verified match, review everything else, shop isolation."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import BotUser, Payment, PaymentMethod, PaymentSettlement, PaymentStatus, Role, SettlementStatus
from app.services import cardpay_settlement as flow
from app.services.payment_providers import cardpay
from app.services.payment_settlement import PspCheckOutcome
from app.services.url_safety import UnsafeUrlError
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine

BASE = "https://pay.example.com/cardpay"
KEY = "pk_platform_123456"
SECRET = "sk_platform_secret_123456"
SHOP_KEY = "pk_shop_abcdefgh"
SHOP_SECRET = "sk_shop_secret_abcdefgh"
PAY_ID = "PAY_abcdefghijklmnop"
CREDS = cardpay.CardPayCredentials(base_url=BASE, api_key=KEY, secret=SECRET)


def _remote(
    *,
    status: str = "paid",
    payment_id: str = PAY_ID,
    original: int | None = 500_000,
    payable: int | None = 500_047,
) -> cardpay.CardPayPayment:
    return cardpay.CardPayPayment(
        payment_id=payment_id,
        status=status,
        original_amount=original,
        payable_amount=payable,
        token=None if payable is None or original is None else payable - original,
        currency="IRR",
        payment_url=f"https://pay.example.com/cardpay/p/{payment_id}",
        expires_at="2026-12-19T10:30:00+00:00",
    )


def _envelope(data: dict) -> dict:
    return {"success": True, "data": data}


def _payment_data(**overrides: object) -> dict:
    data = {
        "payment_id": PAY_ID,
        "status": "pending",
        "original_amount": 500_000,
        "token": 47,
        "payable_amount": 500_047,
        "currency": "IRR",
        "payment_url": f"https://pay.example.com/cardpay/p/{PAY_ID}",
        "expires_at": "2026-12-19T10:30:00+00:00",
        "paid_at": None,
    }
    data.update(overrides)
    return data


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        resolve = patch.object(cardpay, "ensure_host_resolves_public", AsyncMock())
        self.resolve = resolve.start()
        self.addCleanup(resolve.stop)

    async def _with(self, handler) -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        patcher = patch.object(cardpay, "_http", return_value=client)
        patcher.start()
        self.addAsyncCleanup(client.aclose)
        self.addCleanup(patcher.stop)

    def _request(self) -> cardpay.CardPayPaymentRequest:
        return cardpay.build_payment_request(
            amount_toman=50_000,
            external_order_id="7",
            description="سفارش #7",
            callback_url="https://bot.test/cb?t=x",
            return_url="https://bot.test/ret?t=x",
            idempotency_key="cardpay:7:aabbccdd",
            bank_card_id=3,
        )

    def _expected_signature(self, request: httpx.Request, path: str) -> str:
        canonical = "\n".join([
            request.method,
            path,
            "",
            hashlib.sha256(request.content).hexdigest(),
            request.headers["x-cardpay-timestamp"],
            request.headers["x-cardpay-nonce"],
        ])
        return hmac.new(SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()

    async def test_create_sends_a_signed_request_with_the_app_relative_path(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(201, json=_envelope(_payment_data()))

        await self._with(handler)
        payment = await cardpay.create_payment(CREDS, self._request())
        sent = seen[0]
        self.assertEqual((sent.method, str(sent.url)), ("POST", f"{BASE}/api/v1/payments"))
        self.assertEqual(sent.headers["x-cardpay-key"], KEY)
        self.assertEqual(sent.headers["idempotency-key"], "cardpay:7:aabbccdd")
        self.assertGreaterEqual(len(sent.headers["x-cardpay-nonce"]), 12)
        # CardPay strips its install folder before checking the signature.
        self.assertEqual(sent.headers["x-cardpay-signature"], self._expected_signature(sent, "/api/v1/payments"))
        body = json.loads(sent.content)
        self.assertEqual((body["amount"], body["external_order_id"], body["bank_card_id"]), (500_000, "7", 3))
        self.assertNotIn(SECRET, sent.content.decode())
        self.assertEqual((payment.payment_id, payment.payable_amount), (PAY_ID, 500_047))

    async def test_verify_is_a_signed_post_for_that_payment(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=_envelope(_payment_data(status="paid")))

        await self._with(handler)
        payment = await cardpay.get_payment(CREDS, PAY_ID)
        path = f"/api/v1/payments/{PAY_ID}/verify"
        self.assertEqual((seen[0].method, seen[0].url.path), ("POST", f"/cardpay{path}"))
        self.assertEqual(seen[0].headers["x-cardpay-signature"], self._expected_signature(seen[0], path))
        self.assertEqual(payment.status, cardpay.STATUS_PAID)

    async def test_a_request_with_two_same_nonces_is_never_sent(self) -> None:
        nonces: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonces.append(request.headers["x-cardpay-nonce"])
            return httpx.Response(200, json=_envelope(_payment_data()))

        await self._with(handler)
        for _ in range(3):
            await cardpay.get_payment(CREDS, PAY_ID)
        self.assertEqual(len(set(nonces)), 3)

    async def test_no_usable_answer_is_unreachable_not_a_refusal(self) -> None:
        answers = [
            httpx.Response(502, text="<html>bad gateway</html>"),
            httpx.Response(200, text="not json"),
            httpx.Response(429, json={"success": False, "error": {"code": "rate_limit_exceeded"}}),
            httpx.Response(409, json={"success": False, "error": {"code": "idempotency_in_progress"}}),
            httpx.Response(200, json={"success": False}),
            httpx.Response(200, json=_envelope({"status": "pending"})),
            httpx.Response(201, json=_envelope(_payment_data(payment_url="http://pay.example.com/p/x"))),
            httpx.Response(302, headers={"location": "https://elsewhere.example/"}),
        ]
        for answer in answers:
            with self.subTest(status=answer.status_code, body=answer.content[:40]):
                await self._with(lambda _request, answer=answer: answer)
                with self.assertRaises(cardpay.CardPayUnreachable):
                    await cardpay.create_payment(CREDS, self._request())

        def timeout(_request):
            raise httpx.ConnectTimeout("slow")

        await self._with(timeout)
        with self.assertRaises(cardpay.CardPayUnreachable):
            await cardpay.create_payment(CREDS, self._request())

    async def test_a_refusal_shows_a_fixed_text_never_cardpay_detail(self) -> None:
        body = {"success": False, "error": {"code": "invalid_api_key", "message": "<b>secret detail</b>"}}
        await self._with(lambda _r: httpx.Response(401, json=body))
        with self.assertRaises(cardpay.CardPayRejected) as caught:
            await cardpay.get_payment(CREDS, PAY_ID)
        self.assertEqual(str(caught.exception), "کلید API درگاه CardPay نامعتبر است.")
        self.assertEqual(caught.exception.code, "invalid_api_key")
        self.assertNotIn("secret", str(caught.exception))

    async def test_a_host_that_resolves_to_a_private_address_is_never_called(self) -> None:
        self.resolve.side_effect = UnsafeUrlError("private")
        called = AsyncMock()
        await self._with(lambda request: called(request) or httpx.Response(200))
        with self.assertRaises(cardpay.CardPayRejected):
            await cardpay.get_payment(CREDS, PAY_ID)
        called.assert_not_called()

    async def test_a_malformed_payment_id_is_never_sent(self) -> None:
        await self._with(lambda _r: httpx.Response(200, json=_envelope(_payment_data())))
        for bad in ("", "PAY_x", "../admin", "PAY_abcdefgh/../../x", PAY_ID + "?q=1"):
            with self.subTest(bad=bad), self.assertRaises(cardpay.CardPayRejected):
                await cardpay.get_payment(CREDS, bad)

    def test_the_shop_address_must_be_public_https_on_the_default_port(self) -> None:
        self.assertEqual(cardpay.normalize_base_url(" https://pay.example.com/cardpay/ "), BASE)
        for bad in (
            "http://pay.example.com",
            "https://127.0.0.1",
            "https://10.0.0.5/cardpay",
            "https://localhost",
            "https://pay.example.com:8443",
            "https://user:pw@pay.example.com",
            "https://pay.example.com/?a=1",
            "https://pay.example.com/#x",
            "https://pay.example.com/api/v1",
            "",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cardpay.normalize_base_url(bad)

    def test_webhook_signature_is_hmac_of_the_raw_body(self) -> None:
        body = b'{"event_id":"evt_1"}'
        good = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        self.assertTrue(cardpay.webhook_signature_valid(secret=SECRET, body=body, signature=good.upper()))
        self.assertFalse(cardpay.webhook_signature_valid(secret=SECRET, body=body + b" ", signature=good))
        self.assertFalse(cardpay.webhook_signature_valid(secret="", body=body, signature=good))
        self.assertFalse(cardpay.webhook_signature_valid(secret=SECRET, body=body, signature=None))

    def test_amounts_are_rial_and_values_are_range_checked(self) -> None:
        self.assertEqual(cardpay.toman_to_rial(1_000), 10_000)
        for bad in (True, 0, 999, 10_000_000_001, 1.5, -5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cardpay.toman_to_rial(bad)  # type: ignore[arg-type]
        self.assertEqual(cardpay.normalize_bank_card_text("۱۲"), "12")
        self.assertEqual(cardpay.normalize_bank_card_text("-"), "")
        for bad in ("abc", "-3", "1.5", "99999999999"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cardpay.normalize_bank_card_text(bad)

    def test_credentials_never_show_the_secret(self) -> None:
        self.assertNotIn(SECRET, repr(CREDS))


class _Db(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.engine = scoped_async_engine()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=101, referral_code="c1", role=Role.USER.value),
                BotUser(id=2, telegram_id=102, referral_code="c2", role=Role.USER.value),
                BotUser(id=5, telegram_id=105, referral_code="s5", role=Role.RESELLER.value),
                BotUser(id=6, telegram_id=106, referral_code="s6", role=Role.RESELLER.value),
            ])
            await session.commit()
            for shop, key, secret in ((None, KEY, SECRET), (5, SHOP_KEY, SHOP_SECRET)):
                for name, value in (
                    (flow.ENABLED_KEY, "1"),
                    (flow.BASE_URL_KEY, BASE),
                    (flow.API_KEY, key),
                    (flow.SECRET_KEY, secret),
                ):
                    await set_setting(session, name, value, reseller_id=shop)
        clear_settings_cache()
        for patcher in (
            patch("app.services.public_https.env_public_base", return_value="https://bot.test"),
            patch("app.services.public_https.https_is_active", return_value=False),
            patch("app.services.payment_settlement.notify_after_settlement", AsyncMock()),
            patch("app.services.notifications.notify_settlement_review", AsyncMock(return_value=1)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        import app.services.notifications as notifications
        import app.services.payment_settlement as settlement_core

        self.delivered = settlement_core.notify_after_settlement
        self.reviewed = notifications.notify_settlement_review
        flow._last_refusal_notice.clear()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def _payment(self, session, *, shop: int | None = None, amount: int = 50_000, user: int = 1) -> Payment:
        payment = Payment(
            user_id=user,
            amount=amount,
            method=PaymentMethod.CARDPAY.value,
            status=PaymentStatus.PENDING.value,
            is_wallet_topup=True,
            wallet_shop_id=shop,
        )
        session.add(payment)
        await session.commit()
        return payment

    async def _checkout(self, session, payment: Payment, *, payment_id: str = PAY_ID) -> PaymentSettlement:
        create = AsyncMock(return_value=_remote(status="pending", payment_id=payment_id))
        with patch.object(cardpay, "create_payment", create):
            await flow.start_cardpay_checkout(session, payment)
        return await self._row(session, payment)

    async def _row(self, session, payment: Payment) -> PaymentSettlement:
        return (
            await session.execute(
                select(PaymentSettlement)
                .where(PaymentSettlement.payment_id == payment.id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()

    async def _verify(self, session, settlement, remote: cardpay.CardPayPayment) -> AsyncMock:
        get = AsyncMock(return_value=remote)
        with patch.object(cardpay, "get_payment", get):
            await flow.verify_cardpay_settlement(session, settlement)
            await flow.deliver_psp_once(session, settlement)
        return get


class CreateTests(_Db):
    async def test_the_request_is_saved_before_the_call_and_replayed_unchanged(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            failing = AsyncMock(side_effect=cardpay.CardPayUnreachable(cardpay.UNREACHABLE_TEXT))
            with patch.object(cardpay, "create_payment", failing), self.assertRaises(cardpay.CardPayUnreachable):
                await flow.start_cardpay_checkout(session, payment)
            row = await self._row(session, payment)
            self.assertEqual(row.status, SettlementStatus.CREATED.value)
            working = AsyncMock(return_value=_remote(status="pending"))
            with patch.object(cardpay, "create_payment", working):
                checkout = await flow.start_cardpay_checkout(session, payment)
        self.assertEqual(failing.await_args.args[1], working.await_args.args[1])
        self.assertEqual(checkout.payable_rial, 500_047)
        self.assertTrue(working.await_args.args[1].callback_url.startswith("https://bot.test/payments/settlement/cardpay/"))

    async def test_an_open_link_is_shown_again_without_a_new_payment(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            await self._checkout(session, payment)
            create = AsyncMock()
            with patch.object(cardpay, "create_payment", create):
                again = await flow.start_cardpay_checkout(session, payment)
        create.assert_not_awaited()
        self.assertEqual(again.payable_rial, 500_047)

    async def test_two_taps_at_once_create_one_remote_payment_request(self) -> None:
        async with self.Session() as first, self.Session() as second:
            payment = await self._payment(first)
            other = await second.get(Payment, payment.id)
            create = AsyncMock(return_value=_remote(status="pending"))
            with patch.object(cardpay, "create_payment", create):
                results = await asyncio.gather(
                    flow.start_cardpay_checkout(first, payment),
                    flow.start_cardpay_checkout(second, other),
                    return_exceptions=True,
                )
        keys = {call.args[1].idempotency_key for call in create.await_args_list}
        self.assertEqual(len(keys), 1)
        self.assertTrue(any(not isinstance(result, Exception) for result in results))

    async def test_after_a_refusal_a_new_attempt_uses_a_new_key_and_staff_hear_why_once(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            refused = AsyncMock(side_effect=cardpay.CardPayRejected(
                "x", status_code=422, code="invalid_bank_card", reason="<b>card 3</b>",
            ))
            for _ in range(2):
                with patch.object(cardpay, "create_payment", refused), self.assertRaises(cardpay.CardPayRejected):
                    await flow.start_cardpay_checkout(session, payment)
            self.assertEqual((await self._row(session, payment)).error_message, "rejected:invalid_bank_card")
            working = AsyncMock(return_value=_remote(status="pending"))
            with patch.object(cardpay, "create_payment", working):
                await flow.start_cardpay_checkout(session, payment)
        self.assertNotEqual(refused.await_args.args[1].idempotency_key, working.await_args.args[1].idempotency_key)
        self.reviewed.assert_awaited_once()
        notice = self.reviewed.await_args.kwargs["reason"]
        self.assertIn("&lt;b&gt;card 3&lt;/b&gt;", notice)
        self.assertNotIn("<b>card 3</b>", notice)

    async def test_an_idempotency_conflict_goes_to_review_not_to_a_new_payment(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            conflict = AsyncMock(side_effect=cardpay.CardPayRejected(
                "x", status_code=409, code=cardpay.IDEMPOTENCY_CONFLICT_CODE,
            ))
            with patch.object(cardpay, "create_payment", conflict), self.assertRaises(ValueError):
                await flow.start_cardpay_checkout(session, payment)
            self.assertEqual((await self._row(session, payment)).error_message, "review:create_conflict")
            create = AsyncMock()
            with patch.object(cardpay, "create_payment", create), self.assertRaises(ValueError):
                await flow.start_cardpay_checkout(session, payment)
        create.assert_not_awaited()
        self.reviewed.assert_awaited_once()

    async def test_a_created_payment_with_another_amount_is_reviewed_not_shown(self) -> None:
        for name, remote in {
            "other base": _remote(status="pending", original=600_000, payable=600_047),
            "no token": _remote(status="pending", payable=500_000),
            "token too large": _remote(status="pending", payable=501_000),
        }.items():
            with self.subTest(name):
                async with self.Session() as session:
                    payment = await self._payment(session)
                    with patch.object(cardpay, "create_payment", AsyncMock(return_value=remote)), \
                            self.assertRaises(ValueError):
                        await flow.start_cardpay_checkout(session, payment)
                    row = await self._row(session, payment)
                self.assertEqual(row.error_message, "review:amount_mismatch")
                self.assertIsNone(flow.checkout_of(row))

    async def test_each_shop_uses_its_own_application(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=5)
            create = AsyncMock(return_value=_remote(status="pending"))
            with patch.object(cardpay, "create_payment", create):
                await flow.start_cardpay_checkout(session, payment)
            creds = create.await_args.args[0]
            self.assertEqual((creds.api_key, creds.secret), (SHOP_KEY, SHOP_SECRET))
            self.assertIn("/tenant/5/", create.await_args.args[1].callback_url)
            with self.assertRaises(ValueError):
                await flow.start_cardpay_checkout(session, payment, reseller_id=6)

    async def test_a_shop_without_a_complete_setup_creates_nothing(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=6)
            create = AsyncMock()
            with patch.object(cardpay, "create_payment", create), self.assertRaises(flow.CardPayNotReady):
                await flow.start_cardpay_checkout(session, payment)
            with self.assertRaises(flow.CardPayNotReady):
                await flow.ensure_gateway_ready(session, 6)
            rows = (await session.execute(select(PaymentSettlement))).scalars().all()
        create.assert_not_awaited()
        self.assertEqual(rows, [])


class SettleTests(_Db):
    async def test_a_matching_paid_payment_settles_and_delivers_once(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            for _ in range(3):  # webhook check, return page reload, poll
                await self._verify(session, row, _remote())
            await session.refresh(payment)
            user = await session.get(BotUser, 1)
        self.assertEqual(row.status, SettlementStatus.SETTLED.value)
        self.assertEqual(payment.status, PaymentStatus.APPROVED.value)
        self.assertEqual(int(user.wallet_balance), 50_000)
        self.delivered.assert_awaited_once()

    async def test_two_checks_at_the_same_time_credit_once(self) -> None:
        async with self.Session() as setup:
            payment = await self._payment(setup)
            row = await self._checkout(setup, payment)
        with patch.object(cardpay, "get_payment", AsyncMock(return_value=_remote())):
            async def check() -> None:
                async with self.Session() as session:
                    settlement = await session.get(PaymentSettlement, row.id)
                    await flow.verify_cardpay_settlement(session, settlement)
                    await flow.deliver_psp_once(session, settlement)

            await asyncio.gather(check(), check(), check())
        async with self.Session() as session:
            user = await session.get(BotUser, 1)
            settled = await session.get(PaymentSettlement, row.id)
        self.assertEqual(int(user.wallet_balance), 50_000)
        self.assertEqual(settled.status, SettlementStatus.SETTLED.value)
        self.delivered.assert_awaited_once()

    async def test_a_paid_payment_that_does_not_match_is_reviewed_never_approved(self) -> None:
        cases = {
            "other payment id": _remote(payment_id="PAY_zzzzzzzzzzzzzzzz"),
            "other base amount": _remote(original=600_000, payable=600_047),
            "no base amount": _remote(original=None),
            "other unique amount": _remote(payable=500_048),
            "no unique amount": _remote(payable=None),
        }
        for name, remote in cases.items():
            with self.subTest(name):
                async with self.Session() as session:
                    payment = await self._payment(session)
                    row = await self._checkout(session, payment)
                    await self._verify(session, row, remote)
                    await session.refresh(payment)
                self.assertEqual(payment.status, PaymentStatus.PENDING.value)
                self.assertTrue(str(row.error_message).startswith("review:"))
                self.assertEqual(row.status, SettlementStatus.FAILED.value)
        self.delivered.assert_not_awaited()

    async def test_manual_review_tells_the_staff_once_and_keeps_watching(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            for _ in range(3):
                await self._verify(session, row, _remote(status="manual_review"))
            self.assertEqual(row.status, SettlementStatus.AWAITING.value)
            self.reviewed.assert_awaited_once()
            await self._verify(session, row, _remote())
        self.assertEqual(row.status, SettlementStatus.SETTLED.value)
        self.delivered.assert_awaited_once()

    async def test_a_late_payment_settles_while_the_payment_still_waits(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            await self._verify(session, row, _remote(status="expired"))
            self.assertEqual(row.status, SettlementStatus.EXPIRED.value)
            with patch.object(cardpay, "get_payment", AsyncMock(return_value=_remote())):
                self.assertEqual(await flow.poll_cardpay_settlements(session), 1)
        self.delivered.assert_awaited_once()

    async def test_a_late_payment_for_a_closed_payment_goes_to_review(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            await self._verify(session, row, _remote(status="expired"))
            payment.status = PaymentStatus.REJECTED.value
            await session.commit()
            await self._verify(session, row, _remote())
        self.assertEqual(row.error_message, "review:late_payment")
        self.reviewed.assert_awaited_once()
        self.delivered.assert_not_awaited()

    async def test_a_canceled_payment_closes_and_a_new_attempt_remembers_the_old_one(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            await self._verify(session, row, _remote(status="canceled"))
            self.assertEqual((row.status, row.error_message), (SettlementStatus.FAILED.value, "closed:canceled"))
            second = "PAY_secondsecondsecond"
            await self._checkout(session, payment, payment_id=second)
            row = await self._row(session, payment)
        self.assertEqual(row.external_ref, second)
        self.assertEqual(json.loads(row.provider_payload)["expired_payments"], [PAY_ID])
        self.reviewed.assert_not_awaited()

    async def test_an_old_attempt_paid_after_it_was_replaced_is_reviewed(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            await self._verify(session, row, _remote(status="expired"))
            await self._checkout(session, payment, payment_id="PAY_secondsecondsecond")
            row = await self._row(session, payment)
            await self._verify(session, row, _remote(status="expired", payment_id="PAY_secondsecondsecond"))

            async def answer(_creds, payment_id: str) -> cardpay.CardPayPayment:
                return _remote(payment_id=payment_id) if payment_id == PAY_ID else _remote(
                    status="expired", payment_id=payment_id
                )

            with patch.object(cardpay, "get_payment", AsyncMock(side_effect=answer)):
                await flow.poll_cardpay_settlements(session)
            row = await self._row(session, payment)
            await session.refresh(payment)
        self.assertEqual(row.error_message, "review:late_payment")
        self.assertEqual(payment.status, PaymentStatus.PENDING.value)
        self.delivered.assert_not_awaited()

    async def test_a_payment_cardpay_does_not_know_goes_to_review(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            missing = AsyncMock(side_effect=cardpay.CardPayRejected(
                "x", status_code=404, code=cardpay.NOT_FOUND_CODE,
            ))
            with patch.object(cardpay, "get_payment", missing):
                await flow.verify_cardpay_settlement(session, row)
        self.assertEqual(row.error_message, "review:unknown_payment")

    async def test_an_unreachable_cardpay_leaves_the_payment_waiting(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            token = json.loads(row.provider_payload)["link_token"]
            with patch.object(cardpay, "get_payment", AsyncMock(side_effect=cardpay.CardPayUnreachable("x"))):
                await flow.handle_cardpay_return(session, settlement_id=row.id, tenant_key=0, token=token)
                self.assertEqual(await flow.poll_cardpay_settlements(session), 0)
        self.assertEqual(row.status, SettlementStatus.AWAITING.value)


class LinkAndWebhookTests(_Db):
    def _signed(self, body: dict, secret: str = SECRET) -> tuple[bytes, str]:
        raw = json.dumps(body).encode()
        return raw, hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()

    async def test_the_return_link_needs_its_shop_and_token(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=5)
            row = await self._checkout(session, payment)
            token = json.loads(row.provider_payload)["link_token"]
            for tenant, given in ((0, token), (6, token), (5, "x" * len(token)), (5, "")):
                with self.subTest(tenant=tenant), self.assertRaises(ValueError):
                    await flow.handle_cardpay_return(session, settlement_id=row.id, tenant_key=tenant, token=given)
            with patch.object(cardpay, "get_payment", AsyncMock(return_value=_remote())) as get:
                await flow.handle_cardpay_return(session, settlement_id=row.id, tenant_key=5, token=token)
                await flow.handle_cardpay_return(session, settlement_id=row.id, tenant_key=5, token=token)
        self.assertEqual(get.await_args.args[0].api_key, SHOP_KEY)
        self.delivered.assert_awaited_once()

    async def test_a_webhook_needs_the_token_and_the_shop_signature(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=5)
            row = await self._checkout(session, payment)
            token = json.loads(row.provider_payload)["link_token"]
            event = {"event_id": "evt_1", "event_type": "payment.paid", "payment": {"payment_id": PAY_ID}}
            body, signature = self._signed(event, SHOP_SECRET)
            with self.assertRaises(ValueError):
                await flow.accept_cardpay_webhook(
                    session, settlement_id=row.id, tenant_key=5, token="y" * len(token), body=body, signature=signature
                )
            for wrong in (self._signed(event, SECRET)[1], "", None):
                with self.subTest(signature=wrong), self.assertRaises(PermissionError):
                    await flow.accept_cardpay_webhook(
                        session, settlement_id=row.id, tenant_key=5, token=token, body=body, signature=wrong
                    )
            due = await flow.accept_cardpay_webhook(
                session, settlement_id=row.id, tenant_key=5, token=token, body=body, signature=signature
            )
        self.assertTrue(due)

    async def test_a_webhook_never_settles_by_itself_and_ignores_other_payments(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
            token = json.loads(row.provider_payload)["link_token"]
            get = AsyncMock(return_value=_remote())
            cases = {
                "created": {"event_type": "payment.created", "payment": {"payment_id": PAY_ID}},
                "another payment": {"event_type": "payment.paid", "payment": {"payment_id": "PAY_otherotherother"}},
                "no payment": {"event_type": "payment.paid"},
            }
            with patch.object(cardpay, "get_payment", get):
                for name, event in cases.items():
                    with self.subTest(name):
                        body, signature = self._signed(event)
                        self.assertFalse(await flow.accept_cardpay_webhook(
                            session, settlement_id=row.id, tenant_key=0, token=token, body=body, signature=signature
                        ))
                body, signature = self._signed({"event_type": "payment.paid", "payment": {"payment_id": PAY_ID, "status": "paid"}})
                self.assertTrue(await flow.accept_cardpay_webhook(
                    session, settlement_id=row.id, tenant_key=0, token=token, body=body, signature=signature
                ))
            await session.refresh(row)
        get.assert_not_awaited()
        self.assertEqual(row.status, SettlementStatus.AWAITING.value)
        self.assertIsNone(row.next_check_at)

    async def test_the_check_after_a_webhook_verifies_and_delivers_once(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            row = await self._checkout(session, payment)
        with patch.object(flow, "SessionLocal", self.Session), \
                patch.object(cardpay, "get_payment", AsyncMock(return_value=_remote())) as get, \
                patch.object(flow, "claim_psp_check_slot", return_value=True):
            await flow.check_after_webhook(row.id)
            await flow.check_after_webhook(row.id)
        async with self.Session() as session:
            settled = await session.get(PaymentSettlement, row.id)
        self.assertEqual(settled.status, SettlementStatus.SETTLED.value)
        self.assertEqual(get.await_count, 1)
        self.delivered.assert_awaited_once()


class CustomerCheckTests(_Db):
    async def test_only_the_payer_in_their_shop_can_check(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session, shop=5)
            row = await self._checkout(session, payment)
            with patch.object(cardpay, "get_payment", AsyncMock(return_value=_remote())) as get:
                for user, shop in ((2, 5), (1, None), (1, 6)):
                    with self.subTest(user=user, shop=shop), self.assertRaises(ValueError):
                        await flow.check_cardpay_payment(session, settlement_id=row.id, user_id=user, shop_id=shop)
                get.assert_not_awaited()
                outcome = await flow.check_cardpay_payment(session, settlement_id=row.id, user_id=1, shop_id=5)
        self.assertEqual(outcome, PspCheckOutcome.SETTLED)

    async def test_the_outcome_follows_cardpay(self) -> None:
        cases = {
            "pending": (_remote(status="pending"), PspCheckOutcome.PENDING),
            "manual_review": (_remote(status="manual_review"), PspCheckOutcome.REVIEW),
            "rejected": (_remote(status="rejected"), PspCheckOutcome.CLOSED),
        }
        for name, (remote, expected) in cases.items():
            with self.subTest(name):
                async with self.Session() as session:
                    payment = await self._payment(session)
                    row = await self._checkout(session, payment)
                    with patch.object(cardpay, "get_payment", AsyncMock(return_value=remote)):
                        outcome = await flow.check_cardpay_payment(
                            session, settlement_id=row.id, user_id=1, shop_id=None
                        )
                self.assertEqual(outcome, expected)


class TopupReuseTests(_Db):
    async def test_an_open_topup_of_the_same_amount_user_and_shop_is_reused(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            await self._checkout(session, payment)
            same = await flow.reusable_cardpay_topup(session, 1, 50_000, shop_id=None)
            other_amount = await flow.reusable_cardpay_topup(session, 1, 60_000, shop_id=None)
            other_shop = await flow.reusable_cardpay_topup(session, 1, 50_000, shop_id=5)
            other_user = await flow.reusable_cardpay_topup(session, 2, 50_000, shop_id=None)
        self.assertEqual((same.id, other_amount, other_shop, other_user), (payment.id, None, None, None))


class EnableCheckTests(_Db):
    async def test_switching_on_needs_https_and_a_complete_application(self) -> None:
        async with self.Session() as session:
            # Shop 6 has nothing saved yet.
            refusal = await flow.cardpay_enable_error(session, {flow.ENABLED_KEY: "1"}, reseller_id=6)
            self.assertIn("CardPay", refusal or "")
            complete = {
                flow.ENABLED_KEY: "1", flow.BASE_URL_KEY: BASE, flow.API_KEY: SHOP_KEY, flow.SECRET_KEY: SHOP_SECRET,
            }
            self.assertIsNone(await flow.cardpay_enable_error(session, complete, reseller_id=6))
            with patch("app.services.public_https.env_public_base", return_value="http://203.0.113.5:9000"):
                self.assertEqual(
                    await flow.cardpay_enable_error(session, complete, reseller_id=6), flow.HTTPS_REQUIRED
                )

    async def test_a_blank_secret_keeps_the_saved_one(self) -> None:
        async with self.Session() as session:
            await set_setting(session, flow.ENABLED_KEY, "0", reseller_id=5)
            clear_settings_cache()
            payload = {flow.ENABLED_KEY: "1", flow.BASE_URL_KEY: BASE, flow.API_KEY: "", flow.SECRET_KEY: ""}
            self.assertIsNone(await flow.cardpay_enable_error(session, payload, reseller_id=5))

    async def test_a_bad_address_or_card_is_refused_even_when_already_on(self) -> None:
        async with self.Session() as session:
            for payload in (
                {flow.BASE_URL_KEY: "http://10.0.0.1/cardpay"},
                {flow.BASE_URL_KEY: BASE, flow.BANK_CARD_KEY: "abc"},
            ):
                with self.subTest(payload=payload):
                    self.assertIsNotNone(await flow.cardpay_enable_error(session, payload, reseller_id=5))
            self.assertIsNone(await flow.cardpay_enable_error(session, {flow.ENABLED_KEY: "1"}, reseller_id=5))


if __name__ == "__main__":
    unittest.main()
