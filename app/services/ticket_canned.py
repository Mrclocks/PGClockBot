"""Each support desk's canned replies: list, add, delete, and fill in for one ticket.

Every function takes the desk (``shop_id``, None = platform) resolved by the caller from the
authenticated staff member; a reply id is only a lookup key inside that desk.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Ticket, TicketCannedReply
from app.services.numbers import to_fa_digits
from app.services.safe_format import safe_format

MAX_REPLIES = 20
TITLE_MAX = 40
BODY_MAX = 1000
VARIABLES_HELP = "{name} نام مشتری و {ticket} شمارهٔ تیکت"


def _desk(shop_id: int | None):
    return TicketCannedReply.shop_id.is_(None) if shop_id is None else TicketCannedReply.shop_id == int(shop_id)


async def list_canned(session: AsyncSession, shop_id: int | None) -> list[TicketCannedReply]:
    return list(await session.scalars(
        select(TicketCannedReply).where(_desk(shop_id)).order_by(TicketCannedReply.id).limit(MAX_REPLIES)
    ))


async def get_canned(session: AsyncSession, shop_id: int | None, reply_id: int) -> TicketCannedReply | None:
    return await session.scalar(
        select(TicketCannedReply).where(TicketCannedReply.id == int(reply_id), _desk(shop_id))
    )


def _clean(value: object, *, field: str, limit: int) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError(f"{field} را بنویسید")
    if len(text) > limit:
        raise ValueError(f"{field} حداکثر {to_fa_digits(limit)} حرف است")
    return text


async def add_canned(session: AsyncSession, shop_id: int | None, *, title: object, body: object) -> TicketCannedReply:
    row = TicketCannedReply(
        shop_id=shop_id, title=_clean(title, field="عنوان", limit=TITLE_MAX),
        body=_clean(body, field="متن پاسخ", limit=BODY_MAX),
    )
    count = await session.scalar(select(func.count(TicketCannedReply.id)).where(_desk(shop_id)))
    if int(count or 0) >= MAX_REPLIES:
        raise ValueError(f"حداکثر {to_fa_digits(MAX_REPLIES)} پاسخ آماده")
    session.add(row)
    await session.commit()
    return row


async def delete_canned(session: AsyncSession, shop_id: int | None, reply_id: int) -> bool:
    result = await session.execute(
        delete(TicketCannedReply).where(TicketCannedReply.id == int(reply_id), _desk(shop_id))
    )
    await session.commit()
    return result.rowcount == 1


async def fill_canned(session: AsyncSession, reply: TicketCannedReply, ticket: Ticket) -> str:
    """The reply text for this ticket; only {name} and {ticket} are filled, any other braces stay as typed."""
    customer = await session.get(BotUser, int(ticket.user_id)) if ticket.user_id else None
    name = (getattr(customer, "full_name", None) or "").split(" ")[0] or "کاربر"
    return safe_format(reply.body, name=name, ticket=to_fa_digits(int(ticket.id)))
