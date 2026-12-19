"""Owner page: a one-time link that binds a shop owner's real Telegram account to the shop."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bot_links import bot_deep_link
from app.services.miniapp_main_app import platform_bot_username
from app.services.owner_telegram_link import LINK_TTL, OwnerLinkError, issue_owner_link

LINK_URL = "/resellers/{user_id}/owner-telegram-link"
# bot_users.id is a PostgreSQL integer; anything outside it is a 422, never a database error.
USER_ID_MAX = 2**31 - 1


def _back_to_edit(user_id: int, *, err: str) -> RedirectResponse:
    return RedirectResponse(f"/resellers?edit={int(user_id)}&err={quote(err)}", status_code=303)


def register_reseller_owner_link_pages(
    app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable
) -> None:
    @app.post(LINK_URL, response_class=HTMLResponse)
    async def reseller_owner_telegram_link(
        request: Request,
        user_id: int = Path(gt=0, le=USER_ID_MAX),
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        """Show a fresh link once; only its hash is stored, so reopening the page mints a new one.

        Explicit platform owner only (``require_admin``), the same guard as the reseller edit page.
        """
        try:
            issued = await issue_owner_link(session, shop_id=user_id)
        except OwnerLinkError as exc:
            return _back_to_edit(user_id, err=str(exc))
        response = render(
            request,
            "reseller_owner_link.html",
            {
                "staff": staff,
                "shop_id": int(user_id),
                "link_url": bot_deep_link(platform_bot_username(), issued.start_payload),
                "start_command": f"/start {issued.start_payload}",
                "ttl_minutes": int(LINK_TTL.total_seconds() // 60),
            },
        )
        # The link works for anyone who opens it; keep it out of browser and proxy caches.
        response.headers["Cache-Control"] = "no-store"
        return response
