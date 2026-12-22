"""CardPay settlements: create the remote payment, verify it, settle once, notify once.

One settlement row per payment (idempotency key ``cardpay:<payment id>``). Its
``provider_payload`` holds the exact create request (saved before the call, so a retry
replays it unchanged and CardPay's ``Idempotency-Key`` returns the same payment), the
payment CardPay reported, the token of the return/callback links, and the ids of expired
attempts.

Payment truth only comes from a signed status read with the shop's own Application. A
paid payment settles only when its id, the base amount and the unique amount all match
what this row saved; anything else, and any paid payment we cannot settle, goes to the
shop's staff for review instead of being approved or retried blindly.

CardPay delivers its webhooks from inside other requests it is serving (it has no worker),
so the webhook handler never calls CardPay back while answering: it only schedules a check.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Payment, PaymentMethod, PaymentSettlement, PaymentStatus, SettlementStatus
from app.db.session import SessionLocal
from app.services.db_safe import rollback_quiet
from app.services.payment_providers import cardpay
from app.services.payment_settlement import (
    PspCheckOutcome,
    _as_utc,
    _get_by_idem,
    _insert_settlement_race_safe,
    _on,
    _shop_ids_equal,
    claim_psp_check_slot,
    deliver_psp_once,
    psp_poll_delay,
    resolve_payment_shop_owner_id,
    settle_and_approve,
    tenant_key_for,
)
from app.services.public_https import https_public_base
from app.services.users import get_all_settings, get_setting, should_keep_secret_value

logger = logging.getLogger(__name__)

CHANNEL_CARDPAY = "cardpay"
ENABLED_KEY = "pay_cardpay_enabled"
BASE_URL_KEY = "cardpay_base_url"
API_KEY = "cardpay_api_key"
SECRET_KEY = "cardpay_api_secret"
BANK_CARD_KEY = "cardpay_bank_card_id"
# What a customer is told when the shop's gateway setup is incomplete; the cause goes to the log.
CUSTOMER_UNAVAILABLE = "این روش پرداخت موقتاً در دسترس نیست؛ روش دیگری را انتخاب کنید."
HTTPS_REQUIRED = "برای CardPay آدرس عمومی پنل باید https باشد؛ SSL را روی پنل اصلی فعال کنید."

POLL_BATCH = 40
# Expired payments are still read for a while: CardPay's admin may approve a late transfer.
LATE_PAYMENT_WINDOW = timedelta(hours=48)
REUSE_TOPUP_WINDOW = timedelta(hours=1)
MAX_EXPIRED_ATTEMPTS = 5
REVIEW_PREFIX = "review:"
REJECTED_PREFIX = "rejected:"
# CardPay closed the attempt (canceled or rejected by its admin); a new attempt may start.
CLOSED_PREFIX = "closed:"
MAX_WEBHOOK_BODY = 64 * 1024
REVIEW_TITLE = "⚠️ پرداخت CardPay نیاز به بررسی دارد"
REFUSAL_TITLE = "❌ CardPay ساخت پرداخت را نپذیرفت"
REFUSAL_NOTICE_INTERVAL = 30 * 60
_last_refusal_notice: dict[int, float] = {}

REVIEW_REASONS = {
    "manual_review": "CardPay این واریز را «نیاز به بررسی» زده است. در پنل CardPay بررسی و تأییدش کنید؛ ربات بعد از تأیید خودش تحویل می‌دهد.",
    "payment_mismatch": "شناسهٔ پرداختِ تأییدشده در CardPay با این پرداخت یکی نیست. خودکار تأیید نشد.",
    "amount_mismatch": "مبلغ پرداخت در CardPay با مبلغ این پرداخت یکی نیست. خودکار تأیید نشد.",
    "unknown_payment": "CardPay این پرداخت را نمی‌شناسد (Application عوض شده یا پرداخت حذف شده). خودکار تأیید نشد.",
    "late_payment": "پرداخت بعد از پایان مهلت یا بعد از جایگزین شدن با پرداخت تازه تأیید شده است. خودکار تأیید نشد؛ دستی بررسی کنید.",
    "not_settled": "پرداخت در CardPay تأیید شده ولی تأیید خودکار در ربات انجام نشد. دستی بررسی کنید.",
    "create_conflict": "ساخت پرداخت در CardPay با درخواست قبلی همین پرداخت ناسازگار بود. دستی بررسی کنید.",
}

# Failed rows are closed or in review; settled rows are done.
_VERIFIABLE = frozenset(
    {SettlementStatus.CREATED.value, SettlementStatus.AWAITING.value, SettlementStatus.EXPIRED.value}
)
_OPEN = frozenset({SettlementStatus.CREATED.value, SettlementStatus.AWAITING.value, SettlementStatus.SETTLING.value})


class CardPayNotReady(ValueError):
    """The gateway cannot be used until its setup is fixed; customers only see ``CUSTOMER_UNAVAILABLE``."""


@dataclass(frozen=True, slots=True)
class CardPayCheckout:
    """What the payer needs: the link and the exact amount in Rial."""

    settlement_id: int
    payment_url: str
    payable_rial: int


def idem_key_cardpay(payment_id: int) -> str:
    return f"cardpay:{int(payment_id)}"


def _payload(settlement: PaymentSettlement) -> dict[str, Any]:
    try:
        data = json.loads(settlement.provider_payload or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _store(settlement: PaymentSettlement, data: dict[str, Any]) -> None:
    settlement.provider_payload = json.dumps(data, ensure_ascii=False)


def _saved_payment(settlement: PaymentSettlement) -> dict[str, Any]:
    saved = _payload(settlement).get("payment")
    return saved if isinstance(saved, dict) else {}


def checkout_of(settlement: PaymentSettlement) -> CardPayCheckout | None:
    saved = _saved_payment(settlement)
    url = str(saved.get("payment_url") or "")
    payable = saved.get("payable_amount")
    if settlement.status != SettlementStatus.AWAITING.value or not url.startswith("https://") or not payable:
        return None
    return CardPayCheckout(settlement_id=int(settlement.id), payment_url=url, payable_rial=int(payable))


# --- Shop setup ----------------------------------------------------------------------


def _credentials_from_settings(ui: dict) -> cardpay.CardPayCredentials:
    try:
        return cardpay.credentials_from(
            base_url=ui.get(BASE_URL_KEY),
            api_key=ui.get(API_KEY),
            secret=ui.get(SECRET_KEY),
            bank_card_id=ui.get(BANK_CARD_KEY),
        )
    except ValueError as exc:
        raise CardPayNotReady(str(exc)) from None


async def _shop_credentials(session: AsyncSession, shop_owner_id: int | None) -> cardpay.CardPayCredentials:
    ui = await get_all_settings(session, reseller_id=shop_owner_id)
    if not _on(ui.get(ENABLED_KEY)):
        raise CardPayNotReady("درگاه CardPay غیرفعال است")
    return _credentials_from_settings(ui)


async def _shop_secret(session: AsyncSession, shop_owner_id: int | None) -> str:
    """The webhook secret even while the method is off: late webhooks still prove themselves."""
    ui = await get_all_settings(session, reseller_id=shop_owner_id)
    return str(ui.get(SECRET_KEY) or "").strip()


async def ensure_gateway_ready(session: AsyncSession, shop_owner_id: int | None) -> None:
    """Fail before any payment row is created when the shop's gateway cannot work."""
    await _shop_credentials(session, shop_owner_id)
    if not https_public_base():
        raise CardPayNotReady(HTTPS_REQUIRED)


