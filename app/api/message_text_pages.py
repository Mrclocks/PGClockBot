"""The writing bar's requests: a shop's ready texts, and a test send of one text to the sender's own account.

Every answer is JSON, so the form being written keeps its words. The shop is always the one of the session.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MessageTextPreset
from app.services.authz import authz_from_staff, can_shop
from app.services.broadcast_test_send import send_test_broadcast
from app.services.formatting import format_number
from app.services.message_text_presets import delete_text_preset, list_text_presets, save_text_preset
from app.services.message_variables import STAFF_MESSAGE_FIELD
from app.services.redact import user_safe_error
from app.services.setting_test_send import send_test_setting
from app.services.shop_scope import ShopScopeError, is_platform_admin, resolve_shop_scope_id

TEXTS_PATH = "/message-texts"
# Whoever can write to customers from the panel: a group message, a campaign, or one customer.
WRITER_PERMISSIONS = ("broadcast", "campaigns", "dashboard")
SETTINGS_PERMISSION = "shop_settings"
# A text and its name; nothing here carries a file.
MAX_BODY_BYTES = 64 * 1024
MAX_ID = 2**31 - 1


def _scope(staff: dict, *permissions: str) -> int | None:
    """None for the platform owner, else the staff member's shop when they hold one of ``permissions``."""
    if is_platform_admin(staff):
        return None
    actor = authz_from_staff(staff)
    if not any(can_shop(actor, permission) for permission in permissions):
        raise HTTPException(403)
    try:
        shop_id = resolve_shop_scope_id(staff)
    except ShopScopeError:
        raise HTTPException(403) from None
    if shop_id is None:
        raise HTTPException(403)
    return int(shop_id)


def _item(row: MessageTextPreset) -> dict[str, int | str]:
    return {"id": row.id, "name": row.name, "text": row.text}


async def _form(request: Request) -> dict[str, str]:
    length = request.headers.get("content-length") or ""
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, "متن خیلی بلند است")
    return {key: str(value) for key, value in (await request.form()).items()}


def register_message_text_pages(app: FastAPI, *, require_staff: Callable, get_db: Callable) -> None:
    @app.get(TEXTS_PATH)
    async def ready_texts(staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)) -> JSONResponse:
        rows = await list_text_presets(session, _scope(staff, *WRITER_PERMISSIONS))
        return JSONResponse({"items": [_item(row) for row in rows]}, headers={"Cache-Control": "no-store"})

    @app.post(TEXTS_PATH)
    async def save_ready_text(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        shop_id = _scope(staff, *WRITER_PERMISSIONS)
        form = await _form(request)
        try:
            row = await save_text_preset(session, shop_id, name=form.get("name", ""), text=form.get("text", ""))
        except ValueError as exc:
            return JSONResponse({"error": user_safe_error(exc)}, status_code=400)
        return JSONResponse({"item": _item(row)})

    @app.post(TEXTS_PATH + "/{preset_id}/delete")
    async def delete_ready_text(
        preset_id: int, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        shop_id = _scope(staff, *WRITER_PERMISSIONS)
        if not 0 < preset_id <= MAX_ID or not await delete_text_preset(session, shop_id, preset_id):
            return JSONResponse({"error": "این متن پیدا نشد"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post(TEXTS_PATH + "/test")
    async def send_text_to_me(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        form = await _form(request)
        key, text = form.get("key", ""), form.get("text", "")
        to_customers = key == STAFF_MESSAGE_FIELD
        shop_id = _scope(staff, *(WRITER_PERMISSIONS if to_customers else (SETTINGS_PERMISSION,)))
        try:
            if to_customers:
                sent = await send_test_broadcast(session, shop_id=shop_id, text=text, buttons=None)
            else:
                sent = await send_test_setting(session, shop_id=shop_id, key=key, text=text)
        except ValueError as exc:
            await session.rollback()
            return JSONResponse({"error": user_safe_error(exc)}, status_code=400)
        who = "تلگرام شما" if sent == 1 else f"{format_number(sent)} حساب ادمین"
        return JSONResponse({"message": f"به {who} فرستاده شد"})
