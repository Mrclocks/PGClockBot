"""Each support desk's ticket categories: list, add, delete, and check a customer's choice.

The desk (``shop_id``, None = platform) is resolved by the caller from the bot, the Mini App scope or the
authenticated staff member; a category id from a request is only accepted when it is that desk's.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TicketCategory
from app.services.numbers import to_fa_digits

MAX_CATEGORIES = 10
TITLE_MAX = 30


class CategoryError(ValueError):
    """A category rule the customer or staff must see (Persian, safe to show)."""


def _desk(shop_id: int | None):
    return TicketCategory.shop_id.is_(None) if shop_id is None else TicketCategory.shop_id == int(shop_id)


async def list_categories(session: AsyncSession, shop_id: int | None) -> list[TicketCategory]:
    return list(await session.scalars(
        select(TicketCategory).where(_desk(shop_id)).order_by(TicketCategory.id).limit(MAX_CATEGORIES)
    ))


async def desk_category_id(session: AsyncSession, shop_id: int | None, raw: object) -> int | None:
    """The chosen category id when it is this desk's; None for no choice. Raises ``CategoryError``."""
    if raw in (None, "", 0, "0"):
        return None
    if isinstance(raw, bool) or not str(raw).isdigit():
        raise CategoryError("دستهٔ تیکت نامعتبر است")
    found = await session.scalar(select(TicketCategory.id).where(TicketCategory.id == int(str(raw)), _desk(shop_id)))
    if found is None:
        raise CategoryError("دستهٔ تیکت نامعتبر است")
    return int(found)


async def add_category(session: AsyncSession, shop_id: int | None, title: object) -> TicketCategory:
    text = " ".join(str(title or "").split())
    if not text:
        raise CategoryError("نام دسته را بنویسید")
    if len(text) > TITLE_MAX:
        raise CategoryError(f"نام دسته حداکثر {to_fa_digits(TITLE_MAX)} حرف است")
    count = await session.scalar(select(func.count(TicketCategory.id)).where(_desk(shop_id)))
    if int(count or 0) >= MAX_CATEGORIES:
        raise CategoryError(f"حداکثر {to_fa_digits(MAX_CATEGORIES)} دسته")
    row = TicketCategory(shop_id=shop_id, title=text)
    session.add(row)
    await session.commit()
    return row


async def delete_category(session: AsyncSession, shop_id: int | None, category_id: int) -> bool:
    """Remove the desk's category; its tickets keep no category (ON DELETE SET NULL)."""
    result = await session.execute(delete(TicketCategory).where(TicketCategory.id == int(category_id), _desk(shop_id)))
    await session.commit()
    return result.rowcount == 1


async def category_titles(session: AsyncSession, ids: set[int]) -> dict[int, str]:
    """Titles for a page of tickets, in one query."""
    if not ids:
        return {}
    rows = await session.execute(select(TicketCategory.id, TicketCategory.title).where(TicketCategory.id.in_(ids)))
    return {int(cid): str(title) for cid, title in rows}