def _effective(payload: dict[str, str], saved: dict, key: str) -> str:
    """A submitted value, or the saved one when the form left a secret blank."""
    if key not in payload or (key in (API_KEY, SECRET_KEY) and should_keep_secret_value(payload.get(key))):
        return str(saved.get(key) or "")
    return str(payload.get(key) or "")


async def cardpay_enable_error(session: AsyncSession, payload: dict[str, str], *, reseller_id: int | None) -> str | None:
    """Why a saved payment tab cannot keep or newly switch CardPay on, or None.

    A malformed address is always refused. Switching the method on also needs the panel's
    https address and a complete Application; a method already on does not block
    unrelated payment settings from being saved.
    """
    submitted_url = str(payload.get(BASE_URL_KEY) or "").strip()
    try:
        if submitted_url:
            cardpay.normalize_base_url(submitted_url)
        cardpay.parse_bank_card_id(payload.get(BANK_CARD_KEY))
    except ValueError as exc:
        return str(exc)
    if str(payload.get(ENABLED_KEY, "")).strip() != "1":
        return None
    if _on(await get_setting(session, ENABLED_KEY, "0", reseller_id=reseller_id)):
        return None
    if not https_public_base():
        return HTTPS_REQUIRED
    saved = await get_all_settings(session, reseller_id=reseller_id)
    values = {key: _effective(payload, saved, key) for key in (BASE_URL_KEY, API_KEY, SECRET_KEY, BANK_CARD_KEY)}
    try:
        _credentials_from_settings(values)
    except CardPayNotReady as exc:
        return f"برای روشن کردن CardPay: {exc}"
    return None


