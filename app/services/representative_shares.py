"""How a representative's volume and users are split with its sub-representatives.

A share is the sub-representative's own subscription total. It is carved out of the parent: the
parent's panel admin gets its total minus what it passed on, so a family can never use more than
the parent bought. The database is the source of truth for a family; the panel follows it
(``representative_limits``). ``0`` means unlimited on that axis.

A sub-representative made before shares existed is not part of a family here: its limits and its
parent's stay apart, as they were, until somebody gives it a share (``shares_parent_package``).

This module only reads and flags rows, so the subscription service can import it freely.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import OrgPrincipal, PgAdminSubscription, ResellerProfile
from app.services.numbers import to_fa_digits
from app.services.org_principals import DEPTH_ONE, DEPTH_TWO

# The parent always keeps this much, because 0 would mean «unlimited» on the panel.
KEPT_BY_PARENT = 1


class ShareError(ValueError):
    """A refused share; the message is safe to show to the representative or the owner."""


@dataclass(frozen=True, slots=True)
class Share:
    gb: int = 0
    users: int = 0


NOTHING = Share()


def total_of(sub: PgAdminSubscription | None) -> Share:
    if sub is None:
        return NOTHING
    return Share(
        gb=max(0, int(sub.base_gb or 0)) + sub.added_gb,
        users=max(0, int(sub.base_users or 0)) + max(0, int(sub.extra_users_purchased or 0)),
    )


def own_limits(total: Share, passed_on: Share) -> Share:
    """What the parent's own admin may use; an unlimited axis stays unlimited."""
    return Share(
        gb=max(KEPT_BY_PARENT, total.gb - passed_on.gb) if total.gb > 0 else 0,
        users=max(KEPT_BY_PARENT, total.users - passed_on.users) if total.users > 0 else 0,
    )


def family_total(live: Share, passed_on: Share) -> Share:
    """The parent's whole total when the panel shows ``live`` for its own admin."""
    return Share(
        gb=live.gb + passed_on.gb if live.gb > 0 else 0, users=live.users + passed_on.users if live.users > 0 else 0
    )


def _family_rows(*columns: Any) -> tuple[Select[Any], Any, Any]:
    """Join of each sub-representative (``child`` profile) with its parent principal and profile."""
    child_principal, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    child, parent_profile = aliased(ResellerProfile), aliased(ResellerProfile)
    names = {"child": child.pg_admin_username, "parent": func.coalesce(parent_profile.pg_admin_username, parent.pg_username)}
    query = (
        select(*(names[c] if isinstance(c, str) else c for c in columns))
        .select_from(child_principal)
        .join(child, child.id == child_principal.reseller_profile_id)
        .join(parent, parent.id == child_principal.parent_id)
        .outerjoin(parent_profile, parent_profile.id == parent.reseller_profile_id)
        .where(child_principal.depth == DEPTH_TWO, parent.depth == DEPTH_ONE, child.shares_parent_package.is_(True))
    )
    return query, names["child"], names["parent"]


def family_admins() -> Select[Any]:
    """Panel admins of every sub-representative with a share, to use inside another query."""
    query, child_name, _parent = _family_rows("child")
    return query.where(child_name.is_not(None))


def _name(pg_username: str | None) -> str:
    return (pg_username or "").strip()


async def parent_admin_of(session: AsyncSession, pg_username: str | None) -> str | None:
    """Panel admin of the representative above this sub-representative, in any status; else None."""
    query, child_name, _parent = _family_rows("parent")
    return await session.scalar(query.where(child_name == _name(pg_username)).limit(1))


async def child_admins_of(session: AsyncSession, pg_username: str | None) -> list[str]:
    """Panel admins of every sub-representative below this one, in any status."""
    query, child_name, parent_name = _family_rows("child")
    rows = await session.scalars(query.where(parent_name == _name(pg_username)).order_by(child_name))
    return [str(name) for name in rows if name]


async def shares_passed_on(session: AsyncSession, pg_username: str | None, *, except_child: str | None = None) -> Share:
    """Sum of the shares of every sub-representative of this admin.

    A disabled sub-representative still holds its share: its customers stay connected.
    """
    sub = aliased(PgAdminSubscription)
    gb = func.coalesce(sub.base_gb, 0) + sub.added_gb
    users = func.coalesce(sub.base_users, 0) + func.coalesce(sub.extra_users_purchased, 0)
    query, child_name, parent_name = _family_rows(func.coalesce(func.sum(gb), 0), func.coalesce(func.sum(users), 0))
    query = query.join(sub, sub.pg_username == child_name).where(parent_name == _name(pg_username))
    if except_child:
        query = query.where(child_name != _name(except_child))
    row = (await session.execute(query)).one()
    return Share(gb=int(row[0]), users=int(row[1]))


