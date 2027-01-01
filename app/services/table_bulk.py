"""Bulk table operations for web panel — parallel to per-row actions."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, Payment, PaymentStatus, Ticket
from app.services.account_hold_guard import customer_hold_open
from app.services.db_safe import reload_expired
from app.services.delivery_recovery_policy import is_delivered
from app.services.orders import DeliveryAttempt
from app.services.shop_scope import platform_may_review_payment
from app.services.shop_closing import assert_may_close
from app.services.staff_audit import actor_from_staff
from app.services.ticket_scope import staff_ticket_in_scope
from app.services.undelivered_orders import approved_payment_of, assert_outcome_known, deliver_or_report

logger = logging.getLogger(__name__)

MAX_BULK = 50


def parse_bulk_ids(raw: Iterable[str | int]) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for item in raw:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if n <= 0 or n in seen:
            continue
        seen.add(n)
        out.append(n)
        if len(out) >= MAX_BULK:
            break
    return out


def sanitize_return_to(raw: str, *, default: str) -> str:
    """Allow only same-origin relative paths (no open redirects / scheme-relative)."""
    path = (raw or "").strip() or default
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "://" in path
        or "\\" in path
        or any(ord(ch) < 32 for ch in path)
    ):
        return default
    parts = urlsplit(path)
    # Drop flash/cache bust params so we can re-append cleanly
    q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in {"ok", "err", "_"}
    ]
    return urlunsplit(("", "", parts.path, urlencode(q), ""))


def redirect_bulk(return_to: str, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    import time

    q: list[tuple[str, str]] = []
    if ok:
        q.append(("ok", ok))
    if err:
        q.append(("err", err))
    q.append(("_", str(int(time.time()))))
    sep = "&" if "?" in return_to else "?"
    return RedirectResponse(
        f"{return_to}{sep}{urlencode(q, quote_via=quote)}",
        status_code=303,
    )


def _payment_in_scope(staff: dict, payment: Payment, order: Order | None) -> bool:
    from app.services.shop_scope import ShopScopeError, require_shop_owner_id

    if staff.get("role") == "admin":
        return platform_may_review_payment(payment, order)
    try:
        rid = require_shop_owner_id(staff)
    except ShopScopeError:
        return False
    if payment.is_wallet_topup:
        return False
    if not order or order.reseller_id != rid:
        return False
    return True


def order_bulk_ops(order: Order, payment: Payment | None) -> set[str]:
    """Mirror finance.html row-action eligibility (excludes receipt view)."""
    ops: set[str] = set()
    pay_pending = bool(payment and payment.status == PaymentStatus.PENDING.value)
    st = order.status
    if pay_pending:
        return {"approve", "reject", "cancel"}
    if st == OrderStatus.PAID.value:
        ops.add("approve")
    elif st == OrderStatus.AWAITING_APPROVAL.value:
        ops.update({"approve", "reject", "cancel"})
    elif st in {OrderStatus.PENDING.value, OrderStatus.AWAITING_RECEIPT.value}:
        ops.update({"approve", "reject", "cancel"})
    elif st == OrderStatus.REJECTED.value:
        ops.add("cancel")
    return ops


def _notice_shop_id(staff: dict) -> int | None:
    """The shop whose staff act, so their notices stay in that shop; None for platform staff."""
    from app.services.shop_scope import is_platform_admin, shop_owner_id

    return None if is_platform_admin(staff) else shop_owner_id(staff)


async def bulk_toggle_block(
    session: AsyncSession,
    staff: dict,
    user_ids: list[int],
    *,
    block: bool,
) -> tuple[int, int]:
    from app.services.notifications import actor_label_from_staff, notify_account_edit
    from app.services.shop_scope import ShopScopeError, assert_bot_user_in_scope
    from app.services.users import is_protected_admin

    ids = parse_bulk_ids(user_ids)
    ok = fail = 0
    actor = actor_label_from_staff(staff)
    notice_shop = _notice_shop_id(staff)
    for uid in ids:
        user = await session.get(BotUser, uid)
        if not user:
            fail += 1
            continue
        try:
            assert_bot_user_in_scope(staff, user)
        except ShopScopeError:
            fail += 1
            continue
        if is_protected_admin(user):
            fail += 1
            continue
        if block and user.is_blocked:
            fail += 1
            continue
        if not block and (not user.is_blocked or await customer_hold_open(session, int(user.id), None)):
            fail += 1
            continue
        user.is_blocked = block
        await session.flush()
        try:
            await notify_account_edit(
                session,
                user=user,
                event="block" if block else "unblock",
                actor=actor,
                shop_id=notice_shop,
            )
        except Exception:
            logger.debug("bulk block notify failed uid=%s", uid, exc_info=True)
        ok += 1
    if ok:
        await session.commit()
    return ok, fail


async def bulk_delete_users(
    session: AsyncSession,
    staff: dict,
    user_ids: list[int],
    *,
    reason: str,
) -> tuple[int, int]:
    from app.services.notifications import actor_label_from_staff, notify_account_edit
    from app.services.shop_scope import ShopScopeError, assert_bot_user_in_scope
    from app.services.users import delete_bot_user, is_protected_admin

    reason = (reason or "").strip()
    if len(reason) < 3:
        return 0, len(parse_bulk_ids(user_ids))

    ids = parse_bulk_ids(user_ids)
    ok = fail = 0
    actor = actor_label_from_staff(staff)
    notice_shop = _notice_shop_id(staff)
    actor_id = None
    try:
        actor_id = int(staff.get("user_id") or 0) or None
    except (TypeError, ValueError):
        actor_id = None

    for uid in ids:
        user = await session.get(BotUser, uid)
        if not user:
            fail += 1
            continue
        try:
            assert_bot_user_in_scope(staff, user)
        except ShopScopeError:
            fail += 1
            continue
        if is_protected_admin(user) or user.role == "admin":
            fail += 1
            continue
        try:
            await assert_may_close(session, uid)
            await notify_account_edit(
                session,
                user=user,
                event="user_delete",
                reason=reason,
                actor=actor,
                shop_id=notice_shop,
            )
            await delete_bot_user(session, uid, actor_user_id=actor_id)
            ok += 1
        except Exception:
            logger.debug("bulk delete failed uid=%s", uid, exc_info=True)
            fail += 1
            try:
                await session.rollback()
            except Exception:
                logger.debug("bulk_delete_users: ignored failure", exc_info=True)
    if ok:
        try:
            await session.commit()
        except Exception:
            logger.exception("bulk delete commit failed")
    return ok, fail


async def bulk_renew_users(
    session: AsyncSession,
    staff: dict,
    user_ids: list[int],
    *,
    renewed: list[tuple[BotUser, str]] | None = None,
) -> tuple[int, int]:
    """Renew each user's critical service; ``renewed``, when given, receives (user, panel username) of each success."""
    from app.services.shop_scope import ShopScopeError, assert_bot_user_in_scope, resolve_shop_scope_id
    from app.services.users_quick import quick_renew_user

    ids = parse_bulk_ids(user_ids)
    ok = fail = 0
    for uid in ids:
        user = await session.get(BotUser, uid)
        if not user:
            fail += 1
            continue
        try:
            assert_bot_user_in_scope(staff, user)
        except ShopScopeError:
            fail += 1
            continue
        try:
            service, _label = await quick_renew_user(
                session, user, service_id=None, staff=staff, shop_id=resolve_shop_scope_id(staff)
            )
            ok += 1
            if renewed is not None:
                renewed.append((user, service.pg_username or ""))
        except Exception:
            logger.debug("bulk renew failed uid=%s", uid, exc_info=True)
            fail += 1
    if ok:
        await session.commit()
    return ok, fail