# --- Create ------------------------------------------------------------------------


async def reusable_cardpay_topup(
    session: AsyncSession, user_id: int, amount: int, *, shop_id: int | None
) -> Payment | None:
    """The person's own unpaid top-up of this amount in this shop whose link is still open.

    Tapping the method again shows that link instead of opening one more remote payment.
    """
    since = datetime.now(timezone.utc) - REUSE_TOPUP_WINDOW
    shop = Payment.wallet_shop_id.is_(None) if shop_id is None else Payment.wallet_shop_id == int(shop_id)
    return (
        await session.execute(
            select(Payment)
            .join(PaymentSettlement, PaymentSettlement.payment_id == Payment.id)
            .where(
                Payment.user_id == int(user_id),
                Payment.is_wallet_topup.is_(True),
                shop,
                Payment.method == PaymentMethod.CARDPAY.value,
                Payment.status == PaymentStatus.PENDING.value,
                Payment.amount == int(amount),
                PaymentSettlement.channel == CHANNEL_CARDPAY,
                PaymentSettlement.status == SettlementStatus.AWAITING.value,
                PaymentSettlement.created_at >= since,
            )
            .order_by(Payment.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def start_cardpay_checkout(
    session: AsyncSession,
    payment: Payment,
    *,
    reseller_id: int | None = None,
    description: str = "",
) -> CardPayCheckout:
    """Create or reuse the remote payment of ``payment``; raises ``ValueError`` with a safe text."""
    if payment.status != PaymentStatus.PENDING.value or int(payment.amount) <= 0:
        raise ValueError("این پرداخت قابل شروع نیست")
    shop_owner_id = await resolve_payment_shop_owner_id(session, payment)
    if reseller_id is not None and not _shop_ids_equal(shop_owner_id, int(reseller_id)):
        raise ValueError("پرداخت خارج از محدوده فروشگاه است")
    creds = await _shop_credentials(session, shop_owner_id)
    if not https_public_base():
        raise CardPayNotReady(HTTPS_REQUIRED)
    settlement = await _settlement_for(session, payment, shop_owner_id)
    ready = checkout_of(settlement)
    if ready is not None:
        return ready
    if settlement.status in {SettlementStatus.SETTLING.value, SettlementStatus.SETTLED.value}:
        raise ValueError("این پرداخت قبلاً انجام شده است")
    request = await _saved_or_new_request(session, settlement, payment, creds, description)
    return await _create_remote(session, settlement, creds, request)


async def _settlement_for(session: AsyncSession, payment: Payment, shop_owner_id: int | None) -> PaymentSettlement:
    idem = idem_key_cardpay(int(payment.id))
    existing = await _get_by_idem(session, idem)
    if existing is not None:
        return existing
    return await _insert_settlement_race_safe(
        session,
        PaymentSettlement(
            payment_id=int(payment.id),
            shop_owner_id=shop_owner_id,
            tenant_key=tenant_key_for(shop_owner_id),
            channel=CHANNEL_CARDPAY,
            provider=cardpay.PROVIDER_NAME,
            status=SettlementStatus.CREATED.value,
            amount=int(payment.amount),
            currency="IRT",
            idempotency_key=idem,
        ),
    )


def _may_start_new_attempt(settlement: PaymentSettlement) -> bool:
    if settlement.status == SettlementStatus.EXPIRED.value:
        return True
    error = str(settlement.error_message or "")
    return settlement.status == SettlementStatus.FAILED.value and error.startswith((REJECTED_PREFIX, CLOSED_PREFIX))


async def _saved_or_new_request(
    session: AsyncSession,
    settlement: PaymentSettlement,
    payment: Payment,
    creds: cardpay.CardPayCredentials,
    description: str,
) -> cardpay.CardPayPaymentRequest:
    """Reuse the saved request of an unfinished attempt; start a new attempt otherwise.

    A new attempt is allowed only after CardPay refused or closed the previous one or it
    expired; an attempt in review is never replaced.
    """
    data = _payload(settlement)
    saved = data.get("request")
    if saved and settlement.status == SettlementStatus.CREATED.value:
        return cardpay.CardPayPaymentRequest.from_dict(saved)
    if settlement.status != SettlementStatus.CREATED.value and not _may_start_new_attempt(settlement):
        raise ValueError("این پرداخت در حال بررسی است؛ با پشتیبانی در تماس باشید")
    _archive_attempt(data)
    request = _new_request(settlement, payment, creds, description, data)
    data["request"] = request.to_dict()
    data.pop("payment", None)
    # Saved before the network call, so a crash after it leaves a request to replay.
    if await _swap_attempt(session, settlement, json.dumps(data, ensure_ascii=False)):
        return request
    # Another tap started this attempt first: replay its request instead of making a second payment.
    saved = _payload(settlement).get("request")
    if saved and settlement.status == SettlementStatus.CREATED.value:
        return cardpay.CardPayPaymentRequest.from_dict(saved)
    raise ValueError("پرداخت در حال آماده شدن است؛ چند لحظهٔ دیگر دوباره بزنید")


async def _swap_attempt(session: AsyncSession, settlement: PaymentSettlement, new_payload: str) -> bool:
    """Compare-and-set the attempt: only one caller replaces a given state."""
    old_payload = settlement.provider_payload
    same_payload = (
        PaymentSettlement.provider_payload.is_(None)
        if old_payload is None
        else PaymentSettlement.provider_payload == old_payload
    )
    result = await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id), PaymentSettlement.status == settlement.status, same_payload)
        .values(
            provider_payload=new_payload,
            status=SettlementStatus.CREATED.value,
            external_ref=None,
            checkout_url=None,
            error_message=None,
        )
    )
    await session.commit()
    await session.refresh(settlement)
    return result.rowcount == 1


