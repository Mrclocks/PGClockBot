"""A shop's login identity: one PasarGuard admin, and a web login with the same name.

Every shop sells through its own PasarGuard admin (delivery, limits, billing and
suspension all run as that admin), so a shop without one cannot work, and a web
login that differs from the admin name breaks the single sign-in of both panels.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgStaffAccess, ResellerProfile
from app.services.pg_staff_access import conflict_message_for_reseller_link
from app.services.web_auth import load_web_admin, validate_web_username

ISSUE_LIST_LIMIT = 50
ISSUE_NO_PG_ADMIN = "no_pg_admin"
ISSUE_SPLIT_LOGIN = "split_login"

UNLINK_REFUSED = (
    "یوزرنیم پاسارگارد را نمی‌شود خالی کرد — فروشگاه بدون ادمین پاسارگارد سرویس تحویل نمی‌دهد. "
    "برای قطع فروشگاه آن را غیرفعال کنید."
)
RELINK_NEEDS_CREDENTIALS = (
    "برای وصل کردن فروشگاه به این ادمین پاسارگارد، رمز جدید یا API key همان ادمین را هم وارد کنید؛ "
    "بدون آن فروشگاه نمی‌تواند به نام این ادمین کار کند."
)
WEB_LOGIN_TAKEN = "یوزر «{name}» قبلاً برای ورود وب‌پنل حساب دیگری ثبت است"
NOT_LINKED = "این فروشگاه ادمین پاسارگارد ندارد"


@dataclass(frozen=True, slots=True)
class ShopLogin:
    web_username: str
    pg_username: str

    @property
    def has_pg_admin(self) -> bool:
        return bool(self.pg_username)

    @property
    def is_split(self) -> bool:
        """The web login differs from the PasarGuard admin name."""
        return (
            self.has_pg_admin
            and bool(self.web_username)
            and self.web_username.lower() != self.pg_username.lower()
        )


def shop_login_of(profile: ResellerProfile) -> ShopLogin:
    return ShopLogin(
        web_username=(profile.web_username or "").strip(),
        pg_username=(profile.pg_admin_username or "").strip(),
    )


async def load_shop_login(session: AsyncSession, owner_user_id: int) -> ShopLogin | None:
    profile = await session.scalar(
        select(ResellerProfile).where(ResellerProfile.user_id == int(owner_user_id))
    )
    return shop_login_of(profile) if profile is not None else None


async def _web_login_taken(session: AsyncSession, name: str, *, profile_id: int) -> bool:
    if name == (load_web_admin().get("username") or "").strip().lower():
        return True
    other_shop = await session.scalar(
        select(ResellerProfile.id)
        .where(func.lower(ResellerProfile.web_username) == name, ResellerProfile.id != int(profile_id))
        .limit(1)
    )
    if other_shop is not None:
        return True
    staff = await session.scalar(
        select(PgStaffAccess.id).where(func.lower(PgStaffAccess.web_username) == name).limit(1)
    )
    return staff is not None


async def align_web_login(session: AsyncSession, profile: ResellerProfile) -> str:
    """Make the web login the PasarGuard admin name; returns the login. Does not commit."""
    login = shop_login_of(profile)
    if not login.has_pg_admin:
        raise ValueError(NOT_LINKED)
    target = login.pg_username.lower()
    if login.web_username.lower() != target:
        if await _web_login_taken(session, target, profile_id=int(profile.id)):
            raise ValueError(WEB_LOGIN_TAKEN.format(name=target))
        profile.web_username = target
    return target


async def relink_pg_admin(
    session: AsyncSession,
    profile: ResellerProfile,
    raw_pg_username: str,
    *,
    has_new_credentials: bool,
) -> None:
    """Link the shop to another PasarGuard admin from the edit page. Does not commit.

    The field cannot be emptied once set. A new admin needs its password or API key in
    the same save (the stored one belongs to the old admin, if any), and a unified web
    login follows the new name.
    """
    login = shop_login_of(profile)
    new_name = (raw_pg_username or "").strip()
    if not new_name:
        if login.has_pg_admin:
            raise ValueError(UNLINK_REFUSED)
        return
    if new_name.lower() == login.pg_username.lower():
        return
    cleaned, error = validate_web_username(new_name, lowercase=False)
    if error:
        raise ValueError(error)
    conflict = await conflict_message_for_reseller_link(session, cleaned, exclude_profile_id=int(profile.id))
    if conflict:
        raise ValueError(conflict)
    if not has_new_credentials:
        raise ValueError(RELINK_NEEDS_CREDENTIALS)
    follows = bool(login.web_username) and not login.is_split
    profile.pg_admin_username = cleaned
    if follows:
        await align_web_login(session, profile)


@dataclass(frozen=True, slots=True)
class ShopIdentityIssue:
    user_id: int
    web_username: str
    pg_username: str
    issue: str


async def list_shop_identity_issues(
    session: AsyncSession, *, limit: int = ISSUE_LIST_LIMIT
) -> list[ShopIdentityIssue]:
    """Active shops without a PasarGuard admin, or whose web login differs from it."""
    pg_name = func.coalesce(func.trim(ResellerProfile.pg_admin_username), "")
    web_name = func.coalesce(func.trim(ResellerProfile.web_username), "")
    rows = await session.execute(
        select(ResellerProfile.user_id, ResellerProfile.web_username, ResellerProfile.pg_admin_username)
        .where(
            ResellerProfile.is_active.is_(True),
            or_(
                pg_name == "",
                and_(web_name != "", func.lower(web_name) != func.lower(pg_name)),
            ),
        )
        .order_by(ResellerProfile.user_id)
        .limit(limit)
    )
    issues = []
    for user_id, web_username, pg_username in rows:
        pg = (pg_username or "").strip()
        issues.append(ShopIdentityIssue(
            user_id=int(user_id),
            web_username=(web_username or "").strip(),
            pg_username=pg,
            issue=ISSUE_SPLIT_LOGIN if pg else ISSUE_NO_PG_ADMIN,
        ))
    return issues
