"""The assistant's window on every panel page: its content, loaded on the first tap, and one answer per message.

Owner only. Opening the window reads the database and never a provider; both routes refuse once it is off.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.json_body import json_object
from app.db.models import BotUser
from app.db.session import SessionLocal
from app.services import assistant_models, assistant_settings
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import (
    OFF, Asker, AssistantProblem, ChatLine, Problem, ask, last_chat_key, load_chat, new_chat_key,
)
from app.services.assistant_queries import Place, ToolScope, person_name
from app.services.identity_chrome import hierarchy_identity
from app.services.marketing_nav import marketing_sections
from app.services.panel_nav import viewer_from_context
from app.services.panel_search import panel_search
from app.services.platform_identity import is_explicit_owner_staff
from app.services.tools_nav import tool_sections
from app.services.users_ops import scoped_users_where

logger = logging.getLogger(__name__)

WINDOW_PATH = "/assistant/window"
ASK_PATH = "/assistant/ask"
PG_INTEGER_MAX = 2**31 - 1
FAILED = "کاری انجام نشد؛ دوباره امتحان کنید."
_CHAT_KEY_RE = re.compile(r"[0-9a-f]{16}")
# Only the platform owner has the assistant for now.
PLATFORM: int | None = None

CARD_LINKS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "/users/{}/edit", CardKind.SERVICE: "/users/{}/edit#user-services",
    CardKind.RESELLER: "/resellers/{}/edit", CardKind.ORDER: "/finance?tab=orders&q={}",
    CardKind.PAYMENT: "/finance?tab=payments&q={}", CardKind.TICKET: "/tickets?tg={}",
}
REPORT_LINK = "/finance?tab=reports&period={}"
CARD_ICONS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "user", CardKind.RESELLER: "users-pair", CardKind.SERVICE: "nodes", CardKind.ORDER: "cart",
    CardKind.PAYMENT: "card", CardKind.TICKET: "chat", CardKind.REPORT: "sales", CardKind.PLACE: "gear",
}


def card_href(card: Card) -> str:
    """The panel page of a result; ``""`` for one that cannot be opened here, such as a bot menu."""
    if card.kind is CardKind.PLACE:
        return card.target if card.target.startswith("/") and not card.target.startswith("//") else ""
    if card.kind is CardKind.REPORT:
        return REPORT_LINK.format(card.target)
    return CARD_LINKS[card.kind].format(card.entity_id)


def _asker(staff: dict) -> Asker:
    viewer = viewer_from_context(
        staff, hierarchy_identity(staff), is_owner=is_explicit_owner_staff(staff),
        marketing_sections=marketing_sections(staff), tool_sections=tool_sections(staff),
    )

    def find_places(query: str) -> list[Place]:
        return [Place(hit.label, hit.where, hit.href) for hit in panel_search(viewer, query)]

    return Asker(f"web:{int(staff.get('bot_user_id') or 0)}", ToolScope(shop_id=PLATFORM, find_places=find_places))


async def _customer_name(session: AsyncSession, customer_id: int) -> str:
    """The customer whose page is open, for the «این صفحه» chip."""
    if not customer_id:
        return ""
    user = await session.scalar(select(BotUser).where(BotUser.id == customer_id, scoped_users_where(PLATFORM)))
    return person_name(user) if user else ""


def _number(value: object) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 < value <= PG_INTEGER_MAX
    return value if ok else 0


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def register_assistant_chat_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    def lines_html(request: Request, lines: list[ChatLine], **context: object) -> str:
        response = render(request, "_assistant_lines.html", {
            "lines": lines, "card_href": card_href, "card_icons": CARD_ICONS, **context,
        })
        return bytes(response.body).decode()

    @app.get(WINDOW_PATH, response_class=HTMLResponse)
    async def assistant_window(
        request: Request, customer: int = Query(0, ge=0, le=PG_INTEGER_MAX),
        staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> HTMLResponse:
        if not (await assistant_settings.load_config(session)).enabled:
            raise HTTPException(404, OFF)
        asker = _asker(staff)
        chat_key = await last_chat_key(session, asker)
        models = await assistant_models.list_rows(session, shop_id=PLATFORM)
        response = render(request, "_assistant_window.html", {
            "chat_key": chat_key,
            "lines": await load_chat(session, asker, chat_key) if chat_key else [],
            "model": next((m.provider_label for m in models if m.role), ""),
            "customer_name": await _customer_name(session, customer),
            "card_href": card_href, "card_icons": CARD_ICONS,
        })
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(ASK_PATH)
    async def assistant_ask(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        body = await json_object(request)
        key = _text(body.get("chat_key"))
        chat_key = key if _CHAT_KEY_RE.fullmatch(key) else new_chat_key()
        await session.commit()  # no transaction stays open while a provider answers
        try:
            answer = await ask(
                SessionLocal, _asker(staff), _text(body.get("text")), chat_key=chat_key,
                customer_id=_number(body.get("customer")),
            )
        except AssistantProblem as problem:
            html = lines_html(request, [], problem=str(problem), needs_setup=problem.kind is Problem.SETUP)
            return JSONResponse({"html": html, "chat_key": chat_key, "off": problem.kind is Problem.OFF})
        except Exception:  # last resort: the window must get an answer, never a stack trace
            logger.exception("assistant question failed")
            return JSONResponse({"html": lines_html(request, [], problem=FAILED), "chat_key": chat_key, "off": False})
        html = lines_html(request, [ChatLine(True, answer.text, answer.cards)], notice=answer.notice)
        return JSONResponse({"html": html, "chat_key": answer.chat_key, "off": False})
