"""Mini App reservation of a plan for after the service runs out: the sheet, paying and cancelling.

The service must be the Mini App user's and sold by this Mini App's shop; every rule, the payment and
the refund live in ``service_reservations``, the same as in the bot.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _owned_service_or_404, _require_commerce_ready, _scope_ui, _scope_wallet
from app.db.models import UserService
from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.service_reservations import (
    OTHER_CATEGORY_WARNING,
    cancel_reservation,
    codes_offered,
    create_reservation,
    quote_with_code,
    reservation_payload,
    reservation_screen,
)

MAX_ID = 2**31 - 1
MAX_CODE_LENGTH = 64


def _positive_int(value: object, message: str) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise ValueError(message)
    return value


def _price(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_ID:
        raise ValueError("قیمت تأییدشده نامعتبر است")
    return value


def _code(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_CODE_LENGTH:
        raise ValueError("کد تخفیف نامعتبر است")
    return value.strip()


async def _json_body(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("درخواست نامعتبر است")
    return body


def register_miniapp_reservation(app: FastAPI, *, get_db) -> None:
    async def _owned(session: AsyncSession, request: Request, service_id: int):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        await _owned_service_or_404(
            session, await session.get(UserService, service_id), user, shop_id=mini_scope(request).shop_id
        )
        return user

    @app.get("/api/mini/service/{service_id}/reservation")
    async def mini_reservation(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await _owned(session, request, service_id)
        ui = await _scope_ui(session, request)
        try:
            screen = await reservation_screen(session, user, service_id, ui=ui)
        except ValueError as exc:
            # The service raises only its own fixed Persian messages, never panel or database text.
            await rollback_quiet(session)
            return _no_store({"offered": False, "message": str(exc)})
        return _no_store({
            "offered": True,
            "reservation": reservation_payload(screen.reservation) if screen.reservation is not None else None,
            "blocked_reason": screen.blocked_reason,
            "empty_reason": screen.empty_reason,
            "other_category_warning": OTHER_CATEGORY_WARNING,
            "discount_code_enabled": codes_offered(ui),
            "plans": [
                {"id": c.plan_id, "name": c.name, "price": c.price, "other_category": c.other_category}
                for c in screen.choices
            ],
            "wallet": await _scope_wallet(session, user, request),
        })

    @app.post("/api/mini/service/{service_id}/reservation")
    async def mini_reserve(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await _owned(session, request, service_id)
        try:
            body = await _json_body(request)
            plan_id = _positive_int(body.get("plan_id"), "پلن نامعتبر است")
            price = _price(body.get("price"))
            row = await create_reservation(
                session, user, service_id, plan_id, ui=await _scope_ui(session, request), expected_price=price,
                code=_code(body.get("code")),
            )
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, str(exc)) from None
        return _no_store({"ok": True, "reservation": reservation_payload(row), "wallet": await _scope_wallet(session, user, request)})

    @app.post("/api/mini/service/{service_id}/reservation/quote")
    async def mini_reservation_quote(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await _owned(session, request, service_id)
        try:
            body = await _json_body(request)
            quote = await quote_with_code(
                session, user, service_id, _positive_int(body.get("plan_id"), "پلن نامعتبر است"),
                ui=await _scope_ui(session, request), code=body.get("code"),
            )
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, str(exc)) from None
        return _no_store({"price": quote.total, "discount": quote.discount, "code": quote.code})

    @app.post("/api/mini/service/{service_id}/reservation/cancel")
    async def mini_reservation_cancel(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await _owned(session, request, service_id)
        try:
            await cancel_reservation(session, user, service_id)
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, str(exc)) from None
        return _no_store({"ok": True, "wallet": await _scope_wallet(session, user, request)})
