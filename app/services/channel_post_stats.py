"""What a tenant's channel posts brought: people who opened the bot from a post's buttons, how many of them were
new to the bot, and how many bought something afterwards.

A visit is recorded once per post and person, from the post's token in the start link; the token is looked up
within the bot's own tenant, so a link of one shop's post opened in another shop's bot counts nowhere. A person is
new when this visit is their first contact with the bot: their account was made moments before, after the post went
out. Telegram does not tell a bot about taps on link buttons; a channel in «tap» mode counts every tap instead
(``record_tap``). Counts are aggregated in SQL for one page of posts at a time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import Select, and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ChannelPost, ChannelPostTap, ChannelPostVisit, Order
from app.services.channel_posts import HISTORY_LIMIT, STATUS_REMOVED, STATUS_SENT
from app.services.message_buttons import KIND_PLAN, KIND_SCREEN, ButtonSpec, load_buttons, sender_rules, shop_key
from app.services.share_links import is_post_token

COUNTED_STATUSES = (STATUS_SENT, STATUS_REMOVED)
# An account made this recently was made by this very visit (the start link, after the entry gates).
NEW_PERSON_WINDOW = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class PostStats:
    visitors: int = 0
    new_people: int = 0
    buyers: int = 0
    orders: int = 0
    taps: int = 0
    tappers: int = 0


def is_first_contact(person: BotUser, sent_at: datetime | None, *, now: datetime | None = None) -> bool:
    """The person reached the bot for the first time through this post: their account is new and newer than it."""
    created = person.created_at
    if created is None or sent_at is None or created < sent_at:
        return False
    return (now or datetime.now(timezone.utc)) - created <= NEW_PERSON_WINDOW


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
    is_new = is_first_contact(person, post.sent_at)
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
    taps = await _tap_counts(session, owned)
    return {
        pid: PostStats(*counts.get(pid, (0, 0)), *buys.get(pid, (0, 0)), *taps.get(pid, (0, 0)))
        for pid in ids
        if pid in counts or pid in buys or pid in taps
    }


async def _tap_counts(session: AsyncSession, owned: Select) -> dict[int, tuple[int, int]]:
    """(all taps, people who tapped) of the posts in ``owned`` that were tapped at least once."""
    rows = await session.execute(
        select(ChannelPost.id, ChannelPost.taps, func.count(ChannelPostTap.id))
        .outerjoin(ChannelPostTap, ChannelPostTap.post_id == ChannelPost.id)
        .where(ChannelPost.id.in_(owned), ChannelPost.taps > 0)
        .group_by(ChannelPost.id, ChannelPost.taps)
    )
    return {int(pid): (int(total), int(people)) for pid, total, people in rows.all()}


@dataclass(frozen=True, slots=True)
class Tap:
    """What a tap on a tap-mode button opens: the button and the post's token for its start link."""

    button: ButtonSpec
    token: str


async def record_tap(
    session: AsyncSession, *, shop_id: int | None, post_id: int, index: int, telegram_id: int
) -> Tap | None:
    """Count a tap on button ``index`` of the tenant's post and return what it opens; ``None`` for anything else.

    The post and its buttons are read again within this bot's tenant, so a forged callback cannot open a screen
    or count a tap anywhere else.
    """
    post = await session.scalar(
        select(ChannelPost).where(
            ChannelPost.id == int(post_id), ChannelPost.shop_key == shop_key(shop_id), ChannelPost.status == STATUS_SENT
        )
    )
    if post is None or not post.buttons:
        return None
    buttons = load_buttons(post.buttons, await sender_rules(session, shop_id))
    if not 0 <= index < len(buttons) or buttons[index].kind not in (KIND_SCREEN, KIND_PLAN):
        return None
    await session.execute(
        update(ChannelPost).where(ChannelPost.id == post.id).values(taps=ChannelPost.taps + 1)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        insert(ChannelPostTap).values(post_id=int(post.id), telegram_id=int(telegram_id))
        .on_conflict_do_nothing(constraint="uq_channel_post_taps_person")
    )
    await session.commit()
    return Tap(buttons[index], str(post.token))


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
