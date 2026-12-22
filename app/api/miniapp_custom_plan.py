"""Mini App custom plan (پلن دلخواه): quote a volume/length, open its checkout, or take it free.

Thin routes over ``app.services.custom_plan_offer``. The customer comes from initData
and the shop from the verified Mini App scope, so the bot's rules apply unchanged: the
shop's switch, its own PasarGuard link, its ranges, prices and catalog discounts. The
checkout is an ordinary unpaid order: it is paid or cancelled through
``/api/mini/checkout/{id}/pay`` and ``/cancel``, which re-check owner and shop and
never debit an order twice.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.json_body import json_object
from app.api.miniapp_buy_extras import (
    DISCOUNT_CODE_DISABLED,
    check_buy_extras,
    deliver_free,
    discount_codes_enabled,
    service_name_field,
)
from app.api.miniapp_codes import _ID_MAX, _require_wallet_pay, _valid_id
from app.api.miniapp_pages import _no_store, _require_commerce_ready, _require_shop_open, _scope_ui, _scope_wallet
from app.services.bot_setting_values import CUSTOM_PLAN_MAX_DAYS, CUSTOM_PLAN_MAX_GB
from app.services.catalog_pricing import MAX_PRICE
from app.services.custom_plan_offer import CUSTOM_UNAVAILABLE, CustomChoice, quote_custom_plan, start_custom_checkout
from app.services.custom_plans import CUSTOM_ORDER_NOTE
from app.services.custom_service_name import name_order_at_checkout
from app.services.db_safe import rollback_quiet
from app.services.discount_checkout import own_open_order
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.purchase_notices import notify_purchase_outside_bot
from app.services.redact import user_safe_error


def _whole_number(value: object, *, upper: int, label: str) -> int:
    if type(value) is not int or not 1 <= value <= upper:
        raise HTTPException(400, f"{label} نامعتبر است")
    return value


def _category_id(value: object) -> int | None:
    """The category whose custom plan was picked; None (or absent) is the shop's own."""
    if value is None:
        return None
    return _valid_id(value)


def _choice(body: dict, *, shop_id: int | None) -> CustomChoice:
    return CustomChoice(
        shop_id=shop_id,
        category_id=_category_id(body.get("category_id")),
        gb=_whole_number(body.get("gb"), upper=CUSTOM_PLAN_MAX_GB, label="حجم"),
        days=_whole_number(body.get("days"), upper=CUSTOM_PLAN_MAX_DAYS, label="مدت"),
    )


def _expected_price(body: dict) -> int:
    price = body.get("price")
    if type(price) is not int or not 0 <= price <= MAX_PRICE:
        raise HTTPException(400, "قیمت تأییدشده نامعتبر است")
    return price


def register_miniapp_custom_plan(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/custom-plan/quote")
    async def mini_custom_plan_quote(
        request: Request,
        gb: int = Query(..., ge=1, le=CUSTOM_PLAN_MAX_GB),
        days: int = Query(..., ge=1, le=CUSTOM_PLAN_MAX_DAYS),
        category_id: int | None = Query(None, ge=1, le=_ID_MAX),
        session: AsyncSession = Depends(get_db),
    ):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        ui = await _scope_ui(session, request)
        choice = CustomChoice(shop_id=mini_scope(request).shop_id, category_id=category_id, gb=gb, days=days)
        try:
            quote = await quote_custom_plan(session, ui, choice)
        except ValueError as exc:
            raise HTTPException(400, user_safe_error(exc, fallback=CUSTOM_UNAVAILABLE)) from None
        return _no_store({"gb": gb, "days": days, "category_id": category_id, **quote.payload()})

    @app.post("/api/mini/custom-plan/checkout")
    async def mini_custom_plan_checkout(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        await _require_shop_open(session, request)
        await _require_wallet_pay(session, request)
        ui = await _scope_ui(session, request)
        body = await json_object(request)
        choice = _choice(body, shop_id=mini_scope(request).shop_id)
        expected_price = _expected_price(body)
        code = body.get("code") or None
        if code is not None and not discount_codes_enabled(ui):
            raise HTTPException(403, DISCOUNT_CODE_DISABLED)
        try:
            checkout = await start_custom_checkout(
                session, ui, choice, user_id=int(user.id), expected_price=expected_price, code=code
            )
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc, fallback=CUSTOM_UNAVAILABLE)) from None
        return _no_store({
            "checkout": {**checkout.payload(), "category_id": choice.category_id, "gb": choice.gb, "days": choice.days},
        })

    @app.post("/api/mini/custom-plan/{order_id}/free")
    async def mini_custom_plan_free(order_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        await _require_shop_open(session, request)
        scope = mini_scope(request)
        user_id = int(user.id)
        service_name = service_name_field(await json_object(request))
        await check_buy_extras(session, user, scope, staff_free=True, service_name=service_name)
        try:
            order = await own_open_order(session, user_id, scope.shop_id, _valid_id(order_id))
            if order.note != CUSTOM_ORDER_NOTE:
                raise ValueError("سفارش پیدا نشد")
            await name_order_at_checkout(session, order, buyer_id=user_id, raw=service_name)
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc, fallback="سفارش پیدا نشد")) from None
        order = await deliver_free(session, order, user)
        response = _no_store({
            "ok": True, "order_id": int(order.id), "wallet": await _scope_wallet(session, user, request),
            "message": "سرویس تحویل شد",
        })
        await notify_purchase_outside_bot(session, order=order, user=user)
        return response
