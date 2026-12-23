"""Receipt review outside the bot chat (Mini App) for platform admins and shop owners.

A platform admin reviews platform payments; a shop owner with the shop's ``payments``
permission reviews that shop's payments. Every action re-checks the payment with the
bot's ``reseller_can_review_payment`` under the reviewer's shop, then uses the bot's
claim-based approve and reject, so a payment is approved or rejected once whoever
taps first, in the bot or here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, Payment, Plan, Role
from app.services.customer_trust import Trust, trust_of_many
from app.services.miniapp_auth import resolve_mini_persona
from app.services.orders import reject_payment
from app.services.payment_review_actions import execute_payment_approve
from app.services.payment_receipts import photo_counts, receipt_file_id
from app.services.receipt_texts import texts_of_payments
from app.services.receipt_files import fetch_telegram_file, payment_bot_token
from app.services.receipt_reject_reasons import RejectReasonError, get_reason, list_reasons, picker_items
from app.services.receipt_rejection import tell_payer_rejected
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.resellers import get_reseller_profile, has_bot_perm, reseller_can_review_payment
from app.services.shop_scope import payment_shop_id, pending_receipt_clause
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id

logger = logging.getLogger(__name__)

QUEUE_LIMIT = 20
STARS_RECEIPT_PREFIX = "stars:"


class ReviewError(ValueError):
    """A review rule the reviewer must see (Persian, safe to show)."""


class ReviewDenied(ReviewError):
    """The caller does not review receipts here."""


class ReviewNotFound(ReviewError):
    """No such payment in the reviewer's scope (existence is not revealed)."""


@dataclass(slots=True)
class Reviewer:
    user: BotUser
    shop_id: int | None


async def mini_reviewer(
    session: AsyncSession,
    user: BotUser,
    *,
    shop_scope_id: int | None = None,
) -> Reviewer:
    """The caller's review scope.

    Platform Mini App: admin → platform payments; reseller with ``payments`` → own shop.
    Shop Mini App (``shop_scope_id`` set): only that shop's owner with ``payments`` —
    never platform-admin scope and never another shop's queue.
    """
    if shop_scope_id is not None:
        if int(user.id) != int(shop_scope_id):
            raise ReviewDenied("بررسی رسیدها برای حساب شما فعال نیست")
        profile = await get_reseller_profile(session, int(user.id))
        if profile is not None and has_bot_perm(profile, "payments"):
            return Reviewer(user=user, shop_id=int(shop_scope_id))
        raise ReviewDenied("بررسی رسیدها برای حساب شما فعال نیست")
    persona = resolve_mini_persona(user)
    if persona == "admin" and (user.role or "") == Role.ADMIN.value:
        return Reviewer(user=user, shop_id=None)
    if persona == "reseller":
        profile = await get_reseller_profile(session, int(user.id))
        if profile is not None and has_bot_perm(profile, "payments"):
            return Reviewer(user=user, shop_id=int(user.id))
    raise ReviewDenied("بررسی رسیدها برای حساب شما فعال نیست")


async def may_review_receipts(
    session: AsyncSession,
    user: BotUser,
    *,
    shop_scope_id: int | None = None,
) -> bool:
    try:
        await mini_reviewer(session, user, shop_scope_id=shop_scope_id)
    except ReviewDenied:
        return False
    return True


def _iso(value) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _payer_label(user: BotUser | None) -> str:
    if user is None:
        return ""
    if user.full_name:
        return user.full_name
    return f"@{user.username}" if user.username else str(user.telegram_id or "")


def _trust_item(trust: Trust) -> dict[str, object]:
    return {"score": trust.score, "label": trust.label, "low": trust.is_low}


