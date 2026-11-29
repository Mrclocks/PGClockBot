"""What a tenant's channel posts brought: people who opened the bot from a post's buttons, how many of them were
new to the bot, and how many bought something afterwards.

A visit is recorded once per post and person, from the post's token in the start link; the token is looked up
within the bot's own tenant, so a link of one shop's post opened in another shop's bot counts nowhere. Telegram
does not tell a bot about taps on link buttons, so a tap that never reaches the bot is not counted. Counts are
aggregated in SQL for one page of posts at a time.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ChannelPost, ChannelPostVisit, Order
from app.services.channel_posts import HISTORY_LIMIT, STATUS_REMOVED, STATUS_SENT
from app.services.message_buttons import shop_key
from app.services.share_links import is_post_token

COUNTED_STATUSES = (STATUS_SENT, STATUS_REMOVED)


@dataclass(frozen=True, slots=True)
class PostStats:
    visitors: int = 0
    new_people: int = 0
    buyers: int = 0
    orders: int = 0


EMPTY_STATS = PostStats()


async def record_visit(session: AsyncSession, *, shop_id: int | None, token: str | None, person: BotUser) -> bool:
    """Count ``person`` for the tenant's post with ``token`` (once); False when the token is not this tenant's."""
    if not is_post_token(token):
        return False
    post = (
        await session.execute(
            select(ChannelPost.id, ChannelPost.sent_at).where(
                ChannelPost.token == str(token),
                ChannelPost.shop_key == shop_key(shop_id),
                ChannelPost.status.in_(COUNTED_STATUSES),
            )
        )
    ).first()
    if post is None:
        return False
    is_new = bool(post.sent_at and person.created_at and person.created_at >= post.sent_at)
    result = await session.execute(
        insert(ChannelPostVisit)
        .values(post_id=int(post.id), bot_user_id=int(person.id), is_new=is_new)
        .on_conflict_do_nothing(constraint="uq_channel_post_visits_person")
    )
    await session.commit()
    return bool(result.rowcount)


async def post_stats(session: AsyncSession, shop_id: int | None, post_ids: list[int]) -> dict[int, PostStats]:
    """Counts of each of the tenant's posts in ``post_ids`` (two grouped queries, whatever the page size)."""
    ids = [int(i) for i in post_ids][:HISTORY_LIMIT]
    if not ids:
        return {}
    key = shop_key(shop_id)
    owned = select(ChannelPost.id).where(ChannelPost.id.in_(ids), ChannelPost.shop_key == key)
    visits = await session.execute(
        select(
            ChannelPostVisit.post_id,
            func.count(),
            func.count().filter(ChannelPostVisit.is_new.is_(True)),
        )
        .where(ChannelPostVisit.post_id.in_(owned))
        .group_by(ChannelPostVisit.post_id)
    )
    counts = {int(pid): (int(total), int(new)) for pid, total, new in visits.all()}
    bought_after = and_(
        Order.user_id == ChannelPostVisit.bot_user_id,
        Order.delivered_at.is_not(None),
        Order.delivered_at >= ChannelPostVisit.visited_at,
        func.coalesce(Order.reseller_id, 0) == key,
    )
    sales = await session.execute(
        select(ChannelPostVisit.post_id, func.count(func.distinct(Order.user_id)), func.count(Order.id))
        .join(Order, bought_after)
        .where(ChannelPostVisit.post_id.in_(owned))
        .group_by(ChannelPostVisit.post_id)
    )
    buys = {int(pid): (int(buyers), int(orders)) for pid, buyers, orders in sales.all()}
    return {
        pid: PostStats(*counts.get(pid, (0, 0)), *buys.get(pid, (0, 0)))
        for pid in ids
        if pid in counts or pid in buys
    }


async def list_posts(
    session: AsyncSession, shop_id: int | None, *, channel_id: int | None = None, limit: int = HISTORY_LIMIT
) -> list[ChannelPost]:
    """The tenant's latest posts, newest first (optionally of one channel)."""
    clauses = [ChannelPost.shop_key == shop_key(shop_id)]
    if channel_id is not None:
        clauses.append(ChannelPost.channel_id == int(channel_id))
    return list(
        await session.scalars(
            select(ChannelPost).where(*clauses).order_by(ChannelPost.id.desc()).limit(max(1, min(int(limit), HISTORY_LIMIT)))
        )
    )


async def forget_post(session: AsyncSession, shop_id: int | None, post_id: int) -> bool:
    """Delete the record of one of the tenant's posts (the post in the channel stays as it is)."""
    result = await session.execute(
        delete(ChannelPost).where(ChannelPost.id == int(post_id), ChannelPost.shop_key == shop_key(shop_id))
    )
    await session.commit()
    return bool(result.rowcount)
