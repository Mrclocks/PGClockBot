"""Payment Settlement Core — additive, fail-closed, tenant-isolated, idempotent.

Channels:
  - psp: Iranian/online gateway (mock gated by env / zarinpal / sunpay / …)
  - card_auto: signed webhook from card-confirm providers (per-tenant secret)
  - bbc: BezanBeCard card-to-card match (see ``bbc_settlement``)

Existing wallet / card+receipt / gateway-link / crypto / stars paths are untouched.
Success always ends in ``approve_payment`` — settlement becomes SETTLED only after approve.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pasarguard import failure_text
from app.config import get_settings
from app.services.pg_read_resilience import outside_web_read_budget
from app.services.db_safe import rollback_quiet
from app.services.deposit_ledger import CONFIRMED_BY_BANK
from app.db.models import (
    BotUser,
    Order,
    Payment,
    PaymentSettlement,
    PaymentStatus,
    SettlementStatus,
)
from app.services.delivery_recovery_policy import is_delivered
from app.services.orders import DeliveryAttempt, approve_payment
from app.services.shop_scope import payment_shop_id
from app.services import crypto_rates
from app.services.payment_providers import get_psp_adapter
from app.services.payment_providers.nowpayments import PRICE_USD_KEY, usd_price_for
from app.services.psp_gateways import PspGateway, choose_psp_gateway, find_psp_gateway
from app.services.payment_providers.base import Card, CheckoutRequest, VerifyResult
from app.services.payment_providers.card_auto import (
    parse_card_auto_event,
    verify_signature,
)
from app.services.psp_settlement_review import (
    REVIEW_IN_PROGRESS_MESSAGE,
    is_in_review,
    merge_verify_details,
    send_to_review,
    unusable_payment_reason,
)
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

CHANNEL_PSP = "psp"
_PSP_STORED_REF_ONLY = frozenset(
    {"tonpays", "tetraminator", "blupal", "abangateway", "nowpayments", "cubepay", "variza", "atlaspay"}
)
_PSP_REQUIRES_HTTPS = frozenset(
    {"sunpay", "tonpays", "tetraminator", "abangateway", "nowpayments", "cubepay", "variza"}
)
_PSP_POLLABLE = frozenset(
    {
        "sunpay",
        "zarinpal",
        "tonpays",
        "tetraminator",
        "blupal",
        "aqayepardakht",
        "abangateway",
        "nowpayments",
        "cubepay",
        "atlaspay",
    }
)
# Providers that send no return address, so checkout does not need a public base URL.
_PSP_WITHOUT_RETURN_URL = frozenset({"mock", "blupal", "atlaspay"})
# Providers whose verify compares the order id we sent (saved as ``merchant_ref``).
_PSP_ECHO_MERCHANT_REF = frozenset({"tonpays", "nowpayments", "cubepay"})
# Providers whose verify reads only the stored invoice id, so polling sends no params.
_PSP_POLL_WITHOUT_PARAMS = frozenset(
    {"tetraminator", "blupal", "aqayepardakht", "abangateway", "cubepay", "atlaspay"}
)
CHANNEL_CARD_AUTO = "card_auto"
CHANNEL_BBC = "bbc"
BBC_PROVIDER = "bezanbecard"

# Shown on the Telegram PSP checkout message (above the open-gateway button).
# Browser return to the panel domain often fails when the payer has VPN off
# for the Iranian bank gateway — the bot + settlement poller are the real path.
PSP_VPN_NOTICE = "⚠️ برای ورود به درگاه، VPN خود را خاموش کنید."
PSP_BOT_RETURN_NOTICE = (
    "✅ بعد از پرداخت موفق، صفحهٔ درگاه را ببندید و به همین چت ربات برگردید. "
    "تأیید و تحویل خودکار است؛ لازم نیست منتظر باز شدن صفحهٔ سایت بمانید."
)


def with_psp_checkout_guidance(body: str) -> str:
    """Append VPN + bot-primary return guidance once (works with custom templates)."""
    text = (body or "").rstrip()
    extras: list[str] = []
    if PSP_VPN_NOTICE not in text:
        extras.append(PSP_VPN_NOTICE)
    if PSP_BOT_RETURN_NOTICE not in text:
        extras.append(PSP_BOT_RETURN_NOTICE)
    if not extras:
        return text
    suffix = "\n\n".join(extras)
    return f"{text}\n\n{suffix}" if text else suffix


def with_psp_vpn_notice(body: str) -> str:
    """Backward-compatible alias for ``with_psp_checkout_guidance``."""
    return with_psp_checkout_guidance(body)

_OPEN_STATUSES = (
    SettlementStatus.CREATED.value,
    SettlementStatus.AWAITING.value,
    SettlementStatus.SETTLING.value,
)


def _public_base() -> str:
    cfg = get_settings()
    return (cfg.public_base_url or cfg.webhook_url or "").rstrip("/")


# Telegram button: gateway page (default, like 0.4.27) or panel /go/ hop.
PSP_CHECKOUT_LINK_DIRECT = "direct"
PSP_CHECKOUT_LINK_PANEL = "panel"


def normalize_psp_checkout_link_mode(raw: str | None) -> str:
    """``direct`` (default) or ``panel``; unknown values fall back to direct."""
    mode = str(raw or "").strip().lower()
    if mode in {PSP_CHECKOUT_LINK_PANEL, "go", "panel_go"}:
        return PSP_CHECKOUT_LINK_PANEL
    return PSP_CHECKOUT_LINK_DIRECT


def _panel_go_checkout_url(settlement: PaymentSettlement) -> str:
    """Panel-hosted ``/go/`` so referrer host matches the PSP callback host."""
    raw = (settlement.checkout_url or "").strip()
    token = (settlement.checkout_token or "").strip()
    if not raw or not token or int(getattr(settlement, "id", 0) or 0) <= 0:
        return raw
    try:
        from app.services.public_https import https_public_base

        base = https_public_base() or _public_base()
    except Exception:
        base = _public_base()
    base = (base or "").rstrip("/")
    if not base.startswith("http://") and not base.startswith("https://"):
        return raw
    from urllib.parse import quote

    return (
        f"{base}/payments/settlement/go/{int(settlement.id)}"
        f"?t={quote(token, safe='')}"
    )


def public_checkout_button_url(
    settlement: PaymentSettlement,
    *,
    ui: dict[str, str] | None = None,
    mode: str | None = None,
) -> str:
    """Telegram «ورود به درگاه» URL.

    Default ``psp_checkout_link_mode=direct`` shows the PSP page
    (e.g. ``payment.….ir/pay/…``). Set mode to ``panel`` to hop via panel
    ``/go/`` when Shaparak needs matching referrer/callback hosts.
    """
    chosen = normalize_psp_checkout_link_mode(
        mode if mode is not None else (ui or {}).get("psp_checkout_link_mode")
    )
    if chosen == PSP_CHECKOUT_LINK_PANEL:
        return _panel_go_checkout_url(settlement)
    return (settlement.checkout_url or "").strip()


def _on(val: str | None) -> bool:
    return str(val or "").strip().lower() in {"1", "true", "yes", "on"}


def callback_indicates_user_abort(callback_params: dict[str, Any]) -> bool:
    """True when the browser return clearly means the payer left without paying.

    Missing flags are NOT an abort (and must not burn the settlement either —
    see complete_psp_return). Used for messaging / tests only.
    """
    if not callback_params:
        return False
    # Zarinpal-style Status=OK / NOK; Aqayepardakht sends status=1 / 0.
    status = str(
        callback_params.get("Status") or callback_params.get("status") or ""
    ).strip().upper()
    if status and status not in {"OK", "PAID", "SUCCESS", "1"}:
        return True
    # SunPay-style success=1 / 0 (only when the key is present)
    if "success" in callback_params:
        raw = callback_params.get("success")
        if raw is True:
            return False
        if raw is False:
            return True
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return int(raw) != 1
        text = str(raw).strip().lower()
        if text in {"1", "true", "yes", "ok", "success"}:
            return False
        return True
    return False


def callback_invoice_matches_settlement(
    callback_params: dict[str, Any], *, settlement_id: int
) -> None:
    """When the gateway echoes invoice_id, it must equal our settlement row id."""
    if "invoice_id" not in callback_params:
        return
    raw = callback_params.get("invoice_id")
    if raw is None or str(raw).strip() == "":
        return
    if isinstance(raw, bool):
        raise ValueError("شناسه فاکتور نامعتبر است")
    try:
        invoice_id = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("شناسه فاکتور نامعتبر است") from exc
    if invoice_id != int(settlement_id):
        raise ValueError("شناسه فاکتور با تسویه هم‌خوانی ندارد")


def settlement_mock_allowed() -> bool:
    """Mock settle is OFF by default. Enable only via ALLOW_SETTLEMENT_MOCK=1."""
    try:
        return bool(get_settings().allow_settlement_mock)
    except Exception:
        return False


def _shop_ids_equal(a: int | None, b: int | None) -> bool:
    return (a if a is not None else None) == (b if b is not None else None)


def tenant_key_for(shop_owner_id: int | None) -> int:
    return int(shop_owner_id) if shop_owner_id is not None else 0


def idem_key_psp(payment_id: int) -> str:
    return f"psp:{int(payment_id)}"


def idem_key_card_auto(payment_id: int) -> str:
    return f"cardauto:{int(payment_id)}"


def idem_key_bbc(payment_id: int) -> str:
    return f"bbc:{int(payment_id)}"


async def resolve_payment_shop_owner_id(
    session: AsyncSession, payment: Payment
) -> int | None:
    """Tenant of a payment for settlement keys / HMAC.

    Order payments use ``order.reseller_id``. Wallet top-ups use the shop
    captured at creation (``payment.wallet_shop_id``) — never sticky
    ``user.reseller_id``, which let a shop webhook mint platform balance.
    """
    if payment.is_wallet_topup:
        wid = getattr(payment, "wallet_shop_id", None)
        return int(wid) if wid else None
    if payment.order_id:
        order = await session.get(Order, int(payment.order_id))
        if order and order.reseller_id:
            return int(order.reseller_id)
        return None
    return None


async def assert_payment_in_shop(
    session: AsyncSession,
    payment: Payment,
    *,
    shop_owner_id: int | None,
) -> None:
    actual = await resolve_payment_shop_owner_id(session, payment)
    if not _shop_ids_equal(actual, shop_owner_id):
        raise ValueError("پرداخت خارج از محدوده فروشگاه است")


async def _get_by_idem(
    session: AsyncSession, key: str
) -> PaymentSettlement | None:
    return (
        await session.execute(
            select(PaymentSettlement)
            .where(PaymentSettlement.idempotency_key == key)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _get_open_for_payment_channel(
    session: AsyncSession, *, payment_id: int, channel: str
) -> PaymentSettlement | None:
    return (
        await session.execute(
            select(PaymentSettlement)
            .where(
                PaymentSettlement.payment_id == int(payment_id),
                PaymentSettlement.channel == channel,
                PaymentSettlement.status.in_(_OPEN_STATUSES),
            )
            .order_by(PaymentSettlement.id.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def _embed_mock_token(checkout_url: str, token: str) -> str:
    parts = urlsplit(checkout_url)
    q = dict(parse_qsl(parts.query, keep_blank_values=True))
    q["token"] = token
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


async def _await_open_settlement(
    session: AsyncSession,
    *,
    idem: str,
    payment_id: int,
    channel: str,
    require_checkout_url: bool = False,
    attempts: int = 80,
    delay_s: float = 0.05,
) -> PaymentSettlement | None:
    """Poll for the winner row after a lost insert race (same DB, other session)."""
    for _ in range(max(1, attempts)):
        raced = await _get_by_idem(session, idem) or await _get_open_for_payment_channel(
            session, payment_id=payment_id, channel=channel
        )
        if raced is None:
            await asyncio.sleep(delay_s)
            continue
        if raced.status == SettlementStatus.FAILED.value:
            return raced
        if raced.status == SettlementStatus.SETTLED.value:
            return raced
        if raced.status == SettlementStatus.SETTLING.value:
            return raced
        if require_checkout_url:
            if raced.status == SettlementStatus.AWAITING.value and (raced.checkout_url or "").strip():
                return raced
        elif raced.status in _OPEN_STATUSES or raced.status == SettlementStatus.AWAITING.value:
            return raced
        await asyncio.sleep(delay_s)
    raced = await _get_by_idem(session, idem) or await _get_open_for_payment_channel(
        session, payment_id=payment_id, channel=channel
    )
    if raced is None:
        return None
    if require_checkout_url:
        if raced.status == SettlementStatus.AWAITING.value and (raced.checkout_url or "").strip():
            return raced
        if raced.status in {
            SettlementStatus.FAILED.value,
            SettlementStatus.SETTLING.value,
            SettlementStatus.SETTLED.value,
        }:
            return raced
        return None
    return raced


async def _insert_settlement_race_safe(
    session: AsyncSession, settlement: PaymentSettlement
) -> PaymentSettlement:
    """INSERT with SAVEPOINT — on conflict return the winning row (no full rollback)."""
    try:
        async with session.begin_nested():
            session.add(settlement)
            await session.flush()
        return settlement
    except IntegrityError:
        # SAVEPOINT rollback may already detach the failed instance.
        if settlement in session:
            session.expunge(settlement)
        idem = settlement.idempotency_key
        payment_id = int(settlement.payment_id)
        channel = str(settlement.channel)
        raced = await _get_by_idem(session, idem)
        if raced is None:
            raced = await _get_open_for_payment_channel(
                session, payment_id=payment_id, channel=channel
            )
        if raced is None:
            # Peer may still hold an uncommitted insert — poll briefly.
            raced = await _await_open_settlement(
                session,
                idem=idem,
                payment_id=payment_id,
                channel=channel,
                require_checkout_url=False,
            )
        if raced is None:
            # The unique-key conflict is the expected race; the customer gets the retry message only.
            raise ValueError("ساخت تسویه همزمان ناموفق بود — دوباره تلاش کنید") from None
        return raced


def _checkout_to_keep(existing: PaymentSettlement) -> bool:
    """True when the existing attempt is returned as is instead of a new link."""
    if is_in_review(existing):
        # A paid attempt waits for staff; a new link must not overwrite its record.
        raise ValueError(REVIEW_IN_PROGRESS_MESSAGE)
    if existing.status in {SettlementStatus.SETTLED.value, SettlementStatus.SETTLING.value}:
        return True
    return existing.status == SettlementStatus.AWAITING.value and bool(
        (existing.checkout_url or "").strip()
    )


def _checkout_gateway(ui: dict, gateway_id: str | None) -> PspGateway:
    gateway = choose_psp_gateway(ui, gateway_id)
    if gateway.provider == "mock" and not settlement_mock_allowed():
        raise ValueError(
            "درگاه mock فقط با ALLOW_SETTLEMENT_MOCK=1 فعال است — provider را zarinpal یا sunpay بگذارید"
        )
    return gateway


class PspGatewayMissingError(ValueError):
    """The gateway that created this checkout was removed or changed provider."""


def _verify_gateway(ui: dict, settlement: PaymentSettlement) -> PspGateway:
    """The gateway the checkout was created on; verifying with another merchant is never safe."""
    gateway = find_psp_gateway(ui, settlement.gateway_id)
    if gateway is None or gateway.provider != settlement.provider:
        logger.warning(
            "psp verify: gateway %s of settlement %s was removed or changed provider",
            settlement.gateway_id,
            settlement.id,
        )
        raise PspGatewayMissingError("درگاه این پرداخت در تنظیمات فروشگاه پیدا نشد")
    return gateway


async def _checkout_metadata(
    session: AsyncSession, payment: Payment, provider: str, provider_metadata: dict[str, str]
) -> dict[str, int | str]:
    metadata: dict[str, int | str] = {"payment_id": int(payment.id), **provider_metadata}
    if provider in {"atlaspay", "tonpays"}:
        # Receipt ownership must come from the payer, never from request data.
        buyer = await session.scalar(select(BotUser.telegram_id).where(BotUser.id == payment.user_id))
        metadata["telegram_id"] = int(buyer or 0)
    return metadata


async def create_psp_checkout(
    session: AsyncSession,
    payment: Payment,
    *,
    reseller_id: int | None = None,
    description: str = "",
    gateway_id: str | None = None,
) -> PaymentSettlement:
    row, _ = await create_psp_checkout_with_details(
        session, payment, reseller_id=reseller_id, description=description, gateway_id=gateway_id
    )
    return row


# How long a new PSP attempt without its link belongs to the request that created it. Longer
# than any provider call (their clients time out at 20 s), so a live attempt is never taken
# over, while one left behind by a crash is reused once this has passed.
PSP_CHECKOUT_LEASE = timedelta(seconds=60)
RACED_CHECKOUT_MESSAGE = "ساخت تسویه همزمان ناموفق بود — دوباره تلاش کنید"


@dataclass(frozen=True, slots=True)
class _PspCheckoutFields:
    shop_owner_id: int | None
    provider: str
    gateway_id: str
    amount: int


async def _take_over_psp_settlement(
    session: AsyncSession, existing: PaymentSettlement, fields: _PspCheckoutFields
) -> PaymentSettlement | None:
    """Claim a failed or abandoned PSP attempt for a new link; None while another request owns it.

    The claim matches the row as it was read, so of two requests that read the same attempt
    only one wins, and a fresh attempt still waiting for its link is left to its creator.
    """
    seen_updated_at = existing.updated_at
    still_creating = (PaymentSettlement.status == SettlementStatus.CREATED.value) & (
        PaymentSettlement.updated_at > func.now() - PSP_CHECKOUT_LEASE
    )
    claimed = await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.id == int(existing.id),
            PaymentSettlement.status == existing.status,
            PaymentSettlement.updated_at.is_(None)
            if seen_updated_at is None
            else PaymentSettlement.updated_at == seen_updated_at,
            ~still_creating,
        )
        .values(
            shop_owner_id=fields.shop_owner_id,
            tenant_key=tenant_key_for(fields.shop_owner_id),
            provider=fields.provider,
            gateway_id=fields.gateway_id,
            amount=fields.amount,
            status=SettlementStatus.CREATED.value,
            error_message=None,
            external_ref=None,
            checkout_url=None,
            provider_payload=None,
            settled_at=None,
            checkout_token=secrets.token_urlsafe(24),
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        return None
    await session.refresh(existing)
    return existing


async def _await_raced_psp_checkout(
    session: AsyncSession, *, idem: str, payment_id: int
) -> tuple[PaymentSettlement, Card | None]:
    """The attempt another request is creating, once it has its link (or has ended)."""
    raced = await _await_open_settlement(
        session, idem=idem, payment_id=payment_id, channel=CHANNEL_PSP, require_checkout_url=True
    )
    if raced is None:
        raise ValueError(RACED_CHECKOUT_MESSAGE)
    if raced.status in {
        SettlementStatus.FAILED.value, SettlementStatus.SETTLING.value, SettlementStatus.SETTLED.value,
    }:
        return raced, None
    if (raced.checkout_url or "").strip():
        return raced, None
    raise ValueError(RACED_CHECKOUT_MESSAGE)


async def create_psp_checkout_with_details(
    session: AsyncSession,
    payment: Payment,
    *,
    reseller_id: int | None = None,
    description: str = "",
    gateway_id: str | None = None,
) -> tuple[PaymentSettlement, Card | None]:
    """Create or reuse the single open PSP settlement for this payment (race-safe).

    ``gateway_id`` picks one of the shop's enabled gateways (the first when omitted). An
    open checkout that already has a link is returned as is, whichever gateway it uses:
    the customer may already be paying it.
    """
    if payment.status != PaymentStatus.PENDING.value:
        raise ValueError("پرداخت قابل شروع درگاه نیست")
    if int(payment.amount) <= 0:
        raise ValueError("مبلغ نامعتبر")

    shop_owner_id = await resolve_payment_shop_owner_id(session, payment)
    if reseller_id is not None and not _shop_ids_equal(shop_owner_id, int(reseller_id)):
        raise ValueError("پرداخت خارج از محدوده فروشگاه است")

    ui = await get_all_settings(session, reseller_id=shop_owner_id)
    if not _on(ui.get("pay_psp_enabled")):
        raise ValueError("پرداخت درگاه API غیرفعال است")

    gateway = _checkout_gateway(ui, gateway_id)
    provider = gateway.provider
    provider_metadata = _provider_checkout_metadata(
        provider, ui, shop_owner_id=shop_owner_id, toman=int(payment.amount)
    )

    # These providers require a public https callback (same as BezanBeCard).
    # Zarinpal/mock keep the previous env-based base (http allowed for local/mock).
    if provider in _PSP_REQUIRES_HTTPS:
        from app.services.public_https import https_public_base
        from app.services.payment_providers.sunpay import CUSTOMER_UNAVAILABLE

        base = https_public_base()
        if not base:
            logger.warning(
                "PSP checkout refused: no https public base "
                "(enable panel TLS or set PUBLIC_BASE_URL/WEBHOOK_URL to https)"
            )
            raise ValueError(CUSTOMER_UNAVAILABLE)
    else:
        base = _public_base()
        if not base and provider not in _PSP_WITHOUT_RETURN_URL:
            raise ValueError("PUBLIC_BASE_URL برای بازگشت درگاه تنظیم نشده")
        if not base:
            base = "http://127.0.0.1:8000"

    idem = idem_key_psp(int(payment.id))
    existing = await _get_by_idem(session, idem)
    if existing is None:
        existing = await _get_open_for_payment_channel(
            session, payment_id=int(payment.id), channel=CHANNEL_PSP
        )

    if existing:
        if _checkout_to_keep(existing):
            return existing, None
        fields = _PspCheckoutFields(
            shop_owner_id=shop_owner_id, provider=provider, gateway_id=gateway.id, amount=int(payment.amount)
        )
        settlement = await _take_over_psp_settlement(session, existing, fields)
        if settlement is None:
            # Another request holds this attempt and is asking the provider for its link now.
            # A lost claim still locks the row until this transaction ends, and the winner needs
            # the row to save its link, so the lock is released before waiting.
            await session.commit()
            return await _await_raced_psp_checkout(session, idem=idem, payment_id=int(payment.id))
    else:
        candidate = PaymentSettlement(
            payment_id=int(payment.id),
            shop_owner_id=shop_owner_id,
            tenant_key=tenant_key_for(shop_owner_id),
            channel=CHANNEL_PSP,
            provider=provider,
            gateway_id=gateway.id,
            status=SettlementStatus.CREATED.value,
            amount=int(payment.amount),
            currency="IRT",
            idempotency_key=idem,
            checkout_token=secrets.token_urlsafe(24),
        )
        inserted = await _insert_settlement_race_safe(session, candidate)
        if inserted is not candidate:
            # Lost insert race — never roll back caller; wait for winner checkout.
            return await _await_raced_psp_checkout(session, idem=idem, payment_id=int(payment.id))
        settlement = inserted

    adapter = get_psp_adapter(provider, ui=gateway.adapter_settings(), public_base_url=base)
    token = settlement.checkout_token or secrets.token_urlsafe(24)
    settlement.checkout_token = token
    callback_url = f"{base}/payments/settlement/psp/{provider}/return/{int(settlement.id)}"
    if provider == "mock":
        callback_url = f"{callback_url}?token={token}"
    req = CheckoutRequest(
        settlement_id=int(settlement.id),
        payment_id=int(payment.id),
        amount=int(payment.amount),
        currency="IRT",
        description=description or f"order-payment-{payment.id}",
        callback_url=callback_url,
        return_url=callback_url,
        metadata=await _checkout_metadata(session, payment, provider, provider_metadata),
    )
    # Commit the pending settlement claim before the external HTTP call so no DB
    # transaction or unique-index lock is held across PSP network I/O.
    await session.commit()
    try:
        result = await adapter.create_checkout(req)
    except Exception as exc:
        from app.services.payment_providers.sunpay import SunPayGatewayError

        settlement.status = SettlementStatus.FAILED.value
        detail = getattr(exc, "admin_detail", None) if isinstance(exc, SunPayGatewayError) else None
        settlement.error_message = (str(detail or exc))[:500]
        await session.commit()
        raise

    checkout_url = result.checkout_url
    if provider == "mock":
        checkout_url = _embed_mock_token(checkout_url, token)

    settlement.external_ref = result.external_ref[:128]
    settlement.checkout_url = checkout_url
    settlement.provider_payload = json.dumps(result.raw or {}, ensure_ascii=False)[:4000]
    settlement.status = SettlementStatus.AWAITING.value
    if not payment.receipt_file_id:
        payment.receipt_file_id = f"psp:{provider}:{result.external_ref}"[:255]
    await session.commit()
    await session.refresh(settlement)
    return settlement, result.card


def _provider_checkout_metadata(
    provider: str, ui: dict[str, Any], *, shop_owner_id: int | None, toman: int
) -> dict[str, str]:
    """What a provider needs beyond the toman amount, worked out before any row is written.

    NOWPayments prices its invoice in dollars: the toman amount is converted with the
    shop's USDT rate from the crypto rate settings, the rate its crypto wallets quote with.
    """
    if provider != "nowpayments":
        return {}
    config = crypto_rates.config_from_settings(ui)
    quote = crypto_rates.quote_for(config, scope=int(shop_owner_id or 0), wallet_asset="USDT", toman=toman)
    if quote is None:
        logger.warning("nowpayments checkout refused: no USDT rate configured shop=%s", shop_owner_id)
        raise crypto_rates.RateUnavailable(crypto_rates.UNAVAILABLE_TEXT)
    return {PRICE_USD_KEY: str(usd_price_for(quote.amount_micro))}


async def create_card_auto_awaiting(
    session: AsyncSession,
    payment: Payment,
    *,
    reseller_id: int | None = None,
) -> PaymentSettlement:
    """Register (or reuse) the single open card-auto settlement for this payment."""
    if payment.status != PaymentStatus.PENDING.value:
        raise ValueError("پرداخت قابل ثبت نیست")

    shop_owner_id = await resolve_payment_shop_owner_id(session, payment)
    if reseller_id is not None and not _shop_ids_equal(shop_owner_id, int(reseller_id)):
        raise ValueError("پرداخت خارج از محدوده فروشگاه است")

    ui = await get_all_settings(session, reseller_id=shop_owner_id)
    if not _on(ui.get("pay_card_auto_enabled")):
        raise ValueError("تأیید خودکار کارت غیرفعال است")
    secret = str(ui.get("card_auto_webhook_secret") or "").strip()
    if not secret or len(secret) < 16:
        raise ValueError("رمز وب‌هوک کارت خودکار تنظیم نشده یا خیلی کوتاه است")

    provider = str(ui.get("card_auto_provider") or "generic").strip().lower() or "generic"
    idem = idem_key_card_auto(int(payment.id))
    existing = await _get_by_idem(session, idem)
    if existing is None:
        existing = await _get_open_for_payment_channel(
            session, payment_id=int(payment.id), channel=CHANNEL_CARD_AUTO
        )
    if existing:
        if existing.status in {
            SettlementStatus.AWAITING.value,
            SettlementStatus.SETTLING.value,
            SettlementStatus.SETTLED.value,
        }:
            return existing
        existing.shop_owner_id = shop_owner_id
        existing.tenant_key = tenant_key_for(shop_owner_id)
        existing.provider = provider
        existing.amount = int(payment.amount)
        existing.status = SettlementStatus.AWAITING.value
        existing.error_message = None
        existing.external_ref = None
        existing.settled_at = None
        await session.commit()
        await session.refresh(existing)
        return existing

    settlement = PaymentSettlement(
        payment_id=int(payment.id),
        shop_owner_id=shop_owner_id,
        tenant_key=tenant_key_for(shop_owner_id),
        channel=CHANNEL_CARD_AUTO,
        provider=provider,
        status=SettlementStatus.AWAITING.value,
        amount=int(payment.amount),
        currency="IRT",
        idempotency_key=idem,
        external_ref=None,
    )
    if not payment.receipt_file_id:
        payment.receipt_file_id = f"card_auto:awaiting:{payment.id}"[:255]
    inserted = await _insert_settlement_race_safe(session, settlement)
    if inserted is not settlement:
        await session.commit()
        return inserted
    await session.commit()
    await session.refresh(inserted)
    return inserted


async def _claim_for_settle(
    session: AsyncSession,
    settlement: PaymentSettlement,
    *,
    external_ref: str | None,
) -> tuple[PaymentSettlement, bool]:
    """Move created/awaiting → settling. Returns (row, won_claim).

    Only the caller with ``won_claim=True`` may call ``approve_payment``.
    Uses SAVEPOINT on IntegrityError (duplicate external_ref) — no full rollback.
    """
    sid = int(settlement.id)
    values: dict[str, Any] = {
        "status": SettlementStatus.SETTLING.value,
        "checkout_token": None,
        "error_message": None,
    }
    if external_ref:
        values["external_ref"] = external_ref[:128]
    try:
        async with session.begin_nested():
            with session.no_autoflush:
                claim = await session.execute(
                    update(PaymentSettlement)
                    .where(
                        PaymentSettlement.id == sid,
                        PaymentSettlement.status.in_(
                            (
                                SettlementStatus.CREATED.value,
                                SettlementStatus.AWAITING.value,
                            )
                        ),
                    )
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
                await session.flush()
    except IntegrityError as exc:
        # Duplicate provider event under unique tenant_ext_ref — return winner.
        if external_ref:
            winner = (
                await session.execute(
                    select(PaymentSettlement).where(
                        PaymentSettlement.channel == settlement.channel,
                        PaymentSettlement.provider == settlement.provider,
                        PaymentSettlement.tenant_key == settlement.tenant_key,
                        PaymentSettlement.external_ref == external_ref[:128],
                        PaymentSettlement.status.in_(
                            (
                                SettlementStatus.SETTLING.value,
                                SettlementStatus.SETTLED.value,
                            )
                        ),
                    )
                )
            ).scalar_one_or_none()
            if winner:
                return winner, False
        raise ValueError("رویداد تکراری یا ناسازگار") from exc

    await session.refresh(settlement)
    if claim.rowcount == 1:
        return settlement, True
    if settlement.status in {
        SettlementStatus.SETTLING.value,
        SettlementStatus.SETTLED.value,
    }:
        return settlement, False
    raise ValueError("این تسویه قابل تأیید نیست")


async def _wait_for_peer_settle(
    session: AsyncSession,
    settlement: PaymentSettlement,
    payment: Payment,
) -> Payment:
    """Loser of claim: do not approve; wait for winner to finish."""
    sid = int(settlement.id)
    pid = int(payment.id)
    for _ in range(80):
        # expire_on_commit=False keeps stale identity — force DB reload.
        settlement = (
            await session.execute(
                select(PaymentSettlement)
                .where(PaymentSettlement.id == sid)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        payment = (
            await session.execute(
                select(Payment)
                .where(Payment.id == pid)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if settlement.status == SettlementStatus.SETTLED.value:
            return payment
        if payment.status == PaymentStatus.APPROVED.value:
            await _finalize_settled(session, settlement)
            await session.commit()
            return payment
        await asyncio.sleep(0.05)
    settlement = (
        await session.execute(
            select(PaymentSettlement)
            .where(PaymentSettlement.id == sid)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    payment = (
        await session.execute(
            select(Payment).where(Payment.id == pid).execution_options(populate_existing=True)
        )
    ).scalar_one()
    if settlement.status == SettlementStatus.SETTLED.value:
        return payment
    if payment.status == PaymentStatus.APPROVED.value:
        await _finalize_settled(session, settlement)
        await session.commit()
        return payment
    raise ValueError("تسویه توسط درخواست دیگر در حال انجام است")


async def _finalize_settled(
    session: AsyncSession,
    settlement: PaymentSettlement,
) -> None:
    with session.no_autoflush:
        await session.execute(
            update(PaymentSettlement)
            .where(
                PaymentSettlement.id == int(settlement.id),
                PaymentSettlement.status.in_(
                    (
                        SettlementStatus.SETTLING.value,
                        SettlementStatus.AWAITING.value,
                        SettlementStatus.CREATED.value,
                    )
                ),
            )
            .values(
                status=SettlementStatus.SETTLED.value,
                settled_at=datetime.now(timezone.utc),
                checkout_token=None,
                error_message=None,
            )
            .execution_options(synchronize_session=False)
        )
    await session.refresh(settlement)


async def _revert_claim_to_awaiting(
    session: AsyncSession,
    settlement: PaymentSettlement,
    *,
    error: str,
) -> None:
    """Approve failed — leave retriable (not permanent SETTLED)."""
    with session.no_autoflush:
        await session.execute(
            update(PaymentSettlement)
            .where(
                PaymentSettlement.id == int(settlement.id),
                PaymentSettlement.status == SettlementStatus.SETTLING.value,
            )
            .values(
                status=SettlementStatus.AWAITING.value,
                error_message=error[:500],
            )
            .execution_options(synchronize_session=False)
        )
    await session.refresh(settlement)


async def _approved_but_undelivered(session: AsyncSession, payment: Payment) -> bool:
    """True when approve_payment committed the money but its delivery then failed."""
    await session.refresh(payment)
    return payment.status == PaymentStatus.APPROVED.value


async def _report_undelivered(
    session: AsyncSession, payment: Payment, error: str, *, outcome_unknown: bool
) -> None:
    """Queue the order under failed deliveries and alert its shop's staff.

    The retry job finishes renewals and purchases whose attempt created nothing. When the
    panel may already hold the change (``outcome_unknown``), the payment is stamped so a new
    purchase is never created twice; staff decide those.
    """
    # Local imports: notifications and the bot pull in handler modules that import this one.
    from app.bot import create_bot
    from app.services.notifications import notify_approved_delivery_stuck
    from app.services.undelivered_orders import record_undelivered

    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    await record_undelivered(session, order=order, payment=payment, error=error, outcome_unknown=outcome_unknown)
    payer = await session.get(BotUser, int(payment.user_id)) if payment.user_id else None
    bot = create_bot()
    try:
        await notify_approved_delivery_stuck(
            bot, session, payment, getattr(payer, "telegram_id", None), error=error
        )
    except Exception:
        # The failed-delivery queue still lists the order for staff.
        logger.warning("undelivered payment notice failed payment=%s", payment.id, exc_info=True)
    finally:
        await bot.session.close()


@outside_web_read_budget
async def settle_and_approve(
    session: AsyncSession,
    settlement: PaymentSettlement,
    *,
    expected_amount: int,
    external_ref: str | None = None,
    reviewer_tg: int = 0,
) -> Payment:
    """Fail-closed settle: amount/tenant match; approve first; SETTLED only after approve."""
    if int(expected_amount) != int(settlement.amount):
        settlement.status = SettlementStatus.FAILED.value
        settlement.error_message = "amount mismatch"
        await session.commit()
        raise ValueError("مبلغ با تسویه هم‌خوانی ندارد")

    payment = await session.get(Payment, int(settlement.payment_id))
    if not payment:
        raise ValueError("پرداخت یافت نشد")
    if int(payment.amount) != int(settlement.amount):
        settlement.status = SettlementStatus.FAILED.value
        settlement.error_message = "payment amount mismatch"
        await session.commit()
        raise ValueError("مبلغ پرداخت با تسویه هم‌خوانی ندارد")

    pay_shop = await resolve_payment_shop_owner_id(session, payment)
    if not _shop_ids_equal(pay_shop, settlement.shop_owner_id):
        settlement.status = SettlementStatus.FAILED.value
        settlement.error_message = "shop ownership mismatch"
        await session.commit()
        raise ValueError("ناسازگاری محدوده فروشگاه")

    # Already settled → repair pending payment if needed (never leave SETTLED+PENDING).
    if settlement.status == SettlementStatus.SETTLED.value:
        if payment.status == PaymentStatus.APPROVED.value:
            return payment
        if payment.status == PaymentStatus.PENDING.value:
            if not payment.receipt_file_id or str(payment.receipt_file_id).startswith(
                "card_auto:awaiting"
            ):
                ref = external_ref or settlement.external_ref or str(settlement.id)
                payment.receipt_file_id = f"{settlement.channel}:{settlement.provider}:{ref}"[:255]
            await approve_payment(session, payment, reviewer_tg=reviewer_tg, reuse=CONFIRMED_BY_BANK)
            await session.refresh(payment)
            return payment
        raise ValueError("وضعیت پرداخت برای تسویه مناسب نیست")

    settlement, won = await _claim_for_settle(session, settlement, external_ref=external_ref)
    if not won:
        return await _wait_for_peer_settle(session, settlement, payment)

    if payment.status == PaymentStatus.APPROVED.value:
        await _finalize_settled(session, settlement)
        await session.commit()
        return payment

    if payment.status != PaymentStatus.PENDING.value:
        await _revert_claim_to_awaiting(session, settlement, error="payment not pending")
        await session.commit()
        raise ValueError("وضعیت پرداخت برای تسویه مناسب نیست")

    if not payment.receipt_file_id or str(payment.receipt_file_id).startswith("card_auto:awaiting"):
        ref = external_ref or settlement.external_ref or str(settlement.id)
        payment.receipt_file_id = f"{settlement.channel}:{settlement.provider}:{ref}"[:255]

    attempt = DeliveryAttempt()
    try:
        await approve_payment(
            session, payment, reviewer_tg=reviewer_tg, attempt=attempt, reuse=CONFIRMED_BY_BANK
        )
    except Exception as exc:
        if isinstance(exc, ValueError) and "قبلاً تأیید شده" in str(exc):
            await _finalize_settled(session, settlement)
            await session.commit()
            await session.refresh(payment)
            return payment
        await rollback_quiet(session)
        await session.refresh(settlement)
        if await _approved_but_undelivered(session, payment):
            # The money is confirmed: settle it so the gateway is not asked again, and
            # hand the unfinished delivery to staff instead of reporting a payment failure.
            await _finalize_settled(session, settlement)
            await session.commit()
            await _report_undelivered(
                session, payment, failure_text(exc), outcome_unknown=attempt.panel_may_hold_account
            )
            return payment
        await _revert_claim_to_awaiting(session, settlement, error=str(exc))
        await session.commit()
        raise

    await _finalize_settled(session, settlement)
    await session.commit()
    await session.refresh(payment)
    await session.refresh(settlement)
    return payment


def _require_mock_token(settlement: PaymentSettlement, token: str | None) -> None:
    expected = (settlement.checkout_token or "").strip()
    got = (token or "").strip()
    if not expected or not got or len(expected) != len(got):
        raise ValueError("توکن تسویه نامعتبر است")
    if not hmac.compare_digest(expected, got):
        raise ValueError("توکن تسویه نامعتبر است")


async def complete_psp_return(
    session: AsyncSession,
    *,
    provider: str,
    settlement_id: int,
    callback_params: dict[str, Any],
    reseller_id: int | None = None,
) -> PaymentSettlement:
    provider = (provider or "").strip().lower()
    if provider == "mock" and not settlement_mock_allowed():
        raise ValueError("تسویه mock غیرفعال است")

    settlement, payment = await _load_psp_settlement(
        session, provider=provider, settlement_id=settlement_id, reseller_id=reseller_id
    )
    if await _is_settled_or_in_review(session, settlement):
        return settlement

    if provider == "mock":
        # Token required while still open; settling/settled already consumed it.
        if settlement.status in {
            SettlementStatus.CREATED.value,
            SettlementStatus.AWAITING.value,
        }:
            _require_mock_token(settlement, str(callback_params.get("token") or ""))

    # No pay_psp_enabled check: the toggle stops new checkouts, but a customer who
    # already paid an open checkout must still be verified and delivered.
    ui = await get_all_settings(session, reseller_id=settlement.shop_owner_id)

    base = _public_base() or "http://127.0.0.1:8000"
    credentials = _verification_settings(ui, settlement)
    adapter = get_psp_adapter(provider, ui=credentials, public_base_url=base)
    # External reference must be the one saved at checkout, never taken from
    # an unauthenticated callback (prevents cross-shop invoice substitution).
    if provider in _PSP_STORED_REF_ONLY:
        external_ref = (settlement.external_ref or "").strip()
        if not external_ref:
            raise ValueError("شناسه تراکنش موجود نیست")
        expected_id = _expected_merchant_ref(settlement)
    else:
        callback_invoice_matches_settlement(
            callback_params, settlement_id=int(settlement.id)
        )
        external_ref = _psp_return_external_ref(settlement, callback_params)
        expected_id = int(settlement.id)

    # Real PSP: callback alone is never enough — adapter.verify talks to provider.
    verified = await adapter.verify(
        external_ref=external_ref,
        amount=int(settlement.amount),
        callback_params=callback_params,
        expected_invoice_id=expected_id,
    )
    return await _finish_verified_psp(session, settlement, payment, verified, external_ref=external_ref)


async def settle_signed_psp_event(
    session: AsyncSession,
    *,
    provider: str,
    settlement_id: int,
    reseller_id: int | None,
    verified: VerifyResult,
) -> PaymentSettlement:
    """Settle from a provider event the caller authenticated with the shop's own secret.

    Only for a provider without an inquiry API, whose signed event is the confirmation.
    ``verified`` must come from that signed event, never from request parameters.
    """
    settlement, payment = await _load_psp_settlement(
        session, provider=provider, settlement_id=settlement_id, reseller_id=reseller_id
    )
    if await _is_settled_or_in_review(session, settlement):
        return settlement
    external_ref = (settlement.external_ref or "").strip()
    return await _finish_verified_psp(session, settlement, payment, verified, external_ref=external_ref)


async def _load_psp_settlement(
    session: AsyncSession, *, provider: str, settlement_id: int, reseller_id: int | None
) -> tuple[PaymentSettlement, Payment]:
    """The PSP settlement of this shop and provider with its payment; ``ValueError`` otherwise."""
    settlement = await session.get(PaymentSettlement, int(settlement_id))
    if not settlement or settlement.channel != CHANNEL_PSP:
        raise ValueError("تسویه یافت نشد")
    if settlement.provider != provider:
        raise ValueError("ارائه‌دهنده ناسازگار است")
    if not _shop_ids_equal(settlement.shop_owner_id, reseller_id):
        raise ValueError("محدوده فروشگاه ناسازگار است")

    payment = await session.get(Payment, int(settlement.payment_id))
    if not payment:
        raise ValueError("پرداخت یافت نشد")
    if int(payment.amount) != int(settlement.amount):
        raise ValueError("مبلغ پرداخت با تسویه هم‌خوانی ندارد")
    return settlement, payment


async def _is_settled_or_in_review(session: AsyncSession, settlement: PaymentSettlement) -> bool:
    """True when there is nothing left to verify; a settled row gets its approval repaired."""
    if settlement.status == SettlementStatus.SETTLED.value:
        await settle_and_approve(
            session,
            settlement,
            expected_amount=int(settlement.amount),
            external_ref=settlement.external_ref,
            reviewer_tg=0,
        )
        await session.refresh(settlement)
        return True
    return is_in_review(settlement)


async def _finish_verified_psp(
    session: AsyncSession,
    settlement: PaymentSettlement,
    payment: Payment,
    verified: VerifyResult,
    *,
    external_ref: str,
) -> PaymentSettlement:
    """Approve a paid result, send an unusable one to review, raise for a retriable one."""
    if not verified.ok:
        await _handle_unverified_return(session, settlement, verified)
        return settlement

    if await _sent_paid_settlement_to_review(session, settlement, payment, verified):
        return settlement
    paid_amount = verified.amount if verified.amount is not None else settlement.amount
    await settle_and_approve(
        session,
        settlement,
        expected_amount=int(paid_amount),
        external_ref=verified.external_ref or external_ref,
        reviewer_tg=0,
    )
    await session.refresh(settlement)
    return settlement


def _verification_settings(ui: dict, settlement: PaymentSettlement) -> dict[str, str]:
    credentials = _verify_gateway(ui, settlement).adapter_settings()
    if settlement.provider == "atlaspay":
        credentials["atlas_payload"] = settlement.provider_payload or ""
    if settlement.provider == "tonpays":
        payload = _load_payload_dict(settlement.provider_payload)
        credentials["tonpays_version"] = str(payload.get("tonpays_version", 1))
    return credentials


def _expected_merchant_ref(settlement: PaymentSettlement) -> str | None:
    """The merchant order reference saved at checkout, for providers that echo one."""
    if settlement.provider not in _PSP_ECHO_MERCHANT_REF or not settlement.provider_payload:
        return None
    try:
        payload = json.loads(settlement.provider_payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return str(payload.get("merchant_ref") or "").strip() or None


def _psp_return_external_ref(
    settlement: PaymentSettlement, callback_params: dict[str, Any]
) -> str:
    external_ref = settlement.external_ref or str(
        callback_params.get("Authority")
        or callback_params.get("authority")
        or callback_params.get("token")
        or callback_params.get("external_ref")
        or ""
    )
    if not external_ref:
        raise ValueError("شناسه تراکنش موجود نیست")
    if settlement.external_ref and str(settlement.external_ref).lower() != str(external_ref).lower():
        raise ValueError("شناسه تراکنش با تسویه هم‌خوانی ندارد")
    return external_ref


class PspVerifyTransientError(ValueError):
    """Gateway inquiry failed due to network, HTTP, or key/config error (not unpaid status)."""


async def _handle_unverified_return(
    session: AsyncSession, settlement: PaymentSettlement, verified: VerifyResult
) -> None:
    """Send a paid-but-unusable result to review; raise for anything retriable."""
    if verified.review_reason:
        await send_to_review(session, settlement, verified.review_reason, verified=verified)
        return
    # Public return URL is unauthenticated and settlement ids are sequential.
    # Never mark FAILED here: missing params, user abort, network/timeout,
    # or "not paid yet" must leave AWAITING so the real payer can finish and
    # verify (read-only) can be retried. Only settle_and_approve amount/tenant
    # mismatches permanently fail a settlement.
    # Persist last error for admin visibility while staying AWAITING;
    # the PSP poller retries verify without needing the browser return.
    msg = (verified.message or "تأیید درگاه ناموفق بود")[:500]
    if settlement.status == SettlementStatus.AWAITING.value:
        settlement.error_message = msg
        if verified.reference:
            # A payment the gateway opened for this invoice and has not finished: the
            # poller re-checks it by this reference (see _psp_poll_callback_params).
            settlement.provider_payload = merge_verify_details(settlement.provider_payload, verified)
        await session.commit()
    if verified.transient_error:
        raise PspVerifyTransientError(msg)
    raise ValueError(msg)


async def _sent_paid_settlement_to_review(
    session: AsyncSession,
    settlement: PaymentSettlement,
    payment: Payment,
    verified: VerifyResult,
) -> bool:
    """Record the verified payment; hand it to staff when it can no longer be approved.

    The gateway already holds the money, so a payment that was replaced or an order
    that was paid, delivered or cancelled meanwhile must not loop through re-verify.
    """
    reason = await unusable_payment_reason(session, payment)
    if reason is not None:
        await send_to_review(session, settlement, reason, verified=verified)
        return True
    if verified.reference or verified.paid_at:
        settlement.provider_payload = merge_verify_details(settlement.provider_payload, verified)
        await session.commit()
    return False


async def handle_card_auto_webhook(
    session: AsyncSession,
    *,
    body: bytes,
    signature: str,
    shop_owner_id: int | None,
) -> PaymentSettlement:
    """Handle signed card-auto event for one tenant (platform or one reseller).

    ``shop_owner_id`` is taken from the URL path — never from the JSON body.
    ``payment_id`` is required (no amount-only / cross-tenant matching).
    """
    ui = await get_all_settings(session, reseller_id=shop_owner_id)
    if not _on(ui.get("pay_card_auto_enabled")):
        raise ValueError("تأیید خودکار کارت غیرفعال است")
    secret = str(ui.get("card_auto_webhook_secret") or "").strip()
    if not secret or len(secret) < 16:
        raise ValueError("رمز وب‌هوک کارت خودکار تنظیم نشده")
    if not verify_signature(secret=secret, body=body, signature=signature):
        raise ValueError("امضای وب‌هوک نامعتبر است")

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("JSON نامعتبر") from exc

    event = parse_card_auto_event(payload)
    if not event.payment_id:
        raise ValueError("payment_id الزامی است")

    provider = str(ui.get("card_auto_provider") or "generic").strip().lower() or "generic"
    tkey = tenant_key_for(shop_owner_id)

    # Idempotent: same tenant+provider+external_ref already settling/settled.
    existing = (
        await session.execute(
            select(PaymentSettlement).where(
                PaymentSettlement.channel == CHANNEL_CARD_AUTO,
                PaymentSettlement.provider == provider,
                PaymentSettlement.tenant_key == tkey,
                PaymentSettlement.external_ref == event.external_ref,
                PaymentSettlement.status.in_(
                    (
                        SettlementStatus.SETTLING.value,
                        SettlementStatus.SETTLED.value,
                    )
                ),
            )
        )
    ).scalar_one_or_none()
    if existing:
        if existing.status == SettlementStatus.SETTLED.value:
            return existing
        # Concurrent settling — wait path: finish approve if ours.
        await settle_and_approve(
            session,
            existing,
            expected_amount=int(existing.amount),
            external_ref=event.external_ref,
            reviewer_tg=0,
        )
        await session.refresh(existing)
        return existing

    payment = await session.get(Payment, int(event.payment_id))
    if not payment:
        raise ValueError("پرداخت یافت نشد")
    await assert_payment_in_shop(session, payment, shop_owner_id=shop_owner_id)
    if payment.verifier_destination is not None:
        raise ValueError("این پرداخت برای بررسی رسید ثبت شده است")

    if payment.status == PaymentStatus.APPROVED.value:
        # Already paid — return settled row if any.
        settled = await _get_by_idem(session, idem_key_card_auto(int(payment.id)))
        if settled and settled.status == SettlementStatus.SETTLED.value:
            return settled
        raise ValueError("پرداخت قبلاً تأیید شده")

    if payment.status != PaymentStatus.PENDING.value:
        raise ValueError("پرداخت در وضعیت مناسب نیست")
    if int(payment.amount) != int(event.amount):
        raise ValueError("مبلغ با پرداخت هم‌خوانی ندارد")

    settlement = await _get_by_idem(session, idem_key_card_auto(int(payment.id)))
    if settlement is None:
        settlement = await _get_open_for_payment_channel(
            session, payment_id=int(payment.id), channel=CHANNEL_CARD_AUTO
        )

    if settlement is None:
        candidate = PaymentSettlement(
            payment_id=int(payment.id),
            shop_owner_id=shop_owner_id,
            tenant_key=tkey,
            channel=CHANNEL_CARD_AUTO,
            provider=provider,
            status=SettlementStatus.AWAITING.value,
            amount=int(payment.amount),
            currency="IRT",
            idempotency_key=idem_key_card_auto(int(payment.id)),
        )
        inserted = await _insert_settlement_race_safe(session, candidate)
        settlement = inserted
    elif not _shop_ids_equal(settlement.shop_owner_id, shop_owner_id):
        raise ValueError("محدوده فروشگاه ناسازگار است")
    else:
        # Keep tenant_key aligned with path-derived shop (heal draft rows).
        if settlement.tenant_key != tkey:
            settlement.tenant_key = tkey

    await settle_and_approve(
        session,
        settlement,
        expected_amount=int(event.amount),
        external_ref=event.external_ref,
        reviewer_tg=0,
    )
    await session.refresh(settlement)
    return settlement


async def mock_psp_pay(
    session: AsyncSession,
    *,
    settlement_id: int,
    amount: int,
    token: str,
) -> PaymentSettlement:
    """Test helper: settle mock checkout. Requires ALLOW_SETTLEMENT_MOCK + token."""
    if not settlement_mock_allowed():
        raise ValueError("تسویه mock غیرفعال است")
    settlement = await session.get(PaymentSettlement, int(settlement_id))
    if not settlement or settlement.provider != "mock" or settlement.channel != CHANNEL_PSP:
        raise ValueError("تسویه mock یافت نشد")
    return await complete_psp_return(
        session,
        provider="mock",
        settlement_id=int(settlement_id),
        callback_params={
            "status": "ok",
            "amount": int(amount),
            "token": token,
            "external_ref": settlement.external_ref or f"mock-{settlement_id}",
        },
        reseller_id=settlement.shop_owner_id,
    )


PSP_POLL_BATCH = 40
# Abandoned checkouts (closed tab, never paid) must age out; matches bbc late window.
PSP_POLL_WINDOW = timedelta(hours=48)
# Fresh checkouts are re-verified on every run; older ones back off so abandoned
# checkouts cannot crowd new payers out of the batch or flood the gateway.
PSP_POLL_BACKOFF: tuple[tuple[timedelta, timedelta], ...] = (
    (timedelta(minutes=15), timedelta(0)),
    (timedelta(hours=2), timedelta(minutes=3)),
    (timedelta(hours=12), timedelta(minutes=15)),
)
PSP_POLL_BACKOFF_MAX = timedelta(minutes=45)


def _psp_poll_callback_params(settlement: PaymentSettlement) -> dict[str, Any] | None:
    """Trusted server-side params so adapters will call the read-only verify API."""
    provider = (settlement.provider or "").strip().lower()
    token = (settlement.external_ref or "").strip()
    if not token or provider not in _PSP_POLLABLE:
        return None
    if provider == "sunpay":
        return {
            "success": "1",
            "token": token,
            "invoice_id": str(int(settlement.id)),
        }
    if provider in _PSP_POLL_WITHOUT_PARAMS:
        return {}
    if provider == "nowpayments":
        payment_id = _verified_reference(settlement)
        return {"payment_id": payment_id} if payment_id else {}
    if provider == "tonpays":
        # TonPays verify() uses external_ref from DB only, ignores callback_params.
        # Return minimal params for consistency.
        return {"invoice_id": token}
    # zarinpal
    return {"Status": "OK", "Authority": token}


def _verified_reference(settlement: PaymentSettlement) -> str:
    """The provider reference a verify of this settlement saved, or ""."""
    try:
        payload = json.loads(settlement.provider_payload or "{}")
    except json.JSONDecodeError:
        return ""
    details = payload.get("verify") if isinstance(payload, dict) else None
    reference = details.get("reference") if isinstance(details, dict) else None
    return reference.strip() if isinstance(reference, str) else ""


# A claim older than this is not a settle in progress: approve and delivery have timeouts.
PSP_SETTLING_STALE_AFTER = timedelta(minutes=10)


async def _recover_one_stuck_settlement(
    session: AsyncSession, settlement: PaymentSettlement
) -> bool:
    """Finish or reopen one stale SETTLING row. True when it became SETTLED."""
    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is not None and payment.status == PaymentStatus.APPROVED.value:
        # approve_payment committed (with the claim) but the process stopped before
        # SETTLED: the money is accounted for, only the settlement and notice remain.
        await _finalize_settled(session, settlement)
        await session.commit()
        logger.warning("psp settlement recovered as settled settlement=%s", settlement.id)
        if settlement.status == SettlementStatus.SETTLED.value:
            await deliver_psp_once(session, settlement)
            return True
        return False
    # Nothing was approved: reopen so the next verify settles or reviews it.
    await _revert_claim_to_awaiting(session, settlement, error="stale settling claim reopened")
    await session.commit()
    logger.warning("psp settlement reopened from stale claim settlement=%s", settlement.id)
    return False


async def recover_stuck_psp_settlements(
    session: AsyncSession, *, limit: int = PSP_POLL_BATCH, channel: str = CHANNEL_PSP
) -> int:
    """Finish rows of ``channel`` left in SETTLING by a crash between approve and SETTLED.

    A reopened row is verified again by that channel's own poller.
    """
    cutoff = datetime.now(timezone.utc) - PSP_SETTLING_STALE_AFTER
    rows = (
        await session.execute(
            select(PaymentSettlement)
            .where(
                PaymentSettlement.channel == channel,
                PaymentSettlement.status == SettlementStatus.SETTLING.value,
                PaymentSettlement.updated_at < cutoff,
            )
            .order_by(PaymentSettlement.id.asc())
            .limit(max(1, min(100, int(limit))))
        )
    ).scalars().all()
    settled = 0
    for settlement_id in [int(row.id) for row in rows]:
        try:
            # Read from the identity map; only a rollback for an earlier row makes this a query.
            settlement = await session.get(PaymentSettlement, settlement_id)
            if settlement is not None and await _recover_one_stuck_settlement(session, settlement):
                settled += 1
        except Exception:
            logger.exception("psp stuck settlement recovery failed settlement=%s", settlement_id)
            await rollback_quiet(session)
    return settled


async def claim_psp_delivery_notice(
    session: AsyncSession, settlement: PaymentSettlement
) -> bool:
    """True for exactly one caller once SETTLED; that caller sends Telegram delivery."""
    claimed = await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.id == int(settlement.id),
            PaymentSettlement.status == SettlementStatus.SETTLED.value,
            PaymentSettlement.notified_at.is_(None),
        )
        .values(notified_at=datetime.now(timezone.utc))
    )
    await session.commit()
    return claimed.rowcount == 1


async def deliver_psp_once(session: AsyncSession, settlement: PaymentSettlement) -> None:
    if not await claim_psp_delivery_notice(session, settlement):
        return
    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is None:
        return
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    payment_id = int(payment.id)
    try:
        await notify_after_settlement(session, payment, order)
    except SQLAlchemyError:
        logger.exception("psp delivery notice failed payment=%s", payment_id)
        # The notice claim is committed; an aborted transaction would fail every later
        # query of the caller (the payment return page, the poller), which still reads
        # the settlement the rollback expired.
        await rollback_quiet(session)
        await session.refresh(settlement)
    except Exception:
        logger.exception("psp delivery notice failed payment=%s", payment_id)


def psp_poll_delay(age: timedelta) -> timedelta:
    """Wait before the next re-verify of a checkout that is ``age`` old."""
    for younger_than, delay in PSP_POLL_BACKOFF:
        if age < younger_than:
            return delay
    return PSP_POLL_BACKOFF_MAX


def _as_utc(value: datetime | None) -> datetime | None:
    # Stored timestamps are UTC; a naive value (from Python code or a test) is read as UTC.
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


async def _schedule_next_psp_check(
    session: AsyncSession, settlement: PaymentSettlement, *, now: datetime
) -> None:
    """Commit the next check time before the gateway call, so a slow or failing
    verify still moves the row back in the queue."""
    created = _as_utc(settlement.created_at) or now
    await session.execute(
        update(PaymentSettlement)
        .where(PaymentSettlement.id == int(settlement.id))
        .values(next_check_at=now + psp_poll_delay(now - created))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


PSP_POLL_CONCURRENCY = 5
PSP_POLL_ERROR_ALERT_THRESHOLD = 6
PSP_POLL_ERROR_REVIEW_BEFORE_END = timedelta(hours=2)


def _load_payload_dict(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


_ESSENTIAL_PAYLOAD_KEYS = ("verify", "merchant_ref", "tonpays_version", "poll_errors", "poll_error_alerted")


def _dump_payload_dict(payload: dict[str, Any], *, max_len: int = 4000) -> str:
    """Serialize payload as valid JSON within ``max_len``, dropping non-essential keys if needed."""
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded) <= max_len:
        return encoded
    slim = {k: payload[k] for k in _ESSENTIAL_PAYLOAD_KEYS if k in payload}
    return json.dumps(slim, ensure_ascii=False)


async def _handle_poll_transient_error(
    session: AsyncSession,
    settlement: PaymentSettlement,
    *,
    message: str,
    now: datetime,
) -> None:
    """Count gateway/network inquiry errors; alert staff on repeated failures and review before window ends."""
    created = _as_utc(settlement.created_at) or now
    if now - created >= PSP_POLL_WINDOW - PSP_POLL_ERROR_REVIEW_BEFORE_END:
        await send_to_review(
            session,
            settlement,
            "poll_error_expired",
            verified=VerifyResult(False, str(settlement.external_ref or ""), message=message),
        )
        return
    payload = _load_payload_dict(settlement.provider_payload)
    errors = int(payload.get("poll_errors") or 0) + 1
    payload["poll_errors"] = errors
    should_alert = errors >= PSP_POLL_ERROR_ALERT_THRESHOLD and not payload.get("poll_error_alerted")
    if should_alert:
        payload["poll_error_alerted"] = True
    settlement.provider_payload = _dump_payload_dict(payload)
    await session.commit()
    logger.warning(
        "psp poll transient verify error settlement=%s provider=%s count=%s",
        settlement.id,
        settlement.provider,
        errors,
    )
    if not should_alert:
        return
    from app.services.notifications import notify_settlement_review

    payment = await session.get(Payment, int(settlement.payment_id))
    if payment is None:
        return
    reason = (
        f"استعلام خودکار درگاه ({settlement.provider}) برای این پرداخت "
        f"{errors} بار پیاپی با خطا مواجه شد: {message}\n"
        "لطفاً کلید درگاه، اتصال پروکسی یا وضعیت درگاه را بررسی کنید."
    )
    try:
        await notify_settlement_review(
            session,
            payment,
            shop_id=settlement.shop_owner_id,
            reason=reason,
            title="⚠️ خطای مداوم در استعلام درگاه آنلاین",
        )
    except Exception:
        logger.warning("psp poll error alert failed settlement=%s", settlement.id, exc_info=True)


async def _poll_one_psp_settlement(
    session: AsyncSession, settlement: PaymentSettlement, *, now: datetime
) -> bool:
    """Re-verify one open PSP row. True when it became SETTLED in this pass."""
    params = _psp_poll_callback_params(settlement)
    if params is None:
        return False
    await _schedule_next_psp_check(session, settlement, now=now)
    try:
        updated = await complete_psp_return(
            session,
            provider=str(settlement.provider),
            settlement_id=int(settlement.id),
            callback_params=params,
            reseller_id=settlement.shop_owner_id,
        )
    except PspGatewayMissingError:
        await send_to_review(
            session,
            settlement,
            "gateway_missing",
            verified=VerifyResult(False, str(settlement.external_ref or "")),
        )
        return False
    except PspVerifyTransientError as exc:
        await _handle_poll_transient_error(session, settlement, message=str(exc), now=now)
        return False
    except ValueError:
        logger.info("psp poll verify not ready settlement=%s", settlement.id)
        return False
    except Exception:
        logger.exception("psp poll failed settlement=%s", settlement.id)
        from app.services.db_safe import rollback_quiet

        await rollback_quiet(session)
        return False
    if updated.status != SettlementStatus.SETTLED.value:
        return False
    await deliver_psp_once(session, updated)
    return True


async def _poll_batch_concurrent(
    settlement_ids: list[int],
    *,
    session_factory: Any,
    now: datetime,
    concurrency: int,
) -> int:
    """Verify due settlements concurrently under a bounded semaphore with isolated sessions."""
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _run_one(sid: int) -> int:
        async with sem, session_factory() as worker_session:
            row = await worker_session.get(PaymentSettlement, sid)
            if row is None or row.status != SettlementStatus.AWAITING.value:
                return 0
            return 1 if await _poll_one_psp_settlement(worker_session, row, now=now) else 0

    results = await asyncio.gather(*(_run_one(sid) for sid in settlement_ids), return_exceptions=True)
    settled = 0
    for res in results:
        if isinstance(res, int):
            settled += res
        elif isinstance(res, Exception):
            logger.exception("psp concurrent poll worker failed", exc_info=res)
    return settled


async def poll_psp_settlements(
    session: AsyncSession,
    *,
    limit: int = PSP_POLL_BATCH,
    session_factory: Any = None,
    concurrency: int = PSP_POLL_CONCURRENCY,
) -> int:
    """Primary verify path when the browser never reaches the panel return URL.

    Re-verifies open sunpay/zarinpal settlements whose ``next_check_at`` is due,
    never-checked rows first. Only rows created within ``PSP_POLL_WINDOW`` are
    considered, and each check pushes the row back by ``psp_poll_delay``.
    """
    now = datetime.now(timezone.utc)
    since = now - PSP_POLL_WINDOW
    rows = (
        await session.execute(
            select(PaymentSettlement)
            .where(
                PaymentSettlement.channel == CHANNEL_PSP,
                PaymentSettlement.status == SettlementStatus.AWAITING.value,
                PaymentSettlement.external_ref.is_not(None),
                PaymentSettlement.provider.in_(tuple(_PSP_POLLABLE)),
                PaymentSettlement.created_at >= since,
                or_(
                    PaymentSettlement.next_check_at.is_(None),
                    PaymentSettlement.next_check_at <= now,
                ),
            )
            .order_by(
                case((PaymentSettlement.next_check_at.is_(None), 0), else_=1),
                PaymentSettlement.next_check_at.asc(),
                PaymentSettlement.id.asc(),
            )
            .limit(max(1, min(100, int(limit))))
        )
    ).scalars().all()
    if session_factory is not None and len(rows) > 1:
        settlement_ids = [int(r.id) for r in rows]
        # Each check opens its own session and calls the gateway; this read must not
        # stay open in a transaction for as long as the whole batch takes.
        await session.commit()
        return await _poll_batch_concurrent(
            settlement_ids,
            session_factory=session_factory,
            now=now,
            concurrency=concurrency,
        )
    settled = 0
    for settlement in rows:
        if await _poll_one_psp_settlement(session, settlement, now=now):
            settled += 1
    return settled


async def _record_settlement_send_failure(
    session: AsyncSession,
    *,
    payment: Payment,
    order: Order | None,
    exc: Exception,
) -> None:
    """Record a post-settle delivery send failure without raising back to financial callers."""
    payment_id = int(payment.id)
    if isinstance(exc, SQLAlchemyError):
        # A failed statement aborts the transaction; recording the failure needs a
        # fresh one, and the rollback expires the rows it is recorded on.
        await rollback_quiet(session)
        await session.refresh(payment)
        if order is not None:
            await session.refresh(order)
    if order is not None:
        try:
            from app.services.delivery_failures import note_delivery_send_failure

            await note_delivery_send_failure(
                session, order=order, payment=payment, error=str(exc)
            )
        except SQLAlchemyError:
            logger.warning(
                "settlement delivery failure not recorded payment=%s", payment_id, exc_info=True
            )
            await rollback_quiet(session)
        except Exception:
            logger.warning("settlement delivery failure record failed payment=%s", payment_id, exc_info=True)
    logger.exception("settlement notify delivery failed payment=%s", payment_id)


async def notify_after_settlement(
    session: AsyncSession,
    payment: Payment,
    order,
) -> None:
    """Best-effort Telegram delivery after automated settle (never rolls back finance)."""
    from app.db.models import Plan
    from app.services.delivery import send_delivery_to_user
    from app.services.notifications import notify_new_subscription, notify_wallet_topup_ok
    from app.services.reseller_bots import open_notify_bot_for_user

    user = await session.get(BotUser, payment.user_id)
    if not user:
        return
    try:
        bot, should_close = await open_notify_bot_for_user(
            session, user, shop_id=payment_shop_id(payment, order)
        )
    except Exception as open_exc:
        await _record_settlement_send_failure(session, payment=payment, order=order, exc=open_exc)
        return
    try:
        try:
            await send_delivery_to_user(bot, user.telegram_id, session, payment, order)
        except Exception as send_exc:
            # Do not re-raise into callers that might confuse with payment failure —
            # financial approve already committed.
            await _record_settlement_send_failure(session, payment=payment, order=order, exc=send_exc)
            return
        if payment.is_wallet_topup:
            await notify_wallet_topup_ok(bot, session, payment, user.telegram_id)
        elif order and is_delivered(order):
            # An undelivered order got the «در حال آماده‌سازی» card above; its staff got the
            # stuck-delivery notice, never a «تحویل‌شده» one.
            plan = await session.get(Plan, order.plan_id) if order.plan_id else None
            await notify_new_subscription(
                bot,
                session,
                order=order,
                user_tg_id=user.telegram_id,
                user_name=user.full_name or user.username,
                plan_name=plan.name if plan else None,
                needs_approval=False,
            )
    finally:
        if should_close:
            try:
                await bot.session.close()
            except Exception:
                logger.debug("notify_after_settlement: ignored failure", exc_info=True)


class PspCheckOutcome(str, Enum):
    """What a customer's «بررسی پرداخت» tap found."""

    SETTLED = "settled"
    REVIEW = "review"
    PENDING = "pending"
    CLOSED = "closed"