async def bulk_close_bot_tickets(
    session: AsyncSession,
    staff: dict,
    ticket_ids: list[int],
) -> tuple[int, int]:
    ids = parse_bulk_ids(ticket_ids)
    ok = fail = 0
    for tid in ids:
        ticket = await session.get(Ticket, tid)
        if not ticket or ticket.status == "closed":
            fail += 1
            continue
        if not staff_ticket_in_scope(staff, ticket):
            fail += 1
            continue
        ticket.status = "closed"
        ok += 1
    if ok:
        await session.commit()
    return ok, fail


async def _notify_bulk_approved(
    session: AsyncSession,
    approved: list[tuple[Payment | None, Order | None]],
) -> None:
    """Deliver subscription/top-up notices after bulk approval commits (best-effort, throttled)."""
    # Local imports: delivery and payment_settlement form a cycle with bulk helpers.
    from app.services.delivery import send_delivery_to_user
    from app.services.delivery_failures import note_delivery_send_failure
    from app.services.payment_settlement import notify_after_settlement
    from app.services.reseller_bots import open_notify_bot_for_user

    for payment, order in approved:
        # A later item of the batch may have failed and rolled the session back.
        await reload_expired(session, payment, order)
        if payment is not None:
            try:
                await notify_after_settlement(session, payment, order)
            except Exception:
                logger.warning("bulk approve notify failed payment=%s", payment.id, exc_info=True)
            await asyncio.sleep(0.05)
            continue
        if order is None or not order.user_id:
            continue
        user = await session.get(BotUser, int(order.user_id))
        if not user or not user.telegram_id:
            continue
        try:
            bot, should_close = await open_notify_bot_for_user(
                session, user, shop_id=order.reseller_id
            )
            try:
                await send_delivery_to_user(bot, user.telegram_id, session, None, order)
            finally:
                if should_close:
                    await bot.session.close()
        except Exception as exc:
            await note_delivery_send_failure(session, order=order, payment=None, error=str(exc))
            logger.warning("bulk order delivery notify failed order=%s", order.id, exc_info=True)
        await asyncio.sleep(0.05)


