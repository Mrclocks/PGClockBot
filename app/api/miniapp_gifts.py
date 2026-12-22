"""Mini App: the customer's gifts, putting a volume or days gift on a service, and receiving a
service gift.

Thin routes over ``reward_grants``, ``reward_grant_apply`` and ``service_gift_delivery``. The customer comes from initData and
the shop from ``mini_scope``, so a shop's Mini App reaches only that shop's gifts; every id in a
request is checked against both again in the service.
"""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.json_body import json_object
from app.api.miniapp_loyalty import _valid_id
from app.api.miniapp_pages import _no_store, _require_commerce_ready
from app.db.models import RewardGrant
from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.redact import user_safe_error
from app.services.reward_grant_apply import RETRY_MESSAGE, GiftInReview, apply_grant, usable_services
from app.services.reward_grants import (
    SOURCE_LABELS,
    STATUS_LABELS,
    GrantStatus,
    customer_grant,
    grant_amount_label,
    is_service_grant,
    list_customer_grants,
)
from app.services.purchase_notices import notify_purchase_outside_bot
from app.services.service_gift_delivery import RETRY_MESSAGE as SERVICE_RETRY_MESSAGE, claim_service_gift
from app.services.service_preferences import service_label

logger = logging.getLogger(__name__)

NOT_USABLE = "این هدیه الان قابل استفاده نیست"


def _gift_row(grant: RewardGrant) -> dict:
    return {
        "id": int(grant.id),
        "label": grant_amount_label(grant),
        "kind": grant.kind,
        "is_service": is_service_grant(grant),
        "source": SOURCE_LABELS.get(grant.source, "هدیه"),
        "status": str(grant.status),
        "status_label": STATUS_LABELS.get(grant.status, ""),
        "available_at": grant.available_at.isoformat() if grant.available_at else None,
        "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
    }


async def _owned_grant(session: AsyncSession, request: Request, user_id: int, grant_id: int) -> RewardGrant:
    try:
        return await customer_grant(session, user_id=user_id, shop_id=mini_scope(request).shop_id,
                                    grant_id=_valid_id(grant_id))
    except ValueError as exc:
        raise HTTPException(404, user_safe_error(exc)) from None


def register_miniapp_gifts(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/gifts")
    async def mini_gifts(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        grants = await list_customer_grants(session, user_id=int(user.id), shop_id=mini_scope(request).shop_id)
        return _no_store({"gifts": [_gift_row(g) for g in grants]})

    @app.get("/api/mini/gifts/{grant_id}/services")
    async def mini_gift_services(grant_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        grant = await _owned_grant(session, request, int(user.id), grant_id)
        if grant.status != GrantStatus.AVAILABLE:
            raise HTTPException(409, NOT_USABLE)
        services = await usable_services(session, grant)
        return _no_store({
            "gift": _gift_row(grant),
            "services": [{"id": int(s.id), "name": service_label(s)} for s in services],
        })

    @app.post("/api/mini/gifts/{grant_id}/apply")
    async def mini_gift_apply(grant_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        user_id = int(user.id)
        body = await json_object(request)
        service_id = _valid_id(body.get("service_id"))
        try:
            grant = await apply_grant(session, user_id=user_id, shop_id=mini_scope(request).shop_id,
                                      grant_id=_valid_id(grant_id), service_id=service_id)
        except GiftInReview as exc:
            # The gift is held for staff review; it is never applied a second time from here.
            return _no_store({"review": True, "message": str(exc)})
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc, fallback=RETRY_MESSAGE)) from None
        return _no_store({"review": False, "gift": _gift_row(grant),
                          "message": f"{grant_amount_label(grant)} به سرویس اضافه شد"})

    @app.post("/api/mini/gifts/{grant_id}/claim")
    async def mini_gift_claim(grant_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        try:
            order = await claim_service_gift(session, user_id=int(user.id), shop_id=mini_scope(request).shop_id,
                                             grant_id=_valid_id(grant_id))
        except GiftInReview as exc:
            # The order waits for staff; it is never created a second time from here.
            return _no_store({"review": True, "message": str(exc)})
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc, fallback=SERVICE_RETRY_MESSAGE)) from None
        service_id = int(order.service_id) if order.service_id else None
        await notify_purchase_outside_bot(session, order=order, user=user)
        return _no_store({"review": False, "service_id": service_id, "message": "سرویس هدیه ساخته شد"})
