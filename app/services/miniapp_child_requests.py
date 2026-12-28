"""Requests for sub-representation and the settings for selling it, in the Mini App of a representative.

Every rule and the scope check live in the services below; here is only who calls and the answer for the screen.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services import child_application_decisions as decisions
from app.services import child_application_desk as desk
from app.services import child_sales as sales
from app.services import child_terms
from app.services.child_sales_fields import AUTO_KEY, SALES_FIELDS, SELL_KEY, WARN_KEY
from app.services.gift_codes import utc
from app.services.formatting import format_toman
from app.services.miniapp_children import representative_staff
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_staff import MiniStaff

APPROVED = "انجام شد و به خریدار خبر داده شد"
APPLYING = "پاسارگارد هنوز تأیید نکرده است؛ خودکار پیگیری می‌شود"
REJECTED, REFUNDED = "درخواست رد شد", "رد شد و {amount} به کیف پول خریدار برگشت"


def _item(card: desk.RequestCard) -> dict[str, Any]:
    return {
        "id": card.id, "name": card.buyer_name, "handle": card.buyer_handle, "plan": card.package, "renewal": card.is_renewal,
        "gigabytes": card.gb, "users": card.users, "days": card.days, "price": card.amount, "username": card.wished_name,
        "state": "منتظر تأیید" if card.can_approve else card.status_label, "problem": card.problem, "cost": card.cost,
        "created_at": utc(card.created_at).isoformat() if card.created_at else None,
        "can_approve": card.can_approve, "can_reject": card.can_reject,
    }


async def _own(session: AsyncSession, staff: Mapping[str, Any], request_id: int) -> desk.RequestCard:
    try:
        return await desk.request_card(session, staff, request_id)
    except ValueError as exc:
        raise NotInShop(str(exc)) from None


async def requests_page(session: AsyncSession, who: MiniStaff, *, page: int) -> dict[str, Any]:
    listing = await desk.request_page(session, await representative_staff(session, who), page=page)
    pager = listing.pager
    return {
        "items": [_item(card) for card in listing.cards], "total": pager["total"], "page": pager["page"], "pages": pager["pages"],
    }


async def approve(session: AsyncSession, who: MiniStaff, request_id: int, *, expected_amount: int | None) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    await _own(session, staff, request_id)
    done = await decisions.approve(
        session, staff, request_id, expected_amount=expected_amount, reviewer_tg=int(who.user.telegram_id)
    )
    return {"changed": True, "message": APPROVED if done.is_done else APPLYING}


async def reject(session: AsyncSession, who: MiniStaff, request_id: int) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    await _own(session, staff, request_id)
    refunded = await decisions.reject(session, staff, request_id, reviewer_tg=int(who.user.telegram_id))
    amount = format_toman(refunded, get_settings().currency)
    return {"changed": True, "message": REFUNDED.format(amount=amount) if refunded else REJECTED}


def _sales(state: sales.SalesState) -> dict[str, Any]:
    warn = next(field for field in SALES_FIELDS if field.key == WARN_KEY)
    return {
        "on": state.is_on, "auto": state.values[AUTO_KEY] == "1", "warn": int(state.values[WARN_KEY]), "terms": state.terms.text,
        "terms_on": state.terms.is_on, "terms_button": state.terms.button, "terms_again": state.terms.asks_again,
        "button_max": child_terms.BUTTON_MAX,
        "warn_choices": [{"id": int(value), "label": label} for value, label in warn.choices], "terms_max": child_terms.TERMS_MAX,
        "note": f"{state.gap}." if state.gap else "",
    }


async def sales_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    return _sales(await sales.sales_state(session, await representative_staff(session, who)))


async def save_sales(
    session: AsyncSession, who: MiniStaff, *, on: bool, auto: bool, warn: int, terms: str,
    terms_on: bool | None, terms_button: str | None, terms_again: bool | None,
) -> dict[str, Any]:
    """The last three are ``None`` from a page opened before they existed, and then stay as they are."""
    staff = await representative_staff(session, who)
    await sales.save_sales(session, staff, {SELL_KEY: str(int(on)), AUTO_KEY: str(int(auto)), WARN_KEY: str(warn)})
    await child_terms.save_terms(session, staff, terms, is_on=terms_on, button=terms_button, asks_again=terms_again)
    return {"changed": True}
