"""Seed data for a representative (level 1) and its sub-representatives (level 2)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch
from zlib import crc32

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    OrgPrincipal,
    OrgPrincipalWebIdentity,
    PgAdminSubscription,
    ResellerProfile,
    Role,
)
from app.services.org_principals import create_principal, ensure_owner_principal
from app.services.representative_shares import Share
from app.services.secret_box import encrypt_secret
from app.services.web_auth import hash_password

PASSWORD = "SecretA12!@xx"
NEW_PASSWORD = "FreshPassA34!@"


@dataclass(slots=True)
class Member:
    """Ids of one seeded representative."""

    principal_id: int
    profile_id: int
    shop_id: int
    pg_username: str
    identity_id: int


async def add_member(
    session: AsyncSession,
    pg_username: str,
    *,
    parent_id: int | None = None,
    gb: int | None = 100,
    users: int = 0,
    billing_mode: str = "fixed",
    can_create_children: bool | None = None,
    in_family: bool = True,
) -> Member:
    """Seed a representative; ``parent_id`` makes it a sub-representative, ``gb`` None leaves no subscription.

    ``in_family`` False makes a sub-representative from before shares existed.
    """
    owner = await ensure_owner_principal(session)
    user = BotUser(
        telegram_id=-(crc32(pg_username.encode()) + 1), role=Role.RESELLER.value, full_name=f"نماینده {pg_username}",
        referral_code=f"ref-{pg_username}",
    )
    session.add(user)
    await session.flush()
    profile = ResellerProfile(
        user_id=user.id, pg_admin_username=pg_username, is_active=True, allow_volume_oversell=False,
        billing_mode=billing_mode, shares_parent_package=bool(parent_id) and in_family,
    )
    if can_create_children is not None:
        profile.can_create_children = can_create_children
    session.add(profile)
    await session.flush()
    principal: OrgPrincipal = await create_principal(
        session, parent_id=parent_id or owner.id, depth=2 if parent_id else 1, pg_username=pg_username,
        pg_password_enc=encrypt_secret(PASSWORD), reseller_profile_id=profile.id, bot_user_id=user.id,
    )
    identity = OrgPrincipalWebIdentity(
        principal_id=principal.id, web_username=pg_username.lower(), web_password_hash=hash_password(PASSWORD)
    )
    session.add(identity)
    if gb is not None:
        session.add(PgAdminSubscription(pg_username=pg_username, base_gb=gb, base_users=users))
    await session.flush()
    return Member(principal.id, profile.id, user.id, pg_username, identity.id)


@contextmanager
def outside_any_family() -> Iterator[None]:
    """For tests with a mocked session: the admin has no parent, no sub-representatives and nothing pending."""
    subscription, shares = "app.services.pg_admin_subscription", "app.services.representative_shares"
    nothing = AsyncMock(return_value=Share())
    with (
        patch(f"{subscription}.shares_passed_on", nothing),
        patch(f"{shares}.shares_passed_on", nothing),
        patch(f"{subscription}.limits_are_pending", AsyncMock(return_value=False)),
        patch(f"{subscription}.parent_admin_of", AsyncMock(return_value=None)),
        patch(f"{subscription}.child_admins_of", AsyncMock(return_value=[])),
    ):
        yield
