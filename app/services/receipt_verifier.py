"""One synchronous review per card order photo, delegated to the shop's external verifier."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.py_compat import timeout as asyncio_timeout
from app.db.models import Order, OrderStatus, Payment, PaymentMethod, PaymentStatus
from app.services.approval_rule import ApprovalLimits
from app.services.receipt_risk import REASON_UNASSESSED, ReceiptRisk
from app.services.receipt_verifier_config import Endpoint, Outcome, record_outcome, route_of, saved_endpoint
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.url_safety import ensure_host_resolves_public

logger = logging.getLogger(__name__)
Decision = Literal["approve", "reject", "review"]
MAX_RESPONSE = 4096
# Below the updates one bot handles at once, so a slow verifier cannot occupy a whole shop bot.
MAX_CALLS_PER_SHOP = 4
# A one-pixel PNG: the connection test shows no real receipt.
TEST_IMAGE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
_running_calls: Counter[int | None] = Counter()


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receipt_id: str
    decision: Decision


@dataclass(frozen=True, slots=True)
class Evidence:
    shop_id: int | None
    image: bytes = field(repr=False)
    duplicate: bool
    risk: ReceiptRisk | None
    limits: ApprovalLimits


async def is_delegated(session: AsyncSession, shop_id: int | None) -> bool:
    """Whether new card orders of this shop are reserved for its verifier or staff."""
    return await route_of(session, shop_id) is not None


async def destination_for_verifier(session: AsyncSession, shop_id: int | None, number: str) -> str | None:
    if not await is_delegated(session, shop_id):
        return None
    # A missing destination must never switch the order back to timed approval.
    return encrypt_secret(number) or ""


class UnusableReply(ValueError):
    """An answer that decides nothing; ``outcome`` says why."""

    def __init__(self, outcome: Outcome) -> None:
        super().__init__(outcome.value)
        self.outcome = outcome


@dataclass(frozen=True, slots=True)
class Reply:
    decision: Decision
    outcome: Outcome


async def request_verdict(client: httpx.AsyncClient, endpoint: Endpoint, payload: dict[str, object]) -> Decision:
    receipt_id = str(payload["receipt_id"])
    headers = {"Authorization": f"Bearer {endpoint.token}", "Idempotency-Key": receipt_id, "Accept-Encoding": "identity"}
    async with client.stream("POST", endpoint.url, json=payload, headers=headers) as response:
        if response.status_code in (401, 403):
            raise UnusableReply(Outcome.DENIED)
        if response.status_code != 200:
            raise UnusableReply(Outcome.HTTP_ERROR)
        if response.headers.get("content-encoding", "identity") != "identity":
            raise UnusableReply(Outcome.BAD_REPLY)
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > MAX_RESPONSE:
                raise UnusableReply(Outcome.BAD_REPLY)
            body.extend(chunk)
        reply = Verdict.model_validate_json(body)
        if reply.receipt_id != receipt_id:
            raise UnusableReply(Outcome.BAD_REPLY)
        return reply.decision


def not_handed_over() -> ColumnElement[bool]:
    """Staff were not asked about the payment's current receipt yet."""
    return or_(Payment.verifier_handoff_at.is_(None), Payment.verifier_handoff_at < Payment.receipt_at)


