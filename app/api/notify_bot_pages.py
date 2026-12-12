"""Owner pages for «ربات اعلان»: connect, test and disconnect the notification bot, choose its notices.

Platform owner only (``require_admin`` is the explicit Owner). The token is never sent back to the
browser; every route redirects to the «ربات اعلان» section with a short message.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services import notify_bot
from app.services.notifications import PLATFORM_NOTIFY_PREFS
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)

SECTION = "/settings?tab=notifications&section=bot"


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"&ok={quote(ok)}" if ok else f"&err={quote(err)}" if err else ""
    return RedirectResponse(SECTION + query, status_code=303)


def flash_for_test(result: notify_bot.TestResult) -> tuple[str, str]:
    """(ok, err) flash texts for a test send."""
    if not result.missed:
        return f"پیام آزمایشی به هر {to_fa_digits(len(result.reached))} مدیر رسید.", ""
    missed = "، ".join(to_fa_digits(chat_id) for chat_id in result.missed)
    text = (f"پیام به {to_fa_digits(len(result.reached))} از {to_fa_digits(len(result.reached) + len(result.missed))} "
            f"مدیر رسید. این مدیران باید ربات اعلان را در تلگرام استارت کنند: {missed} — تا آن موقع اعلان‌هایشان از ربات اصلی می‌آید.")
    return ("", text) if not result.reached else (text, "")


async def notify_bot_context(session: AsyncSession, prefs: dict[str, bool]) -> dict[str, object]:
    """Template values for the «ربات اعلان» section: state and the notices it may carry."""
    state = await notify_bot.load_state(session)
    titles = {key: (title, help_text) for key, title, help_text, _default in PLATFORM_NOTIFY_PREFS}
    items = [
        {"key": key, "route": notify_bot.route_key(key), "title": titles[key][0], "enabled": bool(prefs.get(key)),
         "routed": state.routes.get(key, False)}
        for key in notify_bot.ROUTABLE_KEYS if key in titles
    ]
    return {"notify_bot": state, "notify_bot_items": items, "notify_admin_count": len(get_settings().admin_ids)}


def register_notify_bot_pages(
    app: object,
    *,
    get_db: Callable[..., object],
    require_admin: Callable[..., object],
) -> None:
    @app.post("/notifications/bot/connect")
    async def notify_bot_connect(
        token: str = Form(""),
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            username = await notify_bot.connect(session, token, main_token=get_settings().bot_token)
        except notify_bot.NotifyBotRefused as exc:
            return _back(err=str(exc))
        shown = f"@{username}" if username else "ربات اعلان"
        return _back(ok=f"{shown} وصل شد. هر مدیر یک بار آن را در تلگرام استارت کند، بعد پیام آزمایشی بفرستید.")

    @app.post("/notifications/bot/test")
    async def notify_bot_test(
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            result = await notify_bot.send_test(session, list(get_settings().admin_ids))
        except notify_bot.NotifyBotRefused as exc:
            return _back(err=str(exc))
        ok, err = flash_for_test(result)
        return _back(ok=ok, err=err)

    @app.post("/notifications/bot/routes")
    async def notify_bot_routes(
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        await notify_bot.save_routes(session, dict(await request.form()))
        return _back(ok="مسیر اعلان‌ها ذخیره شد.")

    @app.post("/notifications/bot/disconnect")
    async def notify_bot_disconnect(
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        await notify_bot.disconnect(session)
        return _back(ok="ربات اعلان جدا شد؛ همهٔ اعلان‌ها از ربات اصلی می‌آیند.")