async def _notify_bulk_rejected(
    session: AsyncSession,
    rejected: list[tuple[int, int | None]],
) -> None:
    """Tell each customer whose order or payment was rejected in bulk (best-effort, throttled)."""
    # Local imports: payer_notify pulls in bot modules.
    from app.services.payer_notify import notify_payer
    from app.services.receipt_rejection import DEFAULT_REJECT_TEXT
    from app.services.personal_texts import general_text
    from app.services.support_button import support_markup
    from app.services.users import get_all_settings

    payer_ids = {user_id for user_id, _ in rejected}
    people = {int(user.id): user for user in await session.scalars(select(BotUser).where(BotUser.id.in_(payer_ids)))}
    settings_cache: dict[int | None, dict[str, str]] = {}
    for user_id, shop_id in rejected:
        if shop_id not in settings_cache:
            settings_cache[shop_id] = await get_all_settings(session, reseller_id=shop_id)
        ui = settings_cache[shop_id]
        text, send_kw = general_text(
            ui, ui.get("payment_reject_text") or DEFAULT_REJECT_TEXT, people.get(user_id), title="❌ پرداخت رد شد"
        )
        await notify_payer(
            session,
            user_id,
            title="❌ پرداخت رد شد",
            body=text,
            send_kw=send_kw,
            shop_id=shop_id,
            reply_markup=support_markup(),
        )
        await asyncio.sleep(0.05)


def _receipt_approval(session: AsyncSession, staff: dict, payment: Payment) -> Callable[[DeliveryAttempt], Awaitable[Order | None]]:
    # Looked up on use, like the other order functions here: the order module imports half the services.
    from app.services.orders import approve_payment

    actor = actor_from_staff(staff, shop_id=None)
    return lambda attempt: approve_payment(session, payment, reviewer_tg=0, actor=actor, attempt=attempt)


def _paid_delivery(session: AsyncSession, order: Order) -> Callable[[DeliveryAttempt], Awaitable[Order]]:
    from app.services.orders import fulfill_paid_order

    # Must route renew/addon/reseller_app — deliver_order alone would seal mutation orders without applying.
    return lambda attempt: fulfill_paid_order(session, order, attempt=attempt)


def _manual_approval(session: AsyncSession, order: Order) -> Callable[[DeliveryAttempt], Awaitable[tuple[Order, Payment]]]:
    from app.services.orders import manual_fulfill_unpaid_order

    return lambda attempt: manual_fulfill_unpaid_order(session, order, note="web bulk approve", attempt=attempt)


