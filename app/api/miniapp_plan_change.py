"""Mini App «تغییر پلن»: the plans a service can move to now, and the change itself.

The service must be the Mini App user's and sold by this Mini App's shop. The page sends back only its
choice, the amount it showed and its key; every price and term is worked out again on the server.
"""

from __future__ import annotations

import logging
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_feeds import catalog_plan_row
from app.api.miniapp_pages import (
    _no_store,
    _owned_service_or_404,
    _require_commerce_ready,
    _safe_client_message,
    _scope_ui,
    _scope_wallet,
)
from app.db.models import UserService
from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.orders import get_catalog_plan, pay_with_wallet
from app.services.purchase_notices import notify_purchase_outside_bot
from app.services.service_plan_change import (
    NOT_CHANGEABLE,
    ChangeOffer,
    PlanOffers,
    auto_renew_note,
    change_view,
    create_change_order,
)
from app.services.users import on

log = logging.getLogger(__name__)

FAILED = "تغییر پلن ناموفق"


class PlanChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    service_id: int = Field(gt=0, lt=2**31)
    plan_id: int = Field(gt=0, lt=2**31)
    way: str = Field(max_length=16)
    amount: int = Field(ge=0, lt=2**31)
    request_key: str = Field(min_length=32, max_length=32)


def _offer_row(offer: ChangeOffer) -> dict:
    return {
        "way": offer.way, "title": offer.title, "explanation": offer.explanation, "amount": offer.amount,
        "lines": [f"{label}: {value}" for label, value in offer.rows], "warnings": offer.warnings,
        "request_key": secrets.token_hex(16),
    }


def _plan_row(row: PlanOffers, note: str | None) -> dict:
    return {
        **catalog_plan_row(row.plan), "from_amount": row.offers[0].amount, "note": note or "",
        "offers": [_offer_row(offer) for offer in row.offers],
    }


def register_miniapp_plan_change(app: FastAPI, *, get_db) -> None:
    async def owned_service(session: AsyncSession, request: Request, service_id: int):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        service = await _owned_service_or_404(
            session, await session.get(UserService, service_id), user, shop_id=mini_scope(request).shop_id
        )
        return user, service

    @app.get("/api/mini/service/{service_id}/plan-change")
    async def mini_plan_change_options(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user, service = await owned_service(session, request, service_id)
        try:
            view = await change_view(session, user_id=int(user.id), service=service, shop_id=mini_scope(request).shop_id)
        except ValueError as exc:
            raise HTTPException(400, _safe_client_message(exc, fallback=NOT_CHANGEABLE)) from exc
        return _no_store({
            "wallet_pay_enabled": on((await _scope_ui(session, request)).get("pay_wallet_enabled")),
            "current": view.current.name,
            "plans": [_plan_row(row, await auto_renew_note(session, service, row.plan)) for row in view.plans],
            "nothing": view.nothing,
        })

    @app.post("/api/mini/plan-change")
    async def mini_plan_change(body: PlanChangeBody, request: Request, session: AsyncSession = Depends(get_db)):
        user, service = await owned_service(session, request, body.service_id)
        user_id = int(user.id)  # read before a rollback expires ``user``
        if not on((await _scope_ui(session, request)).get("pay_wallet_enabled")):
            raise HTTPException(403, "پرداخت با کیف پول غیرفعال است")
        plan = await get_catalog_plan(session, body.plan_id)
        if plan is None:
            raise HTTPException(400, NOT_CHANGEABLE)
        try:
            order = await create_change_order(
                session, user_id=user_id, service=service, plan=plan, way=body.way,
                shop_id=mini_scope(request).shop_id, agreed_amount=body.amount, request_key=body.request_key,
            )
            await session.refresh(user)
            order = await pay_with_wallet(session, order, user)
            await session.refresh(user)
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, _safe_client_message(exc, fallback=FAILED)) from exc
        except Exception:
            await rollback_quiet(session)
            log.exception("mini plan change failed user=%s svc=%s", user_id, body.service_id)
            raise HTTPException(500, FAILED) from None
        response = _no_store({
            "ok": True, "order_id": int(order.id), "wallet": await _scope_wallet(session, user, request),
            "message": "پلن سرویس تغییر کرد",
        })
        await notify_purchase_outside_bot(session, order=order, user=user)
        return response
