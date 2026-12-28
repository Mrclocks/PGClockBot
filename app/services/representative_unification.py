"""Representative product: OrgPrincipal identity + ResellerProfile shop package.

Not a second hierarchy or permission engine. Parent/depth/ids from the
authenticated Principal only. The owner's switch on the representative
(``representative_rights``) decides who may have sub-representatives.
"""

from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OrgPrincipal, ResellerProfile, Role
from app.services.org_principals import (
    DEPTH_ONE,
    DEPTH_TWO,
    STATUS_ACTIVE,
    get_principal,
    is_owner_principal,
)
from app.services.org_scope import visible_principal_ids
from app.services.platform_identity import is_explicit_owner_staff
from app.services.representative_creation import ChildProvisionError
from app.services.representative_permissions import first_permissions
from app.services.representative_rights import staff_may_manage_children
from app.services.shop_payg_prices import drop_own_prices

HAS_A_SHOP = "این شخص همین حالا نماینده یا ادمین است و نمی‌تواند زیرمجموعه شود"


class RepresentativeUnifyError(Exception):
    def __init__(self, message: str, *, code: str = "denied"):
        self.message = message
        self.code = code
        super().__init__(message)


def _positive_id(raw: Any) -> int:
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def staff_is_sub_representative(staff: Mapping[str, Any] | None) -> bool:
    if not staff or is_explicit_owner_staff(staff):
        return False
    try:
        return int(staff.get("org_depth")) == DEPTH_TWO
    except (TypeError, ValueError):
        return False


def staff_can_manage_representatives(staff: Mapping[str, Any] | None) -> bool:
    """Owner with PG admin-create, or an active representative the owner allowed to have sub-representatives."""
    if not staff:
        return False
    if staff_is_sub_representative(staff):
        return False
    if is_explicit_owner_staff(staff):
        from app.services.principal_provisioning import owner_has_pg_admin_create_capability

        return owner_has_pg_admin_create_capability(staff)
    return staff_may_manage_children(staff)


def assert_staff_can_manage_representatives(staff: Mapping[str, Any] | None) -> None:
    if not staff:
        raise RepresentativeUnifyError("احراز هویت نشده", code="unauthenticated")
    if staff_is_sub_representative(staff):
        raise RepresentativeUnifyError(
            "زیرمجموعه نمی‌تواند زیرمجموعه بسازد",
            code="sub_representative_forbidden",
        )
    if not staff_can_manage_representatives(staff):
        raise RepresentativeUnifyError(
            "قابلیت ساخت نماینده برای این حساب فعال نیست",
            code="pg_capability_denied",
        )


async def assert_live_parent_for_child(
    session: AsyncSession, staff: Mapping[str, Any] | None
) -> OrgPrincipal:
    """Fail closed when the parent Principal is missing or disabled."""
    assert_staff_can_manage_representatives(staff)
    assert staff is not None
    if is_explicit_owner_staff(staff):
        from app.services.org_principals import ensure_owner_principal

        owner = await ensure_owner_principal(session)
        if owner is None or str(owner.status) != STATUS_ACTIVE:
            raise RepresentativeUnifyError("مالک سازمان فعال نیست", code="inactive_owner")
        return owner
    pid = _positive_id(staff.get("org_principal_id"))
    parent = await get_principal(session, pid) if pid else None
    if (
        parent is None
        or str(parent.status) != STATUS_ACTIVE
        or int(parent.depth) != DEPTH_ONE
        or is_owner_principal(parent)
    ):
        raise RepresentativeUnifyError("نماینده فعال نیست", code="inactive_or_missing_principal")
    return parent


async def _shop_above(session: AsyncSession, child: OrgPrincipal) -> ResellerProfile | None:
    """The shop of the representative above a sub-representative; None for level 1."""
    parent = await session.get(OrgPrincipal, int(child.parent_id)) if int(child.depth) == DEPTH_TWO else None
    return await session.get(ResellerProfile, int(parent.reseller_profile_id)) if parent and parent.reseller_profile_id else None


async def _customer_without_shop(session: AsyncSession, user_id: int) -> BotUser:
    """The locked account of somebody who may still get a first shop."""
    from app.services.reseller_access import is_representative  # import cycle

    user = await session.scalar(
        select(BotUser).where(BotUser.id == int(user_id)).with_for_update().execution_options(populate_existing=True)
    )
    if user is None or user.role == Role.ADMIN.value or await is_representative(session, user):
        raise ChildProvisionError(HAS_A_SHOP, code="buyer_has_shop")
    return user