async def claim_handoff(session: AsyncSession, payment_id: int) -> bool:
    """Reserve the one review card of a delegated receipt; False when it was sent or decided. Commits."""
    claimed = await session.execute(
        update(Payment)
        .where(
            Payment.id == int(payment_id), Payment.status == PaymentStatus.PENDING.value,
            Payment.verifier_destination.is_not(None), not_handed_over(),
        )
        .values(verifier_handoff_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return claimed.rowcount == 1


def _outcome_of(error: Exception) -> Outcome:
    if isinstance(error, UnusableReply):
        return error.outcome
    # An answer that is not the contract's JSON; everything else never got an answer.
    return Outcome.BAD_REPLY if isinstance(error, ValidationError) else Outcome.UNREACHABLE


async def _call(endpoint: Endpoint, payload: dict[str, object], image: bytes, *, shop_id: int | None) -> Reply:
    """One bounded request; a busy shop, a timeout or an unusable reply means staff decide."""
    if _running_calls[shop_id] >= MAX_CALLS_PER_SHOP:
        logger.warning("Receipt verifier busy payment=%s", payload["payment_id"])
        return Reply("review", Outcome.BUSY)
    _running_calls[shop_id] += 1
    try:
        async with asyncio_timeout(12), httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
            if endpoint.is_public_only:
                await ensure_host_resolves_public(urlsplit(endpoint.url).hostname or "")
            payload["image_base64"] = base64.b64encode(image).decode("ascii")
            return Reply(await request_verdict(client, endpoint, payload), Outcome.OK)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        outcome = _outcome_of(exc)
        logger.warning("Receipt verification unavailable payment=%s outcome=%s", payload["payment_id"], outcome.value)
        return Reply("review", outcome)
    finally:
        _running_calls[shop_id] -= 1
        if not _running_calls[shop_id]:
            del _running_calls[shop_id]


async def check_connection(session: AsyncSession, shop_id: int | None) -> Outcome:
    """Send the saved service one made-up receipt (payment and order 0) and keep how it answered."""
    endpoint = await saved_endpoint(session, shop_id)
    if endpoint is None:
        # The sealed token can no longer be read (the server's secret changed).
        return Outcome.DENIED
    now = datetime.now(timezone.utc).isoformat()
    payload: dict[str, object] = {
        "version": 1, "receipt_id": secrets.token_hex(32), "shop_id": shop_id, "payment_id": 0,
        "order_id": 0, "amount": 1000, "currency": get_settings().currency, "payment_created_at": now, "receipt_at": now,
        "destination_card": "0" * 16, "max_amount": 0, "returning_only": False, "duplicate": False,
        "paid_order_count": 0, "risk": None,
    }
    await session.commit()
    reply = await _call(endpoint, payload, TEST_IMAGE, shop_id=shop_id)
    await record_outcome(session, shop_id, endpoint, reply.outcome)
    return reply.outcome


async def _purchase_count(session: AsyncSession, user_id: int, shop_id: int | None) -> int:
    return int(await session.scalar(select(func.count(Order.id)).where(
        Order.user_id == user_id, Order.reseller_id == shop_id,
        Order.status == OrderStatus.DELIVERED.value, Order.amount > 0,
    )) or 0)


async def verify_photo(session: AsyncSession, payment: Payment, evidence: Evidence) -> Decision:
    """Bind the reply to this exact pending receipt. A concurrent staff decision wins."""
    route = await route_of(session, evidence.shop_id)
    endpoint = route.endpoint if route else None
    if not endpoint or not evidence.image or not payment.receipt_at or not payment.receipt_file_id:
        return "review"
    card = decrypt_secret(payment.verifier_destination)
    if not card or not re.fullmatch("[0-9]{16,19}", card):
        return "review"
    scope = select(Payment).join(Order, Order.id == Payment.order_id).where(
        Payment.id == payment.id, Payment.order_id == payment.order_id, Payment.user_id == payment.user_id,
        Order.user_id == payment.user_id, Order.reseller_id == evidence.shop_id,
        Order.status == OrderStatus.AWAITING_APPROVAL.value, Order.amount == payment.amount,
        Payment.status == PaymentStatus.PENDING.value, Payment.method == PaymentMethod.CARD.value,
        Payment.is_wallet_topup.is_(False), Payment.receipt_at == payment.receipt_at,
        Payment.receipt_file_id == payment.receipt_file_id, Payment.amount == payment.amount,
        Payment.verifier_destination == payment.verifier_destination,
    )
    if await session.scalar(scope) is None:
        return "review"
    stamp = payment.receipt_at.isoformat()
    key = hashlib.sha256(f"{payment.id}:{stamp}:{payment.receipt_file_id}".encode()).hexdigest()
    payload = {
        "version": 1, "receipt_id": key, "shop_id": evidence.shop_id, "payment_id": payment.id,
        "order_id": payment.order_id, "amount": payment.amount, "currency": get_settings().currency,
        "payment_created_at": payment.created_at.isoformat(), "receipt_at": stamp,
        "destination_card": card, "max_amount": evidence.limits.max_amount,
        "returning_only": evidence.limits.returning_only, "duplicate": evidence.duplicate,
        "paid_order_count": await _purchase_count(session, payment.user_id, evidence.shop_id),
        "risk": {"level": evidence.risk.level, "reasons": evidence.risk.reasons} if evidence.risk else None,
    }
    await session.commit()
    reply = await _call(endpoint, payload, evidence.image, shop_id=evidence.shop_id)
    await record_outcome(session, evidence.shop_id, endpoint, reply.outcome)
    decision = reply.decision
    if evidence.risk and REASON_UNASSESSED in evidence.risk.reasons:
        decision = "review"
    current = scope if decision == "review" else scope.with_for_update()
    if await session.scalar(current) is None:
        await session.refresh(payment)
        return "review"
    return decision
