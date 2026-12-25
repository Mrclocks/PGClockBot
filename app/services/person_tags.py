"""The tags behind a customer's name in every list of the panel: what sets them apart, their risk and
their trust.

One reader for every page, so the same person carries the same tag among the users, the orders, the tickets and the
rest. The ids come from rows the page has already scoped to the viewer; a shop reads only its own risk tag and trust.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerProfile, UserService
from app.services.account_hold_actions import customer_hold_rows
from app.services.color_tags import color_tag_meta
from app.services.customer_marks import marks_for, marks_scope
from app.services.customer_row import Mark, person_marks
from app.services.customer_trust import trust_for_staff
from app.services.user_card import can_open_user_card

PersonTags = dict[int, list[Mark]]

REPRESENTATIVE = "نماینده"
BLOCKED = "مسدود"
SWITCHED_OFF = "غیرفعال"


async def tags_of(session: AsyncSession, staff: dict, users: Iterable[BotUser | None]) -> PersonTags:
    """The tags of people the page has already read; risk and trust only for staff who may open the card."""
    people = {int(user.id): user for user in users if user is not None}
    if not people:
        return {}
    try:
        scope = marks_scope(staff)
    except PermissionError:
        return {}
    if not can_open_user_card(staff):
        # The private marks belong to the card; without it only what the list itself may say is written.
        return {user_id: person_marks(user) for user_id, user in people.items()}
    ids = list(people)
    marks = await marks_for(session, scope, ids)
    trusts = await trust_for_staff(session, staff, scope, ids)
    holds = await customer_hold_rows(session, staff, ids)
    return {
        user_id: person_marks(
            user, tag=color_tag_meta(marks[user_id].tag), trust=trusts.get(user_id), is_held=user_id in holds
        )
        for user_id, user in people.items()
    }


async def tags_for_ids(session: AsyncSession, staff: dict, user_ids: Iterable[int | None]) -> PersonTags:
    """The same for a page that knows only the ids of its (already scoped) customers."""
    return await tags_of(session, staff, (await people_by_id(session, user_ids)).values())


async def people_by_id(session: AsyncSession, user_ids: Iterable[int | None]) -> dict[int, BotUser]:
    """The people behind the rows of one (already scoped) list page, in one query."""
    ids = {int(user_id) for user_id in user_ids if user_id}
    if not ids:
        return {}
    return {int(user.id): user for user in (await session.scalars(select(BotUser).where(BotUser.id.in_(ids)))).all()}


async def tags_by_panel_username(session: AsyncSession, staff: dict, usernames: Iterable[str]) -> dict[str, list[Mark]]:
    """The tags of the customers behind PasarGuard users, by lower-case username; one shop sees only its own services."""
    names = {name.strip().lower() for name in usernames if name and name.strip()}
    if not names:
        return {}
    try:
        scope = marks_scope(staff)
    except PermissionError:
        return {}
    column = func.lower(UserService.pg_username)
    query = select(column, UserService.bot_user_id).where(column.in_(names))
    if scope is not None:
        query = query.where(UserService.shop_id == scope)
    owners = {name: int(user_id) for name, user_id in (await session.execute(query)).all()}
    tags = await tags_for_ids(session, staff, owners.values())
    return {name: tags[user_id] for name, user_id in owners.items() if tags.get(user_id)}


async def representative_tags(
    session: AsyncSession, staff: dict, rows: Iterable[tuple[BotUser, ResellerProfile]], *,
    held: Collection[int], switched_off: Collection[int],
) -> PersonTags:
    """The tags of the representatives list. Everyone there is a representative, so the role is not said; a shop that
    is stopped is what sets its owner apart."""
    rows = list(rows)
    tags = await tags_of(session, staff, [user for user, _profile in rows])
    found: PersonTags = {}
    for user, profile in rows:
        user_id = int(user.id)
        words = [word for word in tags.get(user_id, []) if word.text != REPRESENTATIVE]
        if profile.billing_suspended_at:
            stop = Mark(BLOCKED, "danger")
        elif user_id in held or user_id in switched_off or not profile.is_active:
            stop = Mark(SWITCHED_OFF, "danger")
        else:
            stop = None
        found[user_id] = [stop, *words] if stop and stop not in words else words
    return found