async def shares_without_limit(session: AsyncSession, pg_username: str | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Sub-representatives of this admin without a volume limit, and those without a user limit."""
    sub = aliased(PgAdminSubscription)
    query, child_name, parent_name = _family_rows("child", sub)
    query = query.outerjoin(sub, sub.pg_username == child_name).where(parent_name == _name(pg_username))
    totals = {str(name): total_of(row) for name, row in await session.execute(query.order_by(child_name))}
    return (
        tuple(name for name, total in totals.items() if not total.gb),
        tuple(name for name, total in totals.items() if not total.users),
    )


async def shares_by_parent(session: AsyncSession, pg_usernames: list[str]) -> dict[str, Share]:
    """What each of these admins passed on to its sub-representatives (one query)."""
    sub = aliased(PgAdminSubscription)
    gb = func.coalesce(sub.base_gb, 0) + sub.added_gb
    users = func.coalesce(sub.base_users, 0) + func.coalesce(sub.extra_users_purchased, 0)
    query, child_name, parent_name = _family_rows("parent", func.sum(gb), func.sum(users))
    query = query.join(sub, sub.pg_username == child_name).where(parent_name.in_(pg_usernames)).group_by(parent_name)
    rows = await session.execute(query)
    return {str(name): Share(gb=int(gb or 0), users=int(users or 0)) for name, gb, users in rows}


async def unconfirmed_admins(session: AsyncSession, pg_usernames: list[str]) -> set[str]:
    """Those of these admins whose panel limits are not confirmed yet (one query)."""
    return set(await session.scalars(
        select(PgAdminSubscription.pg_username).where(PgAdminSubscription.pg_username.in_(pg_usernames), limits_pending())
    ))


async def in_a_family(session: AsyncSession, pg_username: str | None) -> bool:
    """Whether this admin's limits are split with others, so the panel's own number is not its total."""
    if await parent_admin_of(session, pg_username) is not None:
        return True
    return await shares_passed_on(session, pg_username) != NOTHING


async def mark_limits_changed(session: AsyncSession, *pg_usernames: str | None) -> None:
    """Queue these admins' limits for the panel; the caller commits it with the change itself."""
    names = [name for name in map(_name, pg_usernames) if name]
    if names:
        await session.execute(
            update(PgAdminSubscription)
            .where(PgAdminSubscription.pg_username.in_(names))
            .values(limits_version=PgAdminSubscription.limits_version + 1)
            .execution_options(synchronize_session=False)
        )


def limits_pending() -> Any:
    return PgAdminSubscription.limits_version != PgAdminSubscription.limits_applied_version


async def limits_are_pending(session: AsyncSession, pg_username: str | None) -> bool:
    """True while the panel has not confirmed this admin's limits, or its parent's or children's."""
    query, child_name, parent_name = _family_rows("child")
    children = query.where(parent_name == _name(pg_username))
    found = await session.scalar(
        select(PgAdminSubscription.id)
        .where(
            limits_pending(),
            or_(PgAdminSubscription.pg_username == _name(pg_username), PgAdminSubscription.pg_username.in_(children)),
        )
        .limit(1)
    )
    return found is not None


def _shortage(label: str, total: int, passed_on: int) -> str:
    return to_fa_digits(
        f"{passed_on} {label} به زیرمجموعه‌ها داده شده است و سقف کل نمی‌تواند از {passed_on + KEPT_BY_PARENT} {label} "
        f"کمتر شود (مقدار تازه: {total}). اول حجم یا تعداد کاربر زیرمجموعه‌ها را پس بگیرید."
    )


async def assert_total_covers_shares(session: AsyncSession, pg_username: str | None, total: Share) -> None:
    """Refuse a new total of a parent that would not cover what it already passed on."""
    passed_on = await shares_passed_on(session, pg_username)
    if passed_on.gb and 0 < total.gb < passed_on.gb + KEPT_BY_PARENT:
        raise ShareError(_shortage("گیگ", total.gb, passed_on.gb))
    if passed_on.users and 0 < total.users < passed_on.users + KEPT_BY_PARENT:
        raise ShareError(_shortage("کاربر", total.users, passed_on.users))