def _new_request(
    settlement: PaymentSettlement,
    payment: Payment,
    creds: cardpay.CardPayCredentials,
    description: str,
    data: dict[str, Any],
) -> cardpay.CardPayPaymentRequest:
    base = https_public_base()
    if not base:
        raise CardPayNotReady(HTTPS_REQUIRED)
    link_token = secrets.token_urlsafe(24)
    data["link_token"] = link_token
    attempt = secrets.token_hex(4)
    prefix = f"{base}/payments/settlement/cardpay/tenant/{int(settlement.tenant_key)}"
    # Both links stay on the panel host: the return page verifies at once and links to the shop's bot.
    return cardpay.build_payment_request(
        amount_toman=int(payment.amount),
        external_order_id=str(int(payment.id)),
        description=description or f"payment-{int(payment.id)}",
        callback_url=f"{prefix}/callback/{int(settlement.id)}?t={link_token}",
        return_url=f"{prefix}/return/{int(settlement.id)}?t={link_token}",
        idempotency_key=f"cardpay:{int(payment.id)}:{attempt}",
        bank_card_id=creds.bank_card_id,
    )


def _archive_attempt(data: dict[str, Any]) -> None:
    """Remember the replaced payment id: a late payment to it must still reach the staff."""
    payment_id = str((data.get("payment") or {}).get("payment_id") or "")
    if not payment_id:
        return
    expired = [p for p in data.get("expired_payments") or [] if isinstance(p, str)]
    data["expired_payments"] = [*expired, payment_id][-MAX_EXPIRED_ATTEMPTS:]


