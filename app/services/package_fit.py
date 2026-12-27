"""Whether what a representative and its sub-representatives hold fits another package.

A package covers the whole family: the representative's own users and sold volume, and the shares it
passed on. Without this check a move would leave the representative almost nothing for the users it
already has, or keep a sub-representative without a limit inside a package that has one.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing import GB
from app.services.numbers import to_fa_digits
from app.services.representative_shares import NOTHING, Share, shares_passed_on, shares_without_limit
from app.services.volume_allocation import committed_bytes
from app.services.volume_count import recount_now

SOLD_UNREADABLE = "حجم فروخته‌شده از پنل خوانده نشد؛ کمی بعد دوباره تلاش کنید"

SHOP_PACKAGE = "این ادمین یک نماینده است؛ بستهٔ او از این صفحه عوض نمی‌شود"


@dataclass(frozen=True, slots=True)
class FamilyNeed:
    """What must still fit after a move."""

    own_users: int = 0
    # What the representative's customers may still use; 0 when it may sell above its limit.
    sold_bytes: int = 0
    passed_on: Share = NOTHING
    # Sub-representatives without a volume or user limit.
    open_volume: tuple[str, ...] = ()
    open_users: tuple[str, ...] = ()


async def read_family_need(
    session: AsyncSession, profile: ResellerProfile, *, own_users: int, used_bytes: int, count_now: bool
) -> FamilyNeed:
    """``used_bytes`` is this period's own usage. ``count_now`` counts the sold volume first, for the move
    itself; a list shows the last count."""
    sold = 0
    if not profile.allow_volume_oversell:
        shop_id = int(profile.user_id)
        if count_now:
            await recount_now(session, shop_id)
        counted = await committed_bytes(session, shop_id)
        if counted is None and count_now:
            raise ValueError(SOLD_UNREADABLE)
        sold = max(0, int(counted or 0) - max(0, used_bytes))
    uname = str(profile.pg_admin_username or "")
    open_volume, open_users = await shares_without_limit(session, uname)
    return FamilyNeed(
        own_users=own_users, sold_bytes=sold, passed_on=await shares_passed_on(session, uname),
        open_volume=open_volume, open_users=open_users,
    )


async def assert_not_a_shops_package_change(session: AsyncSession, sub: PgAdminSubscription, plan: ResellerPlan) -> None:
    """The PasarGuard admins page renews an admin; it would change a shop's limits without its role and permissions."""
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.pg_admin_username == sub.pg_username).limit(1)
    )
    current = (profile.plan_id or sub.plan_id) if profile is not None else None
    if current and int(current) != int(plan.id):
        raise ValueError(SHOP_PACKAGE)


def _open_share(names: tuple[str, ...], what: str) -> str:
    return f"زیرنمایندهٔ «{names[0]}» سقف {what} ندارد؛ اول برایش سقف بگذارید"


def family_blocker(total: Share, need: FamilyNeed) -> str | None:
    """Why ``total`` (0 is unlimited) cannot hold the family, or ``None``."""
    if total.users:
        if need.open_users:
            return _open_share(need.open_users, "کاربر")
        users = need.own_users + need.passed_on.users
        if users > total.users:
            return to_fa_digits(
                f"این نمایندگی با زیرنماینده‌هایش {users} کاربر دارد و این بسته {total.users} کاربر ظرفیت دارد"
            )
    if total.gb:
        if need.open_volume:
            return _open_share(need.open_volume, "حجم")
        gb = -(-need.sold_bytes // int(GB)) + need.passed_on.gb
        if gb > total.gb:
            return to_fa_digits(
                f"{gb} گیگ فروخته یا به زیرنماینده‌ها داده شده و این بسته {total.gb} گیگ حجم دارد"
            )
    return None
