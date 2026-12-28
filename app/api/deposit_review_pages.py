"""«بررسی واریز»: the page of one receipt that waits for review, with its deposit's earlier uses.

Reading and deciding need ``payments`` in the payment's own shop; accepting a used deposit also needs
``deposit_override``. Rules live in ``app.services.deposit_review``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deposit_pages import PAGE, DepositForm, may_override, result_text, shop_of, typed_values
from app.db.models import BotUser, Order, Payment
from app.services.authz import authz_from_staff, can_shop
from app.services.db_safe import rollback_quiet
from app.services.deposit_ledger import PERMISSION, DepositError
from app.services.deposit_review import NOT_WAITING, allow_reuse, load_review, save_facts
from app.services.deposit_text import paid_on_text
from app.services.orders import approve_payment
from app.services.payment_receipts import photo_counts
from app.services.receipt_texts import texts_of
from app.services.payment_settlement import notify_after_settlement
from app.services.redact import operator_error
from app.services.staff_audit import actor_from_staff
from app.services.undelivered_orders import UndeliveredOrder, deliver_or_report

logger = logging.getLogger(__name__)

FACT_FIELDS = ("tracking_number", "card_last4", "paid_on")


async def _tell_customer(session: AsyncSession, payment_id: int, order: Order | None) -> None:
    """Deliver the service or the top-up notice; the approval is already committed."""
    try:
        payment = await session.get(Payment, payment_id)
        if payment is not None and await session.get(BotUser, payment.user_id):
            await notify_after_settlement(session, payment, order)
    except Exception:  # noqa: BLE001 - the money is settled; an unsent notice is retried from the delivery list
        logger.warning("deposit review: customer notice failed payment=%s", payment_id, exc_info=True)


async def _approve(session: AsyncSession, staff: dict, shop_id: int | None, payment_id: int, reason: str) -> None:
    actor = actor_from_staff(staff, shop_id=shop_id)
    reuse = None
    if reason.strip():
        reuse = await allow_reuse(session, staff, shop_id, payment_id, reason=reason, actor=actor)
    review = await load_review(session, shop_id, payment_id)
    if not review.is_waiting:
        raise DepositError(NOT_WAITING)
    payment = review.payment
    order = await deliver_or_report(
        session,
        int(payment.order_id) if payment.order_id else None,
        lambda attempt: approve_payment(session, payment, reviewer_tg=0, actor=actor, reuse=reuse, attempt=attempt),
    )
    await _tell_customer(session, payment_id, order)


def register_deposit_review_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_review = require_perm("payments")

    async def review_page(
        request: Request, session: AsyncSession, staff: dict, payment_id: int, *,
        error: str | None = None, typed: dict[str, str] | None = None,
    ) -> HTMLResponse:
        try:
            review = await load_review(session, shop_of(staff), payment_id)
        except DepositError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        evidence = review.evidence
        facts = typed or {
            "tracking_number": evidence.tracking_number or "", "card_last4": evidence.card_last4 or "",
            "paid_on": paid_on_text(evidence.paid_on),
        }
        context = {
            "staff": staff, "review": review, "payment": review.payment, "matches": review.matches,
            "customer": await session.get(BotUser, int(review.payment.user_id)), "v": facts,
            "photos": (await photo_counts(session, [review.payment]))[payment_id],
            "texts": await texts_of(session, payment_id), "can_override": may_override(staff),
            "can_open": can_shop(authz_from_staff(staff), PERMISSION), "is_used": review.is_used, "flash_err": error, "flash_ok": None if error else result_text(request),
        }
        return render(request, "deposit_review.html", context, status_code=400 if error else 200)

    @app.get(PAGE + "/payment/{payment_id}", response_class=HTMLResponse)
    async def deposit_review(
        payment_id: int, request: Request, staff: dict = Depends(require_review), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        return await review_page(request, session, staff, payment_id)

    @app.post(PAGE + "/payment/{payment_id}")
    async def deposit_review_decide(
        payment_id: int, request: Request, do: str = Form("save"), reuse_reason: str = Form(""),
        staff: dict = Depends(require_review), session: AsyncSession = Depends(get_db),
    ):
        """Save the facts read off the receipt, then approve it when asked to."""
        shop_id = shop_of(staff)
        typed = typed_values(await request.form(), FACT_FIELDS)
        try:
            await save_facts(
                session, shop_id, payment_id, DepositForm(typed).evidence(), actor=actor_from_staff(staff, shop_id=shop_id)
            )
            await session.commit()
            if do != "approve":
                return RedirectResponse(f"{PAGE}/payment/{payment_id}?ok=saved", status_code=303)
            await _approve(session, staff, shop_id, payment_id, reuse_reason)
        except Exception as exc:  # noqa: BLE001 - the approval already recorded its own state; staff see why
            logger.warning("deposit review refused payment=%s", payment_id, exc_info=not isinstance(exc, ValueError))
            await rollback_quiet(session)
            if isinstance(exc, UndeliveredOrder):
                # The receipt is decided; its page has nothing left to do.
                return RedirectResponse("/finance?tab=payments&err=" + quote(str(exc)), status_code=303)
            text = str(exc) if isinstance(exc, DepositError) else operator_error(exc)
            return await review_page(request, session, staff, payment_id, error=text, typed=typed)
        return RedirectResponse("/finance?tab=payments&ok=" + quote("پرداخت تأیید شد"), status_code=303)
