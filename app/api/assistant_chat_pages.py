"""The assistant's window on every panel page: its content, loaded on the first tap, one answer per message, and the
tap that confirms a prepared change.

Owner only. Opening the window reads the database and never a provider; every route refuses once it is off.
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
from app.services.assistant_actions import NOT_FOUND, ActionStatus, Asker, change_card
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import (
    OFF, AssistantProblem, Problem, ask, decide_change, new_chat_key, starters_for, suggestions_for,
)
from app.services.assistant_history import ChatLine, last_chat_key, load_chat
from app.services.assistant_queries import Place, ToolScope, person_name
from app.services.assistant_suggestions import (
    BLOCKED, EXPIRING, HIS_ORDERS, HIS_SERVICES, NO_SERVICE, PANEL_USERS, PLANS, RECEIPTS, RESELLERS, SETTINGS_ON, TICKETS, TODAY,
)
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
DECIDE_PATH = "/assistant/change"
PAGE_NAME_MAX = 32
PG_INTEGER_MAX = 2**31 - 1
FAILED = "کاری انجام نشد؛ دوباره امتحان کنید."
_CHAT_KEY_RE = re.compile(r"[0-9a-f]{16}")
# Only the platform owner has the assistant for now.
PLATFORM: int | None = None

CARD_LINKS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "/users/{}/edit", CardKind.SERVICE: "/users/{}/edit#user-services",
    CardKind.RESELLER: "/resellers/{}/edit", CardKind.ORDER: "/finance?tab=orders&q={}",
    CardKind.PAYMENT: "/finance?tab=payments&q={}", CardKind.TICKET: "/tickets?tg={}",
    CardKind.PLAN: "/plans/{}/edit", CardKind.PANEL: "/pg",
}
REPORT_LINK = "/finance?tab=reports&period={}"
CARD_ICONS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "user", CardKind.RESELLER: "users-pair", CardKind.SERVICE: "nodes", CardKind.ORDER: "cart",
    CardKind.PAYMENT: "card", CardKind.TICKET: "chat", CardKind.REPORT: "sales", CardKind.PLACE: "gear",
    CardKind.PLAN: "plans", CardKind.SETTING: "sliders", CardKind.PANEL: "server", CardKind.ACTION: "edit",
}

# The picture of each question an empty chat can offer.
STARTER_ICONS: dict[str, str] = {
    TODAY: "sales", EXPIRING: "time", RECEIPTS: "receipt", TICKETS: "ticket", PLANS: "plans", PANEL_USERS: "server",
    RESELLERS: "reseller", NO_SERVICE: "users", BLOCKED: "ban", SETTINGS_ON: "sliders", HIS_SERVICES: "nodes", HIS_ORDERS: "cart",
}
# Sending the same words again can help only here; the other problems need something done first.
_WORTH_ANOTHER_TRY = frozenset({Problem.PROVIDER, Problem.BUSY})


def card_href(card: Card) -> str:
    """The panel page of a result; ``""`` for one that cannot be opened here, such as a bot menu."""
    if card.kind is CardKind.ACTION:
        return ""
    if card.kind in (CardKind.PLACE, CardKind.SETTING):
        return card.target if card.target.startswith("/") and not card.target.startswith("//") else ""
    if card.kind is CardKind.REPORT:
        return REPORT_LINK.format(card.target)
    return CARD_LINKS[card.kind].format(card.entity_id)


_CARD_CONTEXT = {"card_href": card_href, "card_icons": CARD_ICONS, "waiting": ActionStatus.PENDING.value}


def _asker(staff: dict) -> Asker:
    viewer = viewer_from_context(
        staff, hierarchy_identity(staff), is_owner=is_explicit_owner_staff(staff),
        marketing_sections=marketing_sections(staff), tool_sections=tool_sections(staff),
    )

    def find_places(query: str) -> list[Place]:
        return [Place(hit.label, hit.where, hit.href) for hit in panel_search(viewer, query)]

    return Asker(f"web:{int(staff.get('bot_user_id') or 0)}", ToolScope(PLATFORM, find_places, staff))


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
            "lines": lines, **_CARD_CONTEXT, **context,
        })
        return bytes(response.body).decode()

    @app.get(WINDOW_PATH, response_class=HTMLResponse)
    async def assistant_window(
        request: Request, customer: int = Query(0, ge=0, le=PG_INTEGER_MAX), page: str = Query("", max_length=PAGE_NAME_MAX),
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
            "suggestions": await suggestions_for(session, asker, chat_key=chat_key, page=page, customer_id=customer),
            "starters": await starters_for(session, asker, page=page, customer_id=customer), "starter_icons": STARTER_ICONS,
            **_CARD_CONTEXT,
        })
        response.headers["Cache-Control"] = "no-store"
        return response

    async def suggested(session: AsyncSession, asker: Asker, chat_key: str, body: dict) -> list[dict[str, str]]:
        found = await suggestions_for(
            session, asker, chat_key=chat_key, page=_text(body.get("page"))[:PAGE_NAME_MAX],
            customer_id=_number(body.get("customer")),
        )
        return [{"label": item.label, "text": item.text} for item in found]

    @app.post(ASK_PATH)
    async def assistant_ask(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        body = await json_object(request)
        key = _text(body.get("chat_key"))
        chat_key = key if _CHAT_KEY_RE.fullmatch(key) else new_chat_key()
        asker = _asker(staff)
        await session.commit()  # no transaction stays open while a provider answers
        try:
            answer = await ask(
                SessionLocal, asker, _text(body.get("text")), chat_key=chat_key, customer_id=_number(body.get("customer"))
            )
            html = lines_html(request, [ChatLine(True, answer.text, answer.cards)], notice=answer.notice)
            return JSONResponse({
                "html": html, "chat_key": answer.chat_key, "suggestions": await suggested(session, asker, chat_key, body),
            })
        except AssistantProblem as problem:
            html = lines_html(request, [], problem=str(problem), needs_setup=problem.kind is Problem.SETUP,
                              can_retry=problem.kind in _WORTH_ANOTHER_TRY)
        except Exception:  # last resort: the window must get an answer, never a stack trace
            logger.exception("assistant question failed")
            html = lines_html(request, [], problem=FAILED, can_retry=True)
        return JSONResponse({"html": html, "chat_key": chat_key})

    @app.post(DECIDE_PATH)
    async def assistant_change(
        request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        """Apply or drop one prepared change; answers with its card in the state it has now."""
        body = await json_object(request)
        asker, action_id, approve = _asker(staff), _number(body.get("id")), body.get("approve")
        if not action_id or not isinstance(approve, bool):
            raise HTTPException(400, NOT_FOUND)
        await session.commit()  # applying may wait for PasarGuard
        error = ""
        try:
            card = await decide_change(SessionLocal, asker, action_id, approve=approve)
        except (ValueError, AssistantProblem) as exc:
            error, card = str(exc), await change_card(session, asker, action_id)
        if card is None:
            raise HTTPException(404, NOT_FOUND)
        html = bytes(render(request, "_assistant_card.html", {"card": card, **_CARD_CONTEXT}).body).decode()
        return JSONResponse({"html": html, "error": error})