async def _owned_psp_settlement(
    session: AsyncSession, *, settlement_id: int, user_id: int, shop_id: int | None
) -> PaymentSettlement:
    settlement = await session.get(PaymentSettlement, int(settlement_id))
    payment = await session.get(Payment, int(settlement.payment_id)) if settlement else None
    if (
        settlement is None
        or payment is None
        or settlement.channel != CHANNEL_PSP
        or int(payment.user_id) != int(user_id)
        or not _shop_ids_equal(settlement.shop_owner_id, shop_id)
    ):
        raise ValueError("این پرداخت پیدا نشد")
    return settlement


# Each «بررسی پرداخت» tap may call the gateway; one check per settlement per window is enough.
PSP_CHECK_THROTTLE_SECONDS = 10.0
_PSP_CHECK_RECENT_LIMIT = 1000
_recent_psp_checks: dict[int, float] = {}


def claim_psp_check_slot(settlement_id: int) -> bool:
    """False when this settlement was checked within the throttle window (bot and Mini App share it)."""
    now = time.monotonic()
    last = _recent_psp_checks.get(int(settlement_id))
    if last is not None and now - last < PSP_CHECK_THROTTLE_SECONDS:
        return False
    if len(_recent_psp_checks) >= _PSP_CHECK_RECENT_LIMIT:
        _recent_psp_checks.pop(next(iter(_recent_psp_checks)))
    _recent_psp_checks[int(settlement_id)] = now
    return True


