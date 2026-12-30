"""One deposit's page: its record, releasing it, and delivering the hand sale it paid for.

The shop comes from the signed-in staff only. Opening needs ``deposits``, releasing ``deposit_override`` and
delivering the customer services permission. Rules live in ``deposit_ledger`` and ``deposit_delivery``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deposit_pages import PAGE, SEARCH_MAX, may_override, result_text, shop_of
from app.api.deposit_sale_pages import link_context, register_deposit_sale_pages, sale_context
from app.db.models import DepositRecord
from app.services import deposit_delivery as delivery
from app.services import deposit_ledger as ledger
from app.services import hand_sale
from app.services.db_safe import rollback_quiet
from app.services.deposit_text import paid_on_text
from app.services.list_query import normalize_search_q
from app.services.shop_manual_adjust import parse_reason
from app.services.staff_audit import actor_from_staff

logger = logging.getLogger(__name__)


def _row_id(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 10 else None


def _chosen_service(raw: str) -> int:
    """A renewal without a service must never fall through to a new one."""
    service_id = _row_id(raw)
    if service_id is None:
        raise ledger.DepositError("سرویسی را که تمدید می‌شود انتخاب کنید")
    return service_id


async def _delivery_context(
    request: Request, session: AsyncSession, staff: dict, record: DepositRecord
) -> dict[str, object]:
    """The delivery card: a customer search, then the chosen customer's plans and services."""
    if not delivery.is_deliverable(record) or not delivery.may_deliver(staff):
        return {"can_deliver": False}
    query = normalize_search_q(request.query_params.get("customer_q"))[:SEARCH_MAX]
    chosen = request.query_params.get("customer") or ""
    shop_id = int(record.shop_id) if record.shop_id else None
    choices = None
    if chosen.isascii() and chosen.isdecimal() and len(chosen) < 10:
        try:
            choices = await delivery.delivery_choices(session, staff, shop_id, int(chosen))
        except ledger.DepositError:
            logger.debug("deposit delivery: customer not in shop", exc_info=True)
    found = await delivery.find_customers(session, shop_id, query) if query and choices is None else []
    return {"can_deliver": True, "customer_q": query, "customers": found, "choices": choices,
            "no_choice": delivery.no_choice_text(choices) if choices else ""}


def register_deposit_record_pages(
    app: FastAPI,
    *,
    render: Callable[..., HTMLResponse],
    require_perm: Callable[[str], Callable[..., object]],
    get_db: Callable[..., object],
) -> None:
    require_use = require_perm(ledger.PERMISSION)
    require_override = require_perm(ledger.OVERRIDE_PERMISSION)

    async def record_page(
        request: Request, session: AsyncSession, staff: dict, record_id: int, error: str | None = None,
        values: dict[str, str] | None = None,
    ) -> HTMLResponse:
        shop_id = shop_of(staff)
        try:
            record = await ledger.get_record(session, shop_id, record_id)
        except ledger.DepositError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        context = await _delivery_context(request, session, staff, record)
        if context["can_deliver"]:
            context |= await sale_context(session, staff, shop_id, values or {"sale": record.purpose or ""})
        context |= await link_context(session, staff, record) | {
            "can_check": hand_sale.can_check(record),
            "staff": staff, "record": record, "purposes": ledger.PURPOSES, "flash_err": error,
            "flash_ok": None if error else result_text(request), "can_override": may_override(staff),
            "delivery_labels": delivery.DELIVERY_LABELS, "paid_on_text": paid_on_text,
        }
        return render(request, "deposit_detail.html", context, status_code=400 if error else 200)

    register_deposit_sale_pages(app, render=render, require_perm=require_perm, get_db=get_db, record_page=record_page)

    @app.get(PAGE + "/{record_id}", response_class=HTMLResponse)
    async def deposit_detail(
        record_id: int, request: Request, staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db)
    ) -> HTMLResponse:
        return await record_page(request, session, staff, record_id)

    @app.post(PAGE + "/{record_id}/release")
    async def deposit_release(
        record_id: int, request: Request, reason: str = Form(""),
        staff: dict = Depends(require_override), session: AsyncSession = Depends(get_db),
    ):
        shop_id = shop_of(staff)
        try:
            await ledger.release_deposit(
                session, shop_id, record_id, reason=parse_reason(reason), actor=actor_from_staff(staff, shop_id=shop_id)
            )
            await session.commit()
        except ValueError as exc:
            await rollback_quiet(session)
            return await record_page(request, session, staff, record_id, error=str(exc))
        return RedirectResponse(f"{PAGE}/{record_id}?ok=released", status_code=303)

    @app.post(PAGE + "/{record_id}/deliver")
    async def deposit_deliver(
        record_id: int, request: Request, customer_id: int = Form(..., ge=1, le=2**31 - 1), kind: str = Form("new"),
        plan_id: str = Form(""), renew_plan_id: str = Form(""), service_id: str = Form(""),
        staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db),
    ):
        shop_id = shop_of(staff)
        is_renewal = kind == "renew"
        try:
            await delivery.deliver(
                session, staff, shop_id, record_id,
                delivery.DeliveryRequest(
                    customer_id,
                    plan_id=_row_id(renew_plan_id if is_renewal else plan_id),
                    service_id=_chosen_service(service_id) if is_renewal else None,
                ),
                actor=actor_from_staff(staff, shop_id=shop_id),
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return await record_page(request, session, staff, record_id, error=str(exc))
        return RedirectResponse(f"{PAGE}/{record_id}?ok=delivered", status_code=303)

    @app.post(PAGE + "/{record_id}/retry")
    async def deposit_retry(
        record_id: int, request: Request, reason: str = Form(""),
        staff: dict = Depends(require_use), session: AsyncSession = Depends(get_db),
    ):
        shop_id = shop_of(staff)
        try:
            if not delivery.may_deliver(staff):
                raise ledger.DepositError(delivery.DENIED)
            await delivery.allow_retry(
                session, shop_id, record_id, reason=parse_reason(reason), actor=actor_from_staff(staff, shop_id=shop_id)
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return await record_page(request, session, staff, record_id, error=str(exc))
        return RedirectResponse(f"{PAGE}/{record_id}?ok=retry", status_code=303)