async def _create_remote(
    session: AsyncSession,
    settlement: PaymentSettlement,
    creds: cardpay.CardPayCredentials,
    request: cardpay.CardPayPaymentRequest,
) -> CardPayCheckout:
    try:
        remote = await cardpay.create_payment(creds, request)
    except cardpay.CardPayRejected as exc:
        await _record_refusal(session, settlement, exc)
        raise
    # CardPayUnreachable propagates: the row stays CREATED with its request for a replay.
    if remote.original_amount != request.amount_rial or not _token_in_range(remote):
        await _send_to_review(session, settlement, "amount_mismatch")
        raise ValueError(REVIEW_REASONS["amount_mismatch"])
    data = _payload(settlement)
    data["payment"] = {
        "payment_id": remote.payment_id,
        "payment_url": remote.payment_url,
        "original_amount": remote.original_amount,
        "payable_amount": remote.payable_amount,
        "expires_at": remote.expires_at,
    }
    _store(settlement, data)
    settlement.external_ref = remote.payment_id
    settlement.checkout_url = remote.payment_url
    settlement.status = SettlementStatus.AWAITING.value
    await session.commit()
    if remote.status != cardpay.STATUS_PENDING:
        # A replayed create can report a payment that already moved on.
        await _act_on(session, settlement, remote)
        if settlement.status == SettlementStatus.SETTLED.value:
            await deliver_psp_once(session, settlement)
            raise ValueError("این پرداخت قبلاً انجام شده است")
        if settlement.status != SettlementStatus.AWAITING.value:
            raise ValueError("این پرداخت دیگر باز نیست؛ دوباره از منو شروع کنید")
    return CardPayCheckout(
        settlement_id=int(settlement.id), payment_url=remote.payment_url, payable_rial=int(remote.payable_amount or 0)
    )


def _token_in_range(remote: cardpay.CardPayPayment) -> bool:
    if remote.payable_amount is None or remote.original_amount is None:
        return False
    return 0 < remote.payable_amount - remote.original_amount <= cardpay.MAX_TOKEN


async def _record_refusal(session: AsyncSession, settlement: PaymentSettlement, exc: cardpay.CardPayRejected) -> None:
    if exc.code == cardpay.IDEMPOTENCY_CONFLICT_CODE:
        await _send_to_review(session, settlement, "create_conflict")
        raise ValueError(REVIEW_REASONS["create_conflict"]) from None
    settlement.status = SettlementStatus.FAILED.value
    settlement.error_message = f"{REJECTED_PREFIX}{exc.code or exc.status_code}"
    await session.commit()
    await _notify_refusal(session, settlement, exc)


# --- Verify and settle ---------------------------------------------------------------


async def verify_cardpay_settlement(session: AsyncSession, settlement: PaymentSettlement) -> PaymentSettlement:
    """Read the payment with the shop's Application and act on it; safe to run any number of times."""
    if settlement.channel != CHANNEL_CARDPAY or settlement.status not in _VERIFIABLE:
        return settlement
    payment_id = str(settlement.external_ref or "")
    if not payment_id:
        return settlement
    creds = await _shop_credentials(session, settlement.shop_owner_id)
    try:
        remote = await cardpay.get_payment(creds, payment_id)
    except cardpay.CardPayRejected as exc:
        if exc.code == cardpay.NOT_FOUND_CODE or exc.status_code == 404:
            await _send_to_review(session, settlement, "unknown_payment")
        return settlement
    await _act_on(session, settlement, remote)
    return settlement


async def _act_on(session: AsyncSession, settlement: PaymentSettlement, remote: cardpay.CardPayPayment) -> None:
    if remote.status == cardpay.STATUS_PAID:
        await _settle_paid(session, settlement, remote)
    elif remote.status == cardpay.STATUS_MANUAL_REVIEW:
        await _send_to_review(session, settlement, "manual_review", keep_open=True)
    elif remote.status == cardpay.STATUS_EXPIRED:
        await _expire(session, settlement)
    elif remote.status in (cardpay.STATUS_CANCELED, cardpay.STATUS_REJECTED):
        await _close(session, settlement, remote.status)


def _mismatch(settlement: PaymentSettlement, remote: cardpay.CardPayPayment) -> str | None:
    """Why a paid payment must not settle this row, or None when everything matches."""
    if remote.payment_id != str(settlement.external_ref or ""):
        return "payment_mismatch"
    stored = _saved_payment(settlement).get("payable_amount")
    if remote.original_amount != int(settlement.amount) * 10:
        return "amount_mismatch"
    if stored is None or remote.payable_amount != int(stored):
        return "amount_mismatch"
    return None