async def attach_shop_package_to_principal(
    session: AsyncSession,
    child: OrgPrincipal,
    *,
    pg_username: str,
    owner_id: int | None = None,
) -> ResellerProfile:
    """Independent shop/bot package for a Representative or Sub-Representative.

    PG secret stays on the Principal. Shop row points at the same PG username
    so delivery uses ``get_pg_for_principal`` via the reseller client router.
    Web login remains OrgPrincipalWebIdentity (no second username).
    ``owner_id`` is the customer who asked for it: their own account, with its history, becomes the shop's owner.
    """
    try:
        depth = int(child.depth) if child is not None else -1
    except (TypeError, ValueError):
        depth = -1
    if child is None or is_owner_principal(child) or depth not in (DEPTH_ONE, DEPTH_TWO):
        raise ChildProvisionError("Principal برای فروشگاه نامعتبر است", code="not_representative")
    if str(child.status) != STATUS_ACTIVE:
        raise ChildProvisionError("Principal فرزند فعال نیست", code="inactive_child")

    from app.services.resellers import get_or_create_pg_linked_bot_user

    if owner_id is None:
        user = await get_or_create_pg_linked_bot_user(session, pg_username)
    else:
        user = await _customer_without_shop(session, owner_id)
    user.role = Role.RESELLER.value
    user.full_name = user.full_name or f"نماینده {pg_username}"

    existing = (
        await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == int(user.id))
        )
    ).scalar_one_or_none()
    perms = first_permissions(await _shop_above(session, child))
    if existing is None:
        profile = ResellerProfile(
            user_id=int(user.id),
            can_approve_receipts=False,
            pg_admin_username=pg_username,
            pg_admin_password_enc=None,
            web_username=None,
            web_password_hash=None,
            web_permissions=perms,
            bot_permissions=perms,
            is_active=True,
            allow_volume_oversell=False,
        )
        session.add(profile)
        await drop_own_prices(session, int(user.id))
        await session.flush()
    else:
        profile = existing
        profile.is_active = True
        profile.pg_admin_username = pg_username
        profile.web_permissions = perms
        profile.bot_permissions = perms
        await session.flush()

    if int(getattr(profile, "id", 0) or 0) <= 0:
        raise ChildProvisionError("بسته فروشگاه ساخته نشد", code="shop_attach_failed")

    mapped = (
        await session.execute(
            select(OrgPrincipal).where(
                OrgPrincipal.reseller_profile_id == int(profile.id),
                OrgPrincipal.id != int(child.id),
            )
        )
    ).scalar_one_or_none()
    if mapped is not None:
        raise ChildProvisionError(
            "این فروشگاه از قبل به نماینده دیگری وصل است",
            code="shop_identity_collision",
        )

    child.reseller_profile_id = int(profile.id)
    child.bot_user_id = int(user.id)
    await session.flush()
    return profile


async def descendant_shop_profile_ids(
    session: AsyncSession, staff: Mapping[str, Any] | None
) -> frozenset[int]:
    """ResellerProfile ids the actor may list. Owner: all mapped shops in scope."""
    if not staff:
        return frozenset()
    pid = _positive_id(staff.get("org_principal_id"))
    actor = await get_principal(session, pid) if pid else None
    if actor is None:
        return frozenset()
    visible = await visible_principal_ids(session, actor)
    result = await session.execute(
        select(OrgPrincipal).where(OrgPrincipal.id.in_(tuple(visible) or (0,)))
    )
    rows = list(result.scalars().all())
    if is_explicit_owner_staff(staff) or is_owner_principal(actor):
        return frozenset(
            int(p.reseller_profile_id)
            for p in rows
            if p.reseller_profile_id is not None
        )
    if int(actor.depth) != DEPTH_ONE:
        return frozenset()
    return frozenset(
        int(p.reseller_profile_id)
        for p in rows
        if p.reseller_profile_id is not None
        and int(p.parent_id or 0) == int(actor.id)
        and int(p.depth) == DEPTH_TWO
        and str(p.status) == STATUS_ACTIVE
    )


async def shop_owner_staff(
    session: AsyncSession,
    db_user: BotUser | None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> dict[str, Any] | None:
    """The representative who owns this shop bot, as panel staff; None for everybody else.

    Customers and the shop's bot assistants use the same bot, so the person tapping is checked too:
    these screens hand out logins and move volume, which is the shop owner's alone.
    """
    if not is_reseller_bot or db_user is None or not reseller_owner_id or int(db_user.id) != int(reseller_owner_id):
        return None
    from app.services.bot_principal_identity import shop_bot_panel_staff  # import cycle
    from app.services.resellers import get_reseller_profile  # import cycle

    profile = await get_reseller_profile(session, int(reseller_owner_id))
    if profile is None or not profile.is_active:
        return None
    return await shop_bot_panel_staff(session, profile=profile, db_user=db_user)


async def shop_bot_can_manage_representatives(
    session: AsyncSession,
    db_user: BotUser | None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> bool:
    """The shop's owner, in its own bot, with the platform owner's permission to have sub-representatives."""
    staff = await shop_owner_staff(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    return staff is not None and staff_can_manage_representatives(staff)
