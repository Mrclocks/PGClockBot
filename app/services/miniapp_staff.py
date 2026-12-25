"""Who works in the Mini App, for which shop, and what they may do there.

The platform admin works on the platform (``shop_id`` None); a shop's owner works on that shop, in the platform Mini
App or in the shop's own. Nobody else does: a shop's bot admins and customers stay customers. The shop always comes
from the signed account and the verified Mini App, never from a request field, and every permission is the one the
web panel and the bot ask for (``authz``).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerProfile, Role
from app.services.authz import AuthzContext, authz_from_profile, authz_from_shop_perm_list, can_shop
from app.services.miniapp_auth import resolve_mini_persona
from app.services.miniapp_shop import MiniScope, is_shop_miniapp_owner
from app.services.resellers import get_reseller_profile

NOT_STAFF = "این بخش برای حساب شما فعال نیست"
NO_PERMISSION = "دسترسی این کار برای حساب شما باز نیست"


class StaffDenied(ValueError):
    """The caller does not work here, or may not do this; the text is safe to show."""


@dataclass(frozen=True, slots=True)
class MiniStaff:
    user: BotUser
    shop_id: int | None  # None is the platform
    authz: AuthzContext
    profile: ResellerProfile | None = None

    @property
    def is_admin(self) -> bool:
        return self.shop_id is None and self.authz.role == Role.ADMIN.value

    def can(self, permission: str) -> bool:
        return can_shop(self.authz, permission)

    def require(self, *permissions: str) -> None:
        """Any one of ``permissions``, or ``StaffDenied``."""
        if not any(self.can(permission) for permission in permissions):
            raise StaffDenied(NO_PERMISSION)


async def mini_staff(session: AsyncSession, user: BotUser, scope: MiniScope) -> MiniStaff:
    """The caller as staff of this Mini App; ``StaffDenied`` for everyone else."""
    if scope.is_shop:
        if not is_shop_miniapp_owner(scope, user):
            raise StaffDenied(NOT_STAFF)
        return await _shop_owner(session, user)
    persona = resolve_mini_persona(user)
    if persona == "admin":
        # As in the bot, the admin role itself is what opens the desk: an ADMIN_IDS account with another role sees the
        # staff screens and may do nothing on them.
        return MiniStaff(user=user, shop_id=None, authz=authz_from_shop_perm_list([], role=user.role))
    if persona == "reseller":
        return await _shop_owner(session, user)
    raise StaffDenied(NOT_STAFF)


async def _shop_owner(session: AsyncSession, user: BotUser) -> MiniStaff:
    profile = await get_reseller_profile(session, int(user.id))
    # A missing or switched-off profile holds no permission at all (``authz_from_profile``).
    return MiniStaff(user=user, shop_id=int(user.id), authz=authz_from_profile(profile), profile=profile)