async def _settle_paid(session: AsyncSession, settlement: PaymentSettlement, remote: cardpay.CardPayPayment) -> None:
    reason = _mismatch(settlement, remote)
    if reason is not None:
        await _send_to_review(session, settlement, reason)
        return
    if settlement.status == SettlementStatus.EXPIRED.value:
        # Paid after its window: settle only if the payment still waits for it.
        payment = await session.get(Payment, int(settlement.payment_id))
        if payment is None or payment.status != PaymentStatus.PENDING.value or not await _reopen(session, settlement):
            await _send_to_review(session, settlement, "late_payment")
            return
    try:
        await settle_and_approve(
            session, settlement, expected_amount=int(settlement.amount), external_ref=remote.payment_id
        )
    except ValueError:
        logger.warning("cardpay settle failed settlement=%s", settlement.id, exc_info=True)
        await _send_to_review(session, settlement, "not_settled")


async def _reopen(session: AsyncSession, settlement: PaymentSettlement) -> bool:
    result = await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id), PaymentSettlement.status == SettlementStatus.EXPIRED.value)
        .values(status=SettlementStatus.AWAITING.value, error_message=None)
    )
    await session.commit()
    await session.refresh(settlement)
    return result.rowcount == 1


async def _expire(session: AsyncSession, settlement: PaymentSettlement) -> None:
    await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.id == int(settlement.id),
            PaymentSettlement.status.in_((SettlementStatus.CREATED.value, SettlementStatus.AWAITING.value)),
        )
        .values(status=SettlementStatus.EXPIRED.value)
    )
    await session.commit()
    await session.refresh(settlement)


async def _close(session: AsyncSession, settlement: PaymentSettlement, remote_status: str) -> None:
    """CardPay canceled or rejected the attempt; it can never become paid, so stop reading it."""
    await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id), PaymentSettlement.status.in_(tuple(_VERIFIABLE)))
        .values(status=SettlementStatus.FAILED.value, error_message=f"{CLOSED_PREFIX}{remote_status}")
    )
    await session.commit()
    await session.refresh(settlement)


# --- Review and notices -------------------------------------------------------------


async def _send_to_review(
    session: AsyncSession, settlement: PaymentSettlement, reason: str, *, keep_open: bool = False
) -> None:
    """Hand the payment to the shop's staff, once per reason; never approve it here.

    ``keep_open`` leaves the row polled (CardPay may still settle it, as with
    ``manual_review``); otherwise it is closed as failed so nothing retries it.
    """
    marker = f"{REVIEW_PREFIX}{reason}"
    values: dict[str, Any] = {"error_message": marker}
    if not keep_open:
        values["status"] = SettlementStatus.FAILED.value
    claimed = await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.id == int(settlement.id),
            PaymentSettlement.status != SettlementStatus.SETTLED.value,
            or_(PaymentSettlement.error_message.is_(None), PaymentSettlement.error_message != marker),
        )
        .values(**values)
    )
    await session.commit()
    await session.refresh(settlement)
    if claimed.rowcount == 1:
        await _notify_staff(session, settlement, REVIEW_REASONS[reason], title=REVIEW_TITLE, can_recheck=keep_open)


async def _notify_staff(
    session: AsyncSession, settlement: PaymentSettlement, text: str, *, title: str, can_recheck: bool = False
) -> None:
    # Local import: notifications pulls in bot keyboards, which import payment modules.
    from app.services.notifications import notify_settlement_review

    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is None:
        return
    try:
        await notify_settlement_review(
            session, payment, shop_id=settlement.shop_owner_id, reason=text, title=title,
            recheck_settlement_id=int(settlement.id) if can_recheck else None,
        )
    except Exception:
        # The marker is saved on the settlement; the staff queue still shows the payment.
        logger.warning("cardpay staff notice failed settlement=%s", settlement.id, exc_info=True)


def _refusal_notice_due(tenant_key: int) -> bool:
    """At most one refusal notice per shop per window, so a broken setup does not flood staff."""
    now = time.monotonic()
    last = _last_refusal_notice.get(tenant_key)
    if last is not None and now - last < REFUSAL_NOTICE_INTERVAL:
        return False
    _last_refusal_notice[tenant_key] = now
    return True