def _queue_scope(shop_id: int | None):
    return (
        select(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(pending_receipt_clause(shop_id), ~Payment.receipt_file_id.startswith(STARS_RECEIPT_PREFIX))
    )


async def review_queue(session: AsyncSession, reviewer: Reviewer, *, limit: int = QUEUE_LIMIT) -> dict:
    """Oldest receipts first, with the payer and plan loaded in the same query."""
    scope = _queue_scope(reviewer.shop_id)
    total = await session.scalar(select(func.count()).select_from(scope.subquery()))
    rows = (
        await session.execute(
            scope.add_columns(BotUser, Plan.name)
            .outerjoin(BotUser, BotUser.id == Payment.user_id)
            .outerjoin(Plan, Plan.id == Order.plan_id)
            .order_by(Payment.id.asc())
            .limit(limit)
        )
    ).all()
    standing = await trust_of_many(session, reviewer.shop_id, {int(payment.user_id) for payment, _payer, _plan in rows})
    items = [
        {
            "id": int(payment.id),
            "amount": int(payment.amount or 0),
            "kind": "topup" if payment.is_wallet_topup else "order",
            "order_id": int(payment.order_id) if payment.order_id else None,
            "plan_name": plan_name or "",
            "payer": _payer_label(payer),
            "created_at": _iso(payment.created_at),
            "trust": _trust_item(standing[int(payment.user_id)]),
        }
        for payment, payer, plan_name in rows
    ]
    texts = await texts_of_payments(session, [item["id"] for item in items])
    photos = await photo_counts(session, [payment for payment, _payer, _plan in rows])
    for item in items:
        item.update(texts=texts.get(item["id"], []), has_photo=photos[item["id"]] > 0)
    reasons = await list_reasons(session, reviewer.shop_id) if items else []
    return {"items": items, "total": int(total or 0), "reasons": picker_items(reasons)}


async def _reviewable_payment(session: AsyncSession, reviewer: Reviewer, payment_id: int) -> tuple[Payment, Order | None]:
    payment = await session.get(Payment, int(payment_id))
    if payment is None:
        raise ReviewNotFound("پرداخت پیدا نشد")
    token = set_shop_reseller_id(reviewer.shop_id)
    try:
        allowed = await reseller_can_review_payment(session, reviewer.user, payment)
    finally:
        reset_shop_reseller_id(token)
    if not allowed:
        raise ReviewNotFound("پرداخت پیدا نشد")
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    return payment, order


async def receipt_image(session: AsyncSession, reviewer: Reviewer, payment_id: int) -> tuple[bytes, str]:
    """The receipt photo, read with the token of the bot that received it."""
    payment, order = await _reviewable_payment(session, reviewer, payment_id)
    file_id = (await receipt_file_id(session, payment, 0) or "").strip()
    if not file_id or file_id.startswith(STARS_RECEIPT_PREFIX):
        raise ReviewNotFound("این پرداخت رسید تصویری ندارد")
    token = await payment_bot_token(session, payment, order=order, payer_reseller_id=payment_shop_id(payment, order))
    if not token:
        raise ReviewError("ربات این پرداخت در دسترس نیست")
    try:
        fetched = await fetch_telegram_file(token, file_id)
    except (httpx.HTTPError, ValueError):
        logger.warning("mini review receipt download failed payment=%s", payment_id, exc_info=True)
        fetched = None
    if fetched is None:
        raise ReviewError("دریافت رسید از تلگرام ناموفق بود")
    return fetched


async def _open_payer_bot(session: AsyncSession, payment: Payment, order: Order | None):
    payer = await session.get(BotUser, int(payment.user_id))
    try:
        return await open_notify_bot_for_user(session, payer, shop_id=payment_shop_id(payment, order))
    except ShopBotUnavailable as exc:
        raise ReviewError("ربات فروشگاه برای اطلاع‌رسانی به مشتری در دسترس نیست") from exc


async def approve_receipt(session: AsyncSession, reviewer: Reviewer, payment_id: int) -> str:
    """Approve once (credit or deliver, then tell the payer); returns the reviewer's message."""
    payment, order = await _reviewable_payment(session, reviewer, payment_id)
    bot, should_close = await _open_payer_bot(session, payment, order)
    try:
        result = await execute_payment_approve(
            session, payment, reviewer_tg=int(reviewer.user.telegram_id), bot=bot, source="mini:approve",
        )
    finally:
        if should_close:
            await bot.session.close()
    if not result.ok:
        raise ReviewError(result.alert_fa or "تأیید ناموفق بود")
    return result.alert_fa


async def reject_receipt(session: AsyncSession, reviewer: Reviewer, payment_id: int, reason_ref: object) -> None:
    """Reject once with a reason of the payment's shop, and tell the payer why."""
    payment, order = await _reviewable_payment(session, reviewer, payment_id)
    try:
        reason = await get_reason(session, payment_shop_id(payment, order), reason_ref)
    except RejectReasonError as exc:
        raise ReviewError(str(exc)) from exc
    bot, should_close = await _open_payer_bot(session, payment, order)
    try:
        await reject_payment(session, payment, int(reviewer.user.telegram_id), reason=reason, bot=bot)
    except ValueError as exc:
        raise ReviewError(str(exc) or "این پرداخت قابل رد نیست") from exc
    finally:
        if should_close:
            await bot.session.close()
    await tell_payer_rejected(session, payment, reason)
