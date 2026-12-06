"""Mini App: hand a service on, pause it, and add a service bought outside the bot.

Thin routes over ``service_transfer``, ``service_freeze`` and ``service_import``, which hold every
rule (ownership, shop, plan, limits, open orders, idempotent claims, unknown panel outcomes). The
customer comes from initData and the shop from the verified Mini App scope. A transfer link is
accepted in the bot, as before; the Mini App only makes and cancels it.
"""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _owned_service_or_404, _require_commerce, _scope_ui
from app.db.models import BotUser, UserService
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.quick_links import shop_bot_username
from app.services.redact import user_safe_error
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.service_controls import import_enabled, transfer_link
from app.services.service_freeze import resume_freeze, start_freeze
from app.services.service_freeze_settings import STATUS_DONE, STATUS_FROZEN
from app.services.service_import import (
    MAX_LINK_LENGTH,
    NOT_ENABLED,
    PENDING_NOTICE,
    ImportOutcome,
    ImportResult,
    ServiceImportError,
    import_existing_service,
)
from app.services.service_import_notify import notify_service_import_request
from app.services.service_transfer import cancel_transfer, create_transfer

logger = logging.getLogger(__name__)

_ID_MAX = 2**31 - 1
BOT_LINK_UNAVAILABLE = "لینک ربات الان در دسترس نیست؛ کمی بعد دوباره تلاش کنید"
TRANSFER_CANCELLED = "لینک انتقال لغو شد و دیگر کار نمی‌کند"
NO_OPEN_TRANSFER = "لینک انتقال بازی برای این سرویس نبود"
FREEZE_DONE = "سرویس متوقف شد و روزهای باقی‌مانده‌اش حفظ می‌شود"
FREEZE_QUEUED = "درخواست توقف ثبت شد و تا چند دقیقهٔ دیگر روی سرویس اعمال می‌شود"
RESUME_DONE = "سرویس دوباره فعال شد"
RESUME_QUEUED = "فعال شدن سرویس ثبت شد و تا چند دقیقهٔ دیگر اعمال می‌شود"
IMPORT_MESSAGES = {
    ImportOutcome.ADDED: "سرویس به «سرویس‌های من» اضافه شد",
    ImportOutcome.UPGRADED: "سرویس به «سرویس‌های من» اضافه شد",
    ImportOutcome.ALREADY_YOURS: "این سرویس از قبل در فهرست شماست",
    ImportOutcome.PENDING_APPROVAL: PENDING_NOTICE,
}


async def _json_object(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "درخواست نامعتبر است") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "درخواست نامعتبر است")
    return body


async def _customer(session: AsyncSession, request: Request) -> BotUser:
    user = await load_mini_user(session, request)
    _require_commerce(user)
    return user


async def _own_service(session: AsyncSession, request: Request, service_id: int) -> tuple[BotUser, int]:
    user = await _customer(session, request)
    if not 0 < service_id <= _ID_MAX:
        raise HTTPException(404)
    service = await session.get(UserService, service_id)
    await _owned_service_or_404(session, service, user, shop_id=mini_scope(request).shop_id)
    return user, int(service_id)


def _freeze_days(body: dict) -> int:
    days = body.get("days")
    if isinstance(days, bool) or not isinstance(days, int):
        raise HTTPException(400, "مدت توقف نامعتبر است")
    return days


def _import_link(body: dict) -> str:
    raw = body.get("link")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_LINK_LENGTH:
        raise HTTPException(400, "لینک اشتراک را کامل بفرستید")
    return raw.strip()


def _refused(exc: ValueError) -> HTTPException:
    return HTTPException(400, user_safe_error(exc))


async def _announce_import(session: AsyncSession, user: BotUser, result: ImportResult, shop_id: int | None) -> None:
    """Tell the shop's staff about a new request; the request is stored either way."""
    if not result.new_request or result.request_id is None:
        return
    try:
        bot, should_close = await open_notify_bot_for_user(session, user, shop_id=shop_id)
    except ShopBotUnavailable:
        logger.warning("mini app import alert: shop bot unavailable shop=%s", shop_id, exc_info=True)
        return
    try:
        await notify_service_import_request(
            bot, session, user=user, panel_username=str(result.info.get("username") or ""),
            request_id=int(result.request_id), shop_id=shop_id,
        )
    finally:
        if should_close:
            await bot.session.close()


def register_miniapp_service_controls(app: FastAPI, *, get_db) -> None:
    @app.post("/api/mini/service/{service_id}/transfer")
    async def mini_transfer_create(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user, sid = await _own_service(session, request, service_id)
        shop_id = mini_scope(request).shop_id
        # Resolved first: a link nobody can open must not hold the service's one open transfer.
        username = await shop_bot_username(session, shop_id)
        if not username:
            raise HTTPException(503, BOT_LINK_UNAVAILABLE)
        try:
            row, token = await create_transfer(session, user, sid, shop_id=shop_id, ui=await _scope_ui(session, request))
        except ValueError as exc:
            raise _refused(exc) from None
        return _no_store({"link": transfer_link(username, token), "expires_at": row.expires_at.isoformat()})

    @app.post("/api/mini/service/{service_id}/transfer/cancel")
    async def mini_transfer_cancel(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user, sid = await _own_service(session, request, service_id)
        try:
            cancelled = await cancel_transfer(session, user, sid, shop_id=mini_scope(request).shop_id)
        except ValueError as exc:
            raise _refused(exc) from None
        return _no_store({"cancelled": cancelled, "message": TRANSFER_CANCELLED if cancelled else NO_OPEN_TRANSFER})

    @app.post("/api/mini/service/{service_id}/freeze")
    async def mini_freeze(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user, sid = await _own_service(session, request, service_id)
        days = _freeze_days(await _json_object(request))
        try:
            row = await start_freeze(
                session, user, sid, shop_id=mini_scope(request).shop_id, days=days, ui=await _scope_ui(session, request),
            )
        except ValueError as exc:
            raise _refused(exc) from None
        frozen = row.status == STATUS_FROZEN
        return _no_store({"frozen": frozen, "message": FREEZE_DONE if frozen else FREEZE_QUEUED})

    @app.post("/api/mini/service/{service_id}/resume")
    async def mini_resume(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user, sid = await _own_service(session, request, service_id)
        try:
            row = await resume_freeze(session, user, sid, shop_id=mini_scope(request).shop_id)
        except ValueError as exc:
            raise _refused(exc) from None
        done = row.status == STATUS_DONE
        return _no_store({"resumed": done, "message": RESUME_DONE if done else RESUME_QUEUED})

    @app.post("/api/mini/services/import")
    async def mini_service_import(request: Request, session: AsyncSession = Depends(get_db)):
        user = await _customer(session, request)
        shop_id = mini_scope(request).shop_id
        if not import_enabled(await _scope_ui(session, request)):
            raise HTTPException(403, NOT_ENABLED)
        # The link is a bearer secret: it is never logged, echoed or returned.
        link = _import_link(await _json_object(request))
        try:
            result = await import_existing_service(session, user=user, raw_link=link, shop_id=shop_id)
        except ServiceImportError as exc:
            raise HTTPException(400, str(exc)) from None
        if result.outcome == ImportOutcome.PENDING_APPROVAL:
            await _announce_import(session, user, result, shop_id)
        service_id = int(result.service.id) if result.service is not None else None
        return _no_store({
            "outcome": result.outcome.value, "service_id": service_id, "message": IMPORT_MESSAGES[result.outcome],
        })