async def _notify_refusal(session: AsyncSession, settlement: PaymentSettlement, exc: cardpay.CardPayRejected) -> None:
    """Tell the shop's staff why CardPay refused to create the payment; customers keep the fixed text."""
    if not _refusal_notice_due(int(settlement.tenant_key)):
        return
    reason = html.escape(exc.reason or "بدون توضیح")
    code = html.escape(exc.code or str(exc.status_code))
    text = (
        f"پاسخ CardPay ({code}): <code>{reason}</code>\n\n"
        "هیچ پرداختی ساخته نشد و مبلغی کسر نشده است. آدرس، کلیدها، کارت مقصد و دامنه‌های مجاز "
        "Application را در CardPay بررسی کنید."
    )
    await _notify_staff(session, settlement, text, title=REFUSAL_TITLE)


# --- Callback / return links ---------------------------------------------------------


def link_token_matches(settlement: PaymentSettlement, token: str | None) -> bool:
    expected = str(_payload(settlement).get("link_token") or "")
    got = (token or "").strip()
    return bool(expected) and len(expected) == len(got) and hmac.compare_digest(expected, got)


async def _linked_settlement(
    session: AsyncSession, *, settlement_id: int, tenant_key: int, token: str
) -> PaymentSettlement:
    settlement = await session.get(PaymentSettlement, int(settlement_id))
    if (
        settlement is None
        or settlement.channel != CHANNEL_CARDPAY
        or int(settlement.tenant_key) != int(tenant_key)
        or not link_token_matches(settlement, token)
    ):
        raise ValueError("تسویه یافت نشد")
    return settlement


async def handle_cardpay_return(
    session: AsyncSession, *, settlement_id: int, tenant_key: int, token: str
) -> PaymentSettlement:
    """The payer's return link: right shop and token, then verify with CardPay and deliver once."""
    settlement = await _linked_settlement(session, settlement_id=settlement_id, tenant_key=tenant_key, token=token)
    try:
        await verify_cardpay_settlement(session, settlement)
    except (cardpay.CardPayError, ValueError):
        logger.info("cardpay return could not verify settlement=%s now", settlement.id)
    await deliver_psp_once(session, settlement)
    return settlement