async def bulk_order_action(
    session: AsyncSession,
    staff: dict,
    order_ids: list[int],
    action: str,
) -> tuple[int, int]:
    from app.services.orders import cancel_order, claim_order_awaiting_approval, reject_order
    from app.services.shop_scope import ShopScopeError, assert_order_in_scope

    ids = parse_bulk_ids(order_ids)
    ok = fail = 0
    approved_notices: list[tuple[Payment | None, Order | None]] = []
    rejected_notices: list[tuple[int, int | None]] = []
    for oid in ids:
        order = await session.get(Order, oid)
        if not order:
            fail += 1
            continue
        if order.reseller_id and staff.get("role") == "admin":
            fail += 1
            continue
        if staff.get("role") != "admin":
            try:
                assert_order_in_scope(staff, order)
            except ShopScopeError:
                fail += 1
                continue
        result = await session.execute(
            select(Payment)
            .where(Payment.order_id == oid)
            .order_by(Payment.id.desc())
            .limit(1)
        )
        payment = result.scalar_one_or_none()
        allowed = order_bulk_ops(order, payment)
        if action not in allowed:
            fail += 1
            continue
        try:
            if action == "approve":
                assert_outcome_known(payment)
                if payment and payment.status == PaymentStatus.PENDING.value:
                    # Mirror single-order approve: pending receipt needs payments perm.
                    if staff.get("role") != "admin":
                        perms = staff.get("permissions") or []
                        if "payments" not in perms:
                            fail += 1
                            continue
                    approved_order = await deliver_or_report(session, oid, _receipt_approval(session, staff, payment))
                    approved_notices.append((payment, approved_order or order))
                elif order.status == OrderStatus.PAID.value:
                    order = await deliver_or_report(session, oid, _paid_delivery(session, order))
                    approved_notices.append((payment, order))
                elif order.status in {
                    OrderStatus.PENDING.value,
                    OrderStatus.AWAITING_RECEIPT.value,
                }:
                    fulfilled_order, created_payment = await deliver_or_report(
                        session, oid, _manual_approval(session, order)
                    )
                    approved_notices.append((created_payment, fulfilled_order))
                elif order.status == OrderStatus.AWAITING_APPROVAL.value:
                    # Pending staff approval with no receipt path — claim it, then fulfill.
                    order = await claim_order_awaiting_approval(session, order)
                    order = await deliver_or_report(session, oid, _paid_delivery(session, order))
                    approved_notices.append((payment, order))
                else:
                    fail += 1
                    continue
            elif action == "reject":
                await reject_order(session, order, note="web bulk reject")
                if order.user_id:
                    rejected_notices.append((int(order.user_id), order.reseller_id))
            elif action == "cancel":
                await cancel_order(session, order)
            else:
                fail += 1
                continue
            ok += 1
        except Exception:
            logger.warning("bulk order action failed oid=%s action=%s", oid, action, exc_info=True)
            fail += 1
    if ok:
        await session.commit()
    if approved_notices:
        await _notify_bulk_approved(session, approved_notices)
    if rejected_notices:
        await _notify_bulk_rejected(session, rejected_notices)
    return ok, fail


async def bulk_payment_action(
    session: AsyncSession,
    staff: dict,
    payment_ids: list[int],
    action: str,
) -> tuple[int, int]:
    from app.services.orders import reject_payment
    from app.services.shop_scope import payment_shop_id

    ids = parse_bulk_ids(payment_ids)
    ok = fail = 0
    approved_notices: list[tuple[Payment | None, Order | None]] = []
    rejected_notices: list[tuple[int, int | None]] = []
    for pid in ids:
        payment = await session.get(Payment, pid)
        if not payment or payment.status != PaymentStatus.PENDING.value:
            fail += 1
            continue
        order = await session.get(Order, payment.order_id) if payment.order_id else None
        if not _payment_in_scope(staff, payment, order):
            fail += 1
            continue
        try:
            if action == "approve":
                approved_order = await deliver_or_report(
                    session, int(payment.order_id) if payment.order_id else None,
                    _receipt_approval(session, staff, payment),
                )
                approved_notices.append((payment, approved_order or order))
            elif action == "reject":
                await reject_payment(session, payment, reviewer_tg=0, actor=actor_from_staff(staff, shop_id=None))
                if payment.user_id:
                    rejected_notices.append((int(payment.user_id), payment_shop_id(payment, order)))
            else:
                fail += 1
                continue
            ok += 1
        except Exception:
            logger.warning("bulk payment action failed pid=%s action=%s", pid, action, exc_info=True)
            fail += 1
    if ok:
        await session.commit()
    if approved_notices:
        await _notify_bulk_approved(session, approved_notices)
    if rejected_notices:
        await _notify_bulk_rejected(session, rejected_notices)
    return ok, fail


async def bulk_retry_delivery(
    session: AsyncSession,
    staff: dict,
    order_ids: list[int],
) -> tuple[int, int]:
    """Retry failed deliveries — mirrors /orders/{id}/retry-delivery."""
    from app.services.shop_scope import ShopScopeError, assert_order_retry_in_scope
    from app.services.delivery_failures import retry_delivery

    ids = parse_bulk_ids(order_ids)
    ok = fail = 0
    for oid in ids:
        order = await session.get(Order, oid)
        if not order:
            fail += 1
            continue
        try:
            assert_order_retry_in_scope(staff, order)
        except ShopScopeError:
            fail += 1
            continue
        try:
            # One tick for a whole page is no decision about a service the panel may already hold.
            if not is_delivered(order):
                assert_outcome_known(await approved_payment_of(session, oid))
            await retry_delivery(session, oid)
            ok += 1
        except Exception:
            logger.debug("bulk retry delivery failed oid=%s", oid, exc_info=True)
            fail += 1
    return ok, fail
