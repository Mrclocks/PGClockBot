"""Mini App: a customer names their service and turns its usage alerts on or off.

Thin routes over ``app.services.service_preferences``. The customer comes from initData and the shop
from the verified Mini App scope; the service must be theirs and sold by that shop.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _owned_service_or_404, _require_commerce
from app.db.models import UserService
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.service_preferences import set_alerts_muted, set_display_name

_ID_MAX = 2**31 - 1


async def _json_object(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "درخواست نامعتبر است") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "درخواست نامعتبر است")
    return body


async def _own_service(session: AsyncSession, request: Request, service_id: int) -> tuple[int, int]:
    """(user id, service id) after the customer, shop and ownership checks."""
    user = await load_mini_user(session, request)
    _require_commerce(user)
    if not 0 < service_id <= _ID_MAX:
        raise HTTPException(404)
    service = await session.get(UserService, service_id)
    await _owned_service_or_404(session, service, user, shop_id=mini_scope(request).shop_id)
    return int(user.id), int(service_id)


def register_miniapp_service_prefs(app: FastAPI, *, get_db) -> None:
    @app.post("/api/mini/service/{service_id}/name")
    async def mini_service_name(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user_id, sid = await _own_service(session, request, service_id)
        body = await _json_object(request)
        try:
            name = await set_display_name(session, user_id=user_id, service_id=sid, raw=body.get("name"))
        except LookupError:
            raise HTTPException(404) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return _no_store({"display_name": name, "message": "نام سرویس ذخیره شد" if name else "نام سرویس برداشته شد"})

    @app.post("/api/mini/service/{service_id}/alerts")
    async def mini_service_alerts(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user_id, sid = await _own_service(session, request, service_id)
        enabled = (await _json_object(request)).get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(400, "مقدار نامعتبر است")
        try:
            await set_alerts_muted(session, user_id=user_id, service_id=sid, muted=not enabled)
        except LookupError:
            raise HTTPException(404) from None
        message = "هشدارهای این سرویس روشن شد" if enabled else "هشدارهای این سرویس خاموش شد"
        return _no_store({"alerts_muted": not enabled, "message": message})