async def check_psp_payment(
    session: AsyncSession, *, settlement_id: int, user_id: int, shop_id: int | None
) -> PspCheckOutcome:
    """Re-verify the customer's own open gateway payment now, as the poller would.

    Only the payer, inside the settlement's shop, may trigger it. A settled payment
    is delivered once (``deliver_psp_once``), whichever path settled it.
    """
    settlement = await _owned_psp_settlement(
        session, settlement_id=settlement_id, user_id=user_id, shop_id=shop_id
    )
    params = _psp_poll_callback_params(settlement)
    if settlement.status == SettlementStatus.AWAITING.value and params is not None:
        try:
            settlement = await complete_psp_return(
                session,
                provider=str(settlement.provider),
                settlement_id=int(settlement.id),
                callback_params=params,
                reseller_id=settlement.shop_owner_id,
            )
        except ValueError:
            logger.info("psp check not verified yet settlement=%s", settlement.id)
            await session.refresh(settlement)
    if settlement.status == SettlementStatus.SETTLED.value:
        await deliver_psp_once(session, settlement)
        return PspCheckOutcome.SETTLED
    if is_in_review(settlement):
        return PspCheckOutcome.REVIEW
    if settlement.status in _OPEN_STATUSES:
        return PspCheckOutcome.PENDING
    return PspCheckOutcome.CLOSED
