"""Mini App ticket desk for platform admins and shop owners.

Thin routes over ``app.services.staff_ticket_desk``. The staff member comes from initData; the desk
(platform or the owner's shop) is derived from that account and this Mini App, never from the request.
"""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store
from app.db.models import BotUser
from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import SHOP_OWNER_ONLY, is_shop_miniapp_owner, mini_scope
from app.services.redact import user_safe_error
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.staff_ticket_desk import (
    NOT_FOUND,
    DeskDenied,
    DeskError,
    DeskNotFound,
    DeskReply,
    StaffDesk,
    desk_close,
    desk_reply,
    desk_thread,
    desk_tickets,
    notify_desk_reply,
    staff_desk,
)

logger = logging.getLogger(__name__)

_ID_MAX = 2**31 - 1
REPLY_SAVED = "پاسخ ثبت شد"
REPLY_REPEATED = "این پاسخ همین الان ثبت شده بود"
TICKET_CLOSED = "تیکت بسته شد"
ALREADY_CLOSED = "این تیکت قبلاً بسته شده بود"


def _desk_http_error(exc: DeskError) -> HTTPException:
    if isinstance(exc, DeskDenied):
        return HTTPException(403, str(exc))
    if isinstance(exc, DeskNotFound):
        return HTTPException(404, str(exc))
    return HTTPException(400, user_safe_error(exc, fallback="انجام نشد"))


def _ticket_id(value: int) -> int:
    if not 0 < value <= _ID_MAX:
        raise HTTPException(404, NOT_FOUND)
    return value


async def _desk(session: AsyncSession, request: Request) -> StaffDesk:
    user = await load_mini_user(session, request)
    scope = mini_scope(request)
    if scope.is_shop and not is_shop_miniapp_owner(scope, user):
        # The allowlist opens the route to every caller of this shop; only its owner answers.
        raise HTTPException(403, SHOP_OWNER_ONLY)
    try:
        return await staff_desk(session, user, shop_scope_id=scope.shop_id)
    except DeskError as exc:
        raise _desk_http_error(exc) from None


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "درخواست نامعتبر است") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "درخواست نامعتبر است")
    return body


async def _send_notice(session: AsyncSession, desk: StaffDesk, reply: DeskReply) -> None:
    try:
        bot, should_close = await open_notify_bot_for_user(session, desk.user, shop_id=desk.shop_id)
    except ShopBotUnavailable:
        logger.warning("mini app desk notice: bot unavailable shop=%s", desk.shop_id, exc_info=True)
        return
    try:
        await notify_desk_reply(bot, session, reply, actor_name=_actor_name(desk.user))
    finally:
        if should_close:
            await bot.session.close()


def _actor_name(user: BotUser) -> str | None:
    return user.full_name or user.username


def register_miniapp_staff_desk(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/desk/tickets")
    async def mini_desk_tickets(
        request: Request,
        tab: str = Query("waiting", max_length=16),
        before: int | None = Query(None, ge=1, le=_ID_MAX),
        session: AsyncSession = Depends(get_db),
    ):
        desk = await _desk(session, request)
        try:
            return _no_store(await desk_tickets(session, desk, tab=tab, before_id=before))
        except DeskError as exc:
            raise _desk_http_error(exc) from None

    @app.get("/api/mini/desk/tickets/{ticket_id}")
    async def mini_desk_thread(ticket_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        desk = await _desk(session, request)
        try:
            return _no_store(await desk_thread(session, desk, _ticket_id(ticket_id)))
        except DeskError as exc:
            raise _desk_http_error(exc) from None

    @app.post("/api/mini/desk/tickets/{ticket_id}/reply")
    async def mini_desk_reply(ticket_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        desk = await _desk(session, request)
        body = await _body(request)
        try:
            reply = await desk_reply(session, desk, _ticket_id(ticket_id), body.get("body"))
        except DeskError as exc:
            await rollback_quiet(session)
            raise _desk_http_error(exc) from None
        if reply.repeated:
            return _no_store({"ok": True, "repeated": True, "message": REPLY_REPEATED})
        # The reply is committed; only now is the customer told.
        await _send_notice(session, desk, reply)
        return _no_store({"ok": True, "repeated": False, "message": REPLY_SAVED})

    @app.post("/api/mini/desk/tickets/{ticket_id}/close")
    async def mini_desk_close(ticket_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        desk = await _desk(session, request)
        try:
            closed = await desk_close(session, desk, _ticket_id(ticket_id))
        except DeskError as exc:
            await rollback_quiet(session)
            raise _desk_http_error(exc) from None
        return _no_store({"ok": True, "closed": closed, "message": TICKET_CLOSED if closed else ALREADY_CLOSED})
