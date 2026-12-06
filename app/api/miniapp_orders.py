"""Mini App: the customer's own orders in the shop whose Mini App asks, newest first.

A thin route over ``app.services.customer_orders``, which scopes every query by the customer and the
shop; the page is keyset-paged with ``before``.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _require_commerce
from app.services.customer_orders import PAGE_SIZE, CustomerOrder, list_customer_orders
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope

_ID_MAX = 2**31 - 1


def _order_row(item: CustomerOrder) -> dict:
    return {
        "id": item.order_id,
        "kind": item.kind,
        "plan_name": item.plan_name or "",
        "amount": item.amount,
        "status": item.status,
        "status_text": item.status_text,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "waiting_receipt": item.waiting_receipt,
        "delayed": item.delayed,
    }


def register_miniapp_orders(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/orders")
    async def mini_orders(
        request: Request,
        before: int | None = Query(None, ge=1, le=_ID_MAX),
        session: AsyncSession = Depends(get_db),
    ):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        items, next_before = await list_customer_orders(
            session, int(user.id), shop_id=mini_scope(request).shop_id, before_id=before, limit=PAGE_SIZE,
        )
        return _no_store({"items": [_order_row(item) for item in items], "next_before": next_before})