async def accept_cardpay_webhook(
    session: AsyncSession, *, settlement_id: int, tenant_key: int, token: str, body: bytes, signature: str | None
) -> bool:
    """Check a webhook's link token and signature; True when a status check should follow.

    The body is only a hint: nothing in it is trusted beyond naming this row's payment.
    The row is marked due so the poller re-reads it even if the follow-up check is lost.
    """
    settlement = await _linked_settlement(session, settlement_id=settlement_id, tenant_key=tenant_key, token=token)
    secret = await _shop_secret(session, settlement.shop_owner_id)
    if not cardpay.webhook_signature_valid(secret=secret, body=body, signature=signature):
        raise PermissionError("bad signature")
    try:
        event = json.loads(body)
    except ValueError:
        return False
    remote = event.get("payment") if isinstance(event, dict) else None
    if not isinstance(remote, dict) or str(remote.get("payment_id") or "") != str(settlement.external_ref or ""):
        # A webhook for an earlier attempt, or one sent before the create answer was saved.
        return False
    if str(event.get("event_type") or "") == "payment.created" or settlement.status not in _VERIFIABLE:
        return False
    await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id))
        .values(next_check_at=None, updated_at=PaymentSettlement.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return True


async def check_after_webhook(settlement_id: int) -> None:
    """Verify one row after the webhook answer was sent; runs outside the request's session."""
    if not claim_psp_check_slot(int(settlement_id)):
        return
    async with SessionLocal() as session:
        try:
            settlement = await session.get(PaymentSettlement, int(settlement_id))
            if settlement is None:
                return
            await verify_cardpay_settlement(session, settlement)
            await deliver_psp_once(session, settlement)
        except (cardpay.CardPayError, ValueError):
            logger.info("cardpay webhook check skipped settlement=%s", settlement_id)
        except Exception:
            logger.exception("cardpay webhook check failed settlement=%s", settlement_id)
            await rollback_quiet(session)


# --- Customer «بررسی پرداخت» -------------------------------------------------------


async def check_cardpay_payment(
    session: AsyncSession, *, settlement_id: int, user_id: int, shop_id: int | None
) -> PspCheckOutcome:
    """Re-verify the customer's own CardPay payment now, as the poller would."""
    settlement = await session.get(PaymentSettlement, int(settlement_id))
    payment = await session.get(Payment, int(settlement.payment_id)) if settlement else None
    if (
        settlement is None
        or payment is None
        or settlement.channel != CHANNEL_CARDPAY
        or int(payment.user_id) != int(user_id)
        or not _shop_ids_equal(settlement.shop_owner_id, shop_id)
    ):
        raise ValueError("این پرداخت پیدا نشد")
    try:
        await verify_cardpay_settlement(session, settlement)
    except (cardpay.CardPayError, ValueError):
        logger.info("cardpay check not verified yet settlement=%s", settlement.id)
        await session.refresh(settlement)
    if settlement.status == SettlementStatus.SETTLED.value:
        await deliver_psp_once(session, settlement)
        return PspCheckOutcome.SETTLED
    if str(settlement.error_message or "").startswith(REVIEW_PREFIX):
        return PspCheckOutcome.REVIEW
    if settlement.status in _OPEN:
        return PspCheckOutcome.PENDING
    return PspCheckOutcome.CLOSED


# --- Background poll -----------------------------------------------------------------


async def poll_cardpay_settlements(session: AsyncSession, *, limit: int = POLL_BATCH) -> int:
    """Re-read open payments and recently expired ones that are due; deliver what settled.

    Never-checked rows come first, then the oldest due. Each read pushes the row back by
    its age (``psp_poll_delay``), so expired or abandoned payments cannot fill every batch
    ahead of a new one. Returns the count settled.
    """
    now = datetime.now(timezone.utc)
    since = now - LATE_PAYMENT_WINDOW
    rows = (
        await session.execute(
            select(PaymentSettlement)
            .where(
                PaymentSettlement.channel == CHANNEL_CARDPAY,
                PaymentSettlement.external_ref.is_not(None),
                or_(
                    PaymentSettlement.status == SettlementStatus.AWAITING.value,
                    (PaymentSettlement.status == SettlementStatus.EXPIRED.value)
                    & (PaymentSettlement.updated_at >= since),
                ),
                or_(PaymentSettlement.next_check_at.is_(None), PaymentSettlement.next_check_at <= now),
            )
            .order_by(
                case((PaymentSettlement.next_check_at.is_(None), 0), else_=1),
                PaymentSettlement.next_check_at.asc(),
                PaymentSettlement.id.asc(),
            )
            .limit(max(1, min(100, int(limit))))
        )
    ).scalars().all()
    settled = 0
    for settlement in rows:
        await _schedule_next_check(session, settlement, now=now)
        if await _poll_one(session, settlement):
            settled += 1
    return settled


async def _schedule_next_check(session: AsyncSession, settlement: PaymentSettlement, *, now: datetime) -> None:
    """Commit the next read time before the API call.

    An expired payment's age counts from its expiry (``updated_at``), which this write
    keeps unchanged so the late-payment window still ends on time.
    """
    expired = settlement.status == SettlementStatus.EXPIRED.value
    since = _as_utc(settlement.updated_at if expired else settlement.created_at) or now
    await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id))
        .values(next_check_at=now + psp_poll_delay(now - since), updated_at=PaymentSettlement.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _poll_one(session: AsyncSession, settlement: PaymentSettlement) -> bool:
    try:
        await verify_cardpay_settlement(session, settlement)
        if settlement.status == SettlementStatus.EXPIRED.value:
            await _check_expired_attempts(session, settlement)
        await deliver_psp_once(session, settlement)
    except (cardpay.CardPayError, ValueError):
        logger.info("cardpay poll skipped settlement=%s", settlement.id)
        return False
    except Exception:
        logger.exception("cardpay poll failed settlement=%s", settlement.id)
        await rollback_quiet(session)
        return False
    return settlement.status == SettlementStatus.SETTLED.value


async def _check_expired_attempts(session: AsyncSession, settlement: PaymentSettlement) -> None:
    """An earlier attempt paid after a new one replaced it is never settled, only reviewed."""
    creds = await _shop_credentials(session, settlement.shop_owner_id)
    for payment_id in _payload(settlement).get("expired_payments") or []:
        try:
            remote = await cardpay.get_payment(creds, str(payment_id))
        except cardpay.CardPayError:
            continue
        if remote.status == cardpay.STATUS_PAID:
            await _send_to_review(session, settlement, "late_payment")
            return
